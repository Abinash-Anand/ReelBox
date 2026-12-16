from collections.abc import Sequence
from pathlib import Path

import pytest
from PIL import Image

from reelbox import media
from reelbox.broll import broll_files, kept_sentences, place, plan_broll, read_matches
from reelbox.config import load_style
from reelbox.contracts import (
    CaptionChunk,
    CropBox,
    EditPlan,
    Framing,
    Segment,
    Transcript,
    Word,
)
from reelbox.llm import Attachment
from reelbox.stages.render import render

STYLE = load_style()
FAST = STYLE.model_copy(deep=True)
FAST.render.final.preset = "ultrafast"


def _talk() -> tuple[Transcript, EditPlan]:
    spec = [("Hello", 0.2, 0.5), ("all.", 0.6, 1.0),
            ("Snow", 1.5, 1.8), ("fell", 1.9, 2.2), ("on", 2.3, 2.4), ("the", 2.5, 2.6),
            ("river.", 2.7, 3.2),
            ("Then", 3.6, 3.8), ("home.", 3.9, 4.3)]
    words = [Word(text=t, start=s, end=e, probability=0.9) for t, s, e in spec]
    t = Transcript(language="en", language_probability=0.9, backend="fake", model="m",
                   duration_s=7.0, words=words)
    plan = EditPlan(segments=[Segment(start=0.1, end=6.0)],
                    captions=[CaptionChunk(start=0.2, end=4.3, lines=["x"],
                                           word_indices=list(range(9)))])
    return t, plan


def _photo(path: Path, color: tuple[int, int, int]) -> Path:
    Image.new("RGB", (320, 180), color).save(path)
    return path


def test_broll_files_are_videos_and_photos_in_name_order(tmp_path: Path) -> None:
    for name in ("b.mp4", "a.JPG", ".hidden.png", "notes.txt", "c.png"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in broll_files(tmp_path)] == ["a.JPG", "b.mp4", "c.png"]
    assert broll_files(tmp_path / "missing") == []


def test_matches_are_checked() -> None:
    answer = {"broll": [{"sentence": 0, "clip": 0}, {"sentence": 1, "clip": 0},
                        {"sentence": 2, "clip": 0}, {"sentence": 2, "clip": 1},
                        {"sentence": 5, "clip": 1}, {"sentence": True, "clip": 1}, "x"]}
    # sentence 0 never; clip 0 and sentence 2 once each; sentence 5 doesn't exist
    assert read_matches(answer, 3, 2) == [(1, 0, ""), (2, 1, "")]
    worded = read_matches({"broll": [{"sentence": 1, "clip": 0, "word": " river "}]}, 3, 2)
    assert worded == [(1, 0, "river")]
    assert read_matches({"broll": "none"}, 3, 2) == [] and read_matches(None, 3, 2) == []


def test_shots_sit_inside_their_speech_and_respect_the_limits(tmp_path: Path) -> None:
    t, plan = _talk()
    sentences = kept_sentences(plan, t)
    assert len(sentences) == 3
    files = [tmp_path / "a.png", tmp_path / "b.mp4"]
    shots = place(plan, t, sentences, [(1, 0, ""), (2, 1, "")], files, [0.0, 10.0],
                  ["a", "b"], STYLE)
    first = shots[0]
    assert first.photo and first.start == pytest.approx(1.5 + STYLE.broll.lead_s)
    assert first.end == pytest.approx(first.start + STYLE.broll.max_s)
    assert len(shots) == 1  # sentence 2 starts inside the first shot: no overlap
    short = place(plan, t, sentences, [(2, 1, "")], files, [0.0, 0.5], ["a", "b"], STYLE)
    assert short == []  # a 0.5 s clip is under min_s
    video = place(plan, t, sentences, [(2, 1, "")], files, [0.0, 10.0], ["a", "b"], STYLE)
    assert video[0].end == pytest.approx(6.0)  # the segment's end, before max_s
    assert video[0].clip_start == pytest.approx((10.0 - (6.0 - 3.8)) / 2)
    at_word = place(plan, t, sentences, [(1, 0, "River.")], files, [0.0, 0.0], ["a", "b"],
                    STYLE)
    assert at_word[0].start == pytest.approx(2.7 + STYLE.broll.lead_s)  # at "river."
    cut = plan.model_copy(update={"segments": [Segment(start=0.1, end=3.4)]})
    late = place(cut, t, sentences, [(1, 0, "river.")], files, [0.0, 0.0], ["a", "b"], STYLE)
    assert late[0].end == pytest.approx(3.4)  # "river." is too near the end: starts earlier
    assert late[0].start == pytest.approx(3.4 - STYLE.broll.min_s)


class FakeAsker:
    def __init__(self, *answers: dict[str, object]) -> None:
        self.answers = list(answers)

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: Sequence[Attachment] = ()) -> dict[str, object]:
        return self.answers.pop(0)


def test_plan_broll_describes_matches_and_reuses_answers(tmp_path: Path) -> None:
    folder = tmp_path / "broll"
    folder.mkdir()
    _photo(folder / "river.png", (0, 200, 0))
    t, plan = _talk()
    describer = FakeAsker({"description": "A frozen river."})
    matcher = FakeAsker({"broll": [{"sentence": 1, "clip": 0}]})
    shots, warnings = plan_broll(tmp_path, plan, t, folder, STYLE, describer, matcher)
    assert warnings == [] and len(shots) == 1 and shots[0].description == "A frozen river."
    again, _ = plan_broll(tmp_path, plan, t, folder, STYLE, None, None)  # saved answers
    assert again == shots
    none, told = plan_broll(tmp_path / "other", plan, t, folder, STYLE, None, None)
    assert none == [] and "couldn't be described" in told[0]


def test_broll_is_shown_over_the_talk_and_audio_stays_in_step(
    red_then_blue: Path, tmp_path: Path
) -> None:
    from reelbox.contracts import BrollShot

    green = _photo(tmp_path / "green.png", (0, 220, 0))
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    plan = EditPlan(segments=[Segment(start=0.5, end=2.5)], captions=[],
                    broll=[BrollShot(path=str(green), start=1.0, end=2.0, photo=True)])
    result = render(tmp_path / "job", red_then_blue, plan, framing, FAST, tmp_path / "b.mp4",
                    preview=True)
    reel = Path(result.output.path)
    info = media.probe(reel)
    assert info.duration_s == pytest.approx(2.0, abs=0.07)
    assert info.video_duration_s is not None and info.audio_duration_s is not None
    assert abs(info.video_duration_s - info.audio_duration_s) <= 0.05
    during = media.grab_frame(reel, 1.0, 54, 96)[48, 27].astype(int)  # RGB
    before = media.grab_frame(reel, 0.2, 54, 96)[48, 27].astype(int)
    assert during[1] > 150 and during[0] < 80  # green photo
    assert before[0] > 150 and before[1] < 80  # the red talk
