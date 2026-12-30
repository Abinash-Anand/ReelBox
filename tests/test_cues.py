"""Motion-graphic cues: rules, GWDG answers, and how render draws them."""

from __future__ import annotations

from pathlib import Path

import pytest

from reelbox.config import load_style
from reelbox.contracts import (
    CaptionChunk,
    Cue,
    EditPlan,
    Segment,
    Transcript,
    Word,
)
from reelbox.cues import (
    kept_words,
    plan_cues,
    read_cue_answer,
    rule_cards,
    rule_pops,
    zooms_of,
)
from reelbox.stages.render import cue_events, cue_events_of, write_ass

STYLE = load_style()
STYLE.cues.pops_per_min = 12  # the fixture plan is ~10 s long...
STYLE.cues.pop_gap_s = 2.0  # ...and its two key words are 2.5 s apart
SPEC = [("We", 0.5, 0.7), ("saved", 0.8, 1.1), ("thirty", 1.2, 1.5), ("minutes", 1.6, 2.0),
        ("every", 2.1, 2.3), ("day.", 2.4, 2.8),
        ("Honestly", 6.0, 6.4), ("incredible", 6.5, 7.0), ("results.", 7.1, 7.6)]


def _transcript() -> Transcript:
    return Transcript(language="en", language_probability=0.9, backend="fake", model="m",
                      duration_s=10.0, words=[Word(text=t, start=a, end=b, probability=0.9)
                                              for t, a, b in SPEC])


def _plan(**update: object) -> EditPlan:
    captions = [
        CaptionChunk(start=0.5, end=2.8, lines=["We saved thirty", "minutes every day."],
                     word_indices=[0, 1, 2, 3, 4, 5]),
        CaptionChunk(start=6.0, end=7.6, lines=["Honestly incredible results."],
                     word_indices=[6, 7, 8]),
    ]
    plan = EditPlan(segments=[Segment(start=0.3, end=3.0), Segment(start=5.8, end=8.0),
                              Segment(start=8.5, end=11.0, kind="scene", speed=0.5)],
                    captions=captions, emphasis=[0, 1])
    return plan.model_copy(update=update)


def test_rules_pick_numbers_and_long_words_and_cards_need_a_unit() -> None:
    t, plan = _transcript(), _plan()
    assert rule_pops(plan, t, STYLE.cues) == [2, 7]  # "thirty", "incredible"
    assert rule_cards(plan, t) == [(2, "30 MINUTES")]
    cut = plan.model_copy(update={"dropped_words": [3]})  # "minutes" cut: no unit, no card
    assert rule_cards(cut, t) == [] and 3 not in kept_words(cut, t)


def test_plan_cues_has_every_kind_spaced_and_inside_its_segment() -> None:
    t, plan = _transcript(), _plan()
    cues = plan_cues(plan, t, STYLE.motion, STYLE.cues)
    kinds = [c.kind for c in cues]
    assert "zoom_punch" in kinds and "speed_ramp" in kinds
    pops = [c for c in cues if c.kind == "keyword_pop"]
    assert [c.text for c in pops] == ["30", "incredible"]
    assert all(c.end <= 3.0 + 1e-9 or c.start >= 5.8 for c in pops)  # never across a cut
    [card] = [c for c in cues if c.kind == "stat_card"]
    assert card.text == "30 MINUTES" and card.end == pytest.approx(3.0)  # cut at the segment
    [ramp] = [c for c in cues if c.kind == "speed_ramp"]
    assert ramp.speed == 0.5 and ramp.start == 8.5
    off = plan_cues(plan, t, STYLE.motion, STYLE.cues.model_copy(update={"enabled": False}))
    assert {c.kind for c in off} <= {"zoom_punch"}
    few = STYLE.cues.model_copy(update={"pop_gap_s": 60.0})
    assert len([c for c in plan_cues(plan, t, STYLE.motion, few)
                if c.kind == "keyword_pop"]) == 1


def test_zoom_cues_drive_the_crop_and_old_plans_still_zoom() -> None:
    t, plan = _transcript(), _plan()
    cues = plan_cues(plan, t, STYLE.motion, STYLE.cues)
    with_cues = plan.model_copy(update={"cues": cues})
    assert zooms_of(with_cues, STYLE.motion) == zooms_of(plan, STYLE.motion)  # same punches
    no_zoom = plan.model_copy(update={"cues": [c for c in cues if c.kind != "zoom_punch"]})
    assert zooms_of(no_zoom, STYLE.motion) == []


@pytest.mark.parametrize("answer", [None, {}, {"pops": "2"}, {"cards": {"word": 2}}])
def test_unusable_cue_answers_go_to_the_rules(answer: dict[str, object] | None) -> None:
    assert read_cue_answer(answer, _plan(), _transcript()) is None


def test_model_picks_are_checked_against_the_kept_words() -> None:
    t, plan = _transcript(), _plan(dropped_words=[8])
    answer = {"pops": [1, 8, 99, True], "cards": [{"word": 2, "text": " 30  min "},
                                                   {"word": 2, "text": "x" * 40},
                                                   {"word": 8, "text": "NO"}]}
    picks = read_cue_answer(answer, plan, t)
    assert picks == ([1], [(2, "30 MIN")])
    cues = plan_cues(plan, t, STYLE.motion, STYLE.cues, picks)
    assert [c.text for c in cues if c.kind == "keyword_pop"] == ["saved"]


def test_render_draws_pops_and_cards_inside_the_safe_zone(tmp_path: Path) -> None:
    t, plan = _transcript(), _plan()
    cues = plan_cues(plan, t, STYLE.motion, STYLE.cues) + [
        Cue(kind="keyword_pop", start=0.4, end=0.6, text="TITLE")]
    overlays = cue_events_of(cues, plan.segments, None, title_end=0.15)
    assert [o.text for o in overlays] == ["30", "30 MINUTES", "incredible"]  # TITLE: under it
    assert overlays[0].start == pytest.approx(0.9)  # output time: 1.2 - 0.3
    lines = cue_events(overlays, STYLE)
    assert len(lines) == 4 and all(line.startswith("Dialogue: ") for line in lines)
    path = write_ass([], STYLE, tmp_path / "c.ass", overlays=overlays)
    text = path.read_text(encoding="utf-8")
    assert "30 MINUTES" in text and "incredible" in text and r"\p1" in text
    height = 1920
    for line in lines:
        if r"\an5\pos(" in line:
            y = int(line.split(r"\pos(")[1].split(",")[1].split(")")[0])
            assert height * STYLE.safe_zone.top <= y <= height * (1 - STYLE.safe_zone.bottom)
