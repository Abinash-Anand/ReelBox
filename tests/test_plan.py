from pathlib import Path

import pytest

from reelbox.config import load_style
from reelbox.contracts import StageError, Transcript, Word
from reelbox.stages.plan import ends_sentence, find_fillers, plan_edit, wrap
from reelbox.timeline import output_duration, to_output

STYLE = load_style(Path("config/style.yaml"))
PACING, CAPTIONS = STYLE.pacing, STYLE.captions


def make(
    spec: list[tuple[str, float, float]], language: str = "en", duration: float = 0
) -> Transcript:
    words = [Word(text=t, start=s, end=e, probability=0.9) for t, s, e in spec]
    return Transcript(
        language=language, language_probability=0.9, backend="fake", model="m",
        duration_s=duration or (spec[-1][2] + 1.0), words=words,
    )


def assert_cuts_between_words(t: Transcript, plan) -> None:  # type: ignore[no-untyped-def]
    for a, b in zip(plan.segments, plan.segments[1:], strict=False):
        assert a.end <= b.start
        for w in t.words:  # no cut point lies strictly inside any word
            assert not (w.start < a.end < w.end), (w, a.end)
            assert not (w.start < b.start < w.end), (w, b.start)


def test_long_pause_is_shortened_and_short_pause_kept() -> None:
    t = make([("Hello", 0.5, 0.9), ("there", 1.0, 1.4), ("friend", 4.0, 4.5)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert len(plan.segments) == 2  # one cut, in the 2.6 s gap
    assert_cuts_between_words(t, plan)
    kept_gap = (plan.segments[0].end - 1.4) + (4.0 - plan.segments[1].start)
    assert kept_gap == pytest.approx(PACING.max_pause_ms / 1000)
    # the 0.1 s pause between "Hello" and "there" is untouched
    assert plan.segments[0].start <= 0.5 and plan.segments[0].end >= 1.4


def test_lead_in_and_tail() -> None:
    t = make([("Hi.", 2.0, 2.4)], duration=10)
    [seg] = plan_edit(t, PACING, CAPTIONS).plan.segments
    assert seg.start == pytest.approx(2.0 - PACING.lead_in_ms / 1000)
    assert seg.end == pytest.approx(2.4 + PACING.tail_ms / 1000)


def test_sentence_end_keeps_a_longer_pause() -> None:
    t = make([("Done.", 0.0, 0.4), ("Next", 3.0, 3.3)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    kept_gap = (plan.segments[0].end - 0.4) + (3.0 - plan.segments[1].start)
    assert kept_gap == pytest.approx(PACING.sentence_pause_ms / 1000)


def test_fillers_are_cut_out_between_words() -> None:
    t = make([("So", 0.0, 0.3), ("um,", 0.35, 0.7), ("this", 0.75, 1.0), ("works.", 1.0, 1.4)])
    result = plan_edit(t, PACING, CAPTIONS)
    assert result.plan.dropped_words == [1]
    assert_cuts_between_words(t, result.plan)
    # the filler's time is not inside any kept segment
    assert all(not (s.start < 0.5 < s.end) for s in result.plan.segments)
    assert [i for c in result.plan.captions for i in c.word_indices] == [0, 2, 3]


def test_german_fillers_and_unknown_language() -> None:
    de = make([("Also", 0, 0.3), ("ähm", 0.4, 0.8), ("los.", 0.9, 1.2)], language="de")
    assert find_fillers(de, PACING) == [1]
    fr = make([("Bon", 0, 0.3), ("äh", 0.4, 0.8)], language="fr")
    assert find_fillers(fr, PACING) == [1]


def test_only_fillers_is_an_error() -> None:
    with pytest.raises(StageError, match="only has filler"):
        plan_edit(make([("um", 0, 0.3), ("uh", 0.5, 0.8)]), PACING, CAPTIONS)


def test_long_recording_is_cut_at_a_sentence_end() -> None:
    spec, t0 = [], 0.0
    for n in range(60):  # 60 sentences of 3 words, ~1.6 s each
        for k, w in enumerate(["one", "two", "three."]):
            spec.append((w if k < 2 else f"end{n}.", t0, t0 + 0.4))
            t0 += 0.5
        t0 += 0.1
    result = plan_edit(make(spec), PACING, CAPTIONS)
    assert output_duration(result.plan.segments) <= PACING.max_length_s
    last_word = result.plan.captions[-1].word_indices[-1]
    assert spec[last_word][0].endswith(".")
    assert result.warnings and "limit" in result.warnings[0]


def test_captions_respect_line_rules_and_min_duration() -> None:
    text = ("Most people spend hours editing every single video they record, "
            "but you really do not have to. Here is why.").split()
    spec = [(w, i * 0.3, i * 0.3 + 0.25) for i, w in enumerate(text)]
    t = make(spec)
    plan = plan_edit(t, PACING, CAPTIONS).plan
    covered = [i for c in plan.captions for i in c.word_indices]
    assert covered == list(range(len(text)))  # every word captioned once, in order
    for c in plan.captions:
        assert len(c.lines) <= CAPTIONS.max_lines
        assert all(len(line) <= CAPTIONS.max_chars or " " not in line for line in c.lines)
        shown = to_output(plan.segments, c.end) - to_output(plan.segments, c.start)
        assert shown >= CAPTIONS.min_duration_s
    # a caption never runs across a sentence end
    for c in plan.captions:
        assert all(not ends_sentence(t.words[i]) for i in c.word_indices[:-1])


def test_wrap_puts_long_words_on_their_own_line() -> None:
    assert wrap(["Geschwindigkeitsbegrenzung", "ist", "da"], 18) == [
        "Geschwindigkeitsbegrenzung", "ist da",
    ]


def test_to_output_maps_through_cuts() -> None:
    t = make([("a", 0.0, 0.5), ("b", 5.0, 5.5)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert to_output(plan.segments, 5.0) == pytest.approx(
        to_output(plan.segments, 0.5) + PACING.max_pause_ms / 1000
    )
    assert to_output(plan.segments, 3.0) == pytest.approx(plan.segments[0].duration)


def test_two_line_captions_are_balanced() -> None:
    assert wrap(["You", "do", "not", "have", "to."], 18) == ["You do not", "have to."]


def test_no_single_word_caption_after_a_long_one() -> None:
    text = "Record, hand it over, and get a clean vertical video back.".split()
    t = make([(w, i * 0.3, i * 0.3 + 0.25) for i, w in enumerate(text)])
    plan = plan_edit(t, PACING, CAPTIONS).plan
    assert all(len(c.word_indices) > 1 for c in plan.captions)
