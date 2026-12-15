from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from reelbox.config import load_style
from reelbox.contracts import ShotSample, Transcript, Word
from reelbox.llm import Attachment, LLMError
from reelbox.shots import _look_answer, best_start, camera_shake, clip_notes, measure_shots

STYLE = load_style()


def _scene(size: int = 96) -> np.ndarray:
    rng = np.random.default_rng(1)
    return rng.integers(0, 255, (size * 2, size * 2)).astype(np.uint8)  # texture to follow


def _frames(offsets: list[tuple[int, int]], size: int = 96) -> np.ndarray:
    world = _scene(size)
    return np.stack([world[40 + dy:40 + dy + size, 40 + dx:40 + dx + size]
                     for dx, dy in offsets])


def test_wobble_scores_higher_than_stillness_or_a_steady_pan() -> None:
    still = camera_shake(_frames([(0, 0)] * 10))
    pan = camera_shake(_frames([(2 * i, 0) for i in range(10)]))  # steady 2 px per frame
    wobble = camera_shake(_frames([(0, 0), (4, 1), (-3, 2), (5, -2), (-4, 0), (3, 3),
                                   (-2, -3), (4, 1), (-5, 2), (2, -1)]))
    assert len(still) == len(pan) == len(wobble) == 10
    assert max(still) < 0.2 and max(pan) < 0.5
    assert np.mean(wobble) > 3


def test_best_start_avoids_the_wobble_and_ties_to_the_middle() -> None:
    shaky = [ShotSample(t=i / 10, shake=1.0 if i < 20 else 0.01) for i in range(100)]
    assert best_start(0.0, 10.0, 6.0, shaky, 0.05) >= 2.0 - 1e-6
    steady = [ShotSample(t=i / 10, shake=0.01) for i in range(100)]
    assert best_start(0.0, 10.0, 6.0, steady, 0.05) == pytest.approx(2.0, abs=0.06)
    assert best_start(0.0, 10.0, 6.0, [], 0.05) == pytest.approx(2.0)
    assert best_start(0.0, 4.0, 6.0, shaky, 0.05) == 0.0  # shorter than asked: all of it


def test_look_answers_are_checked() -> None:
    assert _look_answer({"description": " A river. ", "look": 7}) == ("A river.", 7.0)
    assert _look_answer({"description": "x", "look": 14}) == ("x", 10.0)
    assert _look_answer({"description": 3, "look": "good"}) == ("", None)
    assert _look_answer({"look": True}) == ("", None)
    assert _look_answer(None) == ("", None)


class FakeVision:
    def __init__(self, *answers: dict[str, object] | Exception) -> None:
        self.answers = list(answers)
        self.seen: list[int] = []

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: Sequence[Attachment] = ()) -> dict[str, object]:
        self.seen.append(len(attachments))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_measure_shots_rates_each_clip_and_reuses_the_answers(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    paths = [clips["ok"], clips["other"]]
    bounds = [(0.0, 6.0), (6.0, 12.0)]
    words = [Word(text="Hi", start=1.0, end=1.4, probability=0.9)]  # clip 0 has speech
    transcript = Transcript(language="en", language_probability=1.0, backend="fake", model="fake",
                            duration_s=12.0, words=words)
    fake = FakeVision({"description": "Test card.", "look": 4},
                      {"description": "Another card.", "look": 6})
    shots, warnings = measure_shots(tmp_path, paths, bounds, transcript, STYLE, fake)
    assert warnings == [] and fake.seen == [STYLE.shots.stills_per_clip] * 2
    assert [(c.look, c.description) for c in shots.clips] == [(4, "Test card."),
                                                              (6, "Another card.")]
    assert shots.clips[0].samples == []  # speech: shake isn't needed
    samples = shots.clips[1].samples
    assert len(samples) == pytest.approx(6 * STYLE.shots.sample_fps, abs=2)
    assert samples[0].t == pytest.approx(6.0)  # joined time
    assert clip_notes(shots) == ["Clip 1: Test card.", "Clip 2: Another card."]
    again, _ = measure_shots(tmp_path, paths, bounds, transcript, STYLE, None)  # saved answers
    assert [c.look for c in again.clips] == [4, 6]


def test_a_vision_failure_leaves_looks_out_with_one_warning(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    transcript = Transcript(language="en", language_probability=1.0, backend="fake", model="fake",
                            duration_s=12.0, words=[])
    fake = FakeVision(LLMError("timed out"))
    shots, warnings = measure_shots(tmp_path, [clips["ok"], clips["other"]],
                                    [(0.0, 6.0), (6.0, 12.0)], transcript, STYLE, fake)
    assert len(warnings) == 1 and "timed out" in warnings[0]
    assert fake.seen == [STYLE.shots.stills_per_clip]  # asked once, not again per clip
    assert all(c.look is None and c.samples for c in shots.clips)
