from pathlib import Path

import pytest

from conftest import FakeTranscriber
from reelbox import cli, evaluate
from reelbox.cli import main
from reelbox.config import load_style
from reelbox.contracts import EditPlan, EvalReport, JobStatus, Segment, StageError, Word
from reelbox.store import job_dir, list_jobs, load_job

STYLE = load_style(Path("config/style.yaml"))
WORDS = [
    Word(text=t, start=s, end=s + 0.3, probability=0.9)
    for t, s in [("We", 0.3), ("start.", 0.7), ("Then", 1.8), ("more.", 2.2),
                 ("Big", 3.3), ("news!", 3.7)]
]


@pytest.fixture(autouse=True)
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "make_transcriber", lambda style: FakeTranscriber(words=WORDS))
    monkeypatch.setattr(cli, "make_face_detector", lambda style: None)
    monkeypatch.setattr(cli, "make_llm", lambda style: None)
    monkeypatch.setattr(cli, "make_proofreader", lambda style: None)
    monkeypatch.setattr(cli, "make_director", lambda style: None)
    monkeypatch.setattr(cli, "make_vision", lambda style: None)
    monkeypatch.setattr(cli, "make_writer", lambda style: None)


def _finished(clips: dict[str, Path], tmp_path: Path) -> tuple[Path, str]:
    jobs = tmp_path / "jobs"
    assert main(["--jobs-dir", str(jobs), "--out-dir", str(tmp_path / "out"),
                 "run", str(clips["ok"])]) == 0
    [job] = list_jobs(jobs)
    return jobs, job.id


def _report(label: str, hard: dict[str, bool], metrics: dict[str, float]) -> EvalReport:
    return EvalReport(job_id="j", label=label, style_digest="x", kind="final",
                      hard=hard, metrics=metrics)


def test_same_job_scored_twice_gives_identical_metrics(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    jobs, job_id = _finished(clips, tmp_path)
    job = load_job(jobs, job_id)
    folder = job_dir(jobs, job_id)
    first = evaluate.evaluate(job, folder, STYLE, "a")
    second = evaluate.evaluate(job, folder, STYLE, "b")
    assert first.metrics == second.metrics and first.hard == second.hard
    assert all(first.hard.values()), first.hard
    assert "hook_first: rule plan, no hook picked" in first.skipped
    assert {"length_s", "cuts_per_min", "longest_pause_ms", "true_peak_db"} <= set(first.metrics)


def test_a_cut_inside_a_word_fails_that_check(clips: dict[str, Path], tmp_path: Path) -> None:
    jobs, job_id = _finished(clips, tmp_path)
    folder = job_dir(jobs, job_id)
    path = folder / "edit_plan.json"
    plan = EditPlan.model_validate_json(path.read_text())
    plan.segments = [Segment(start=0.2, end=1.85), Segment(start=3.2, end=4.2)]  # inside "Then"
    path.write_text(plan.model_dump_json())
    report = evaluate.evaluate(load_job(jobs, job_id), folder, STYLE, "cut")
    assert report.hard["no_cut_inside_word"] is False


def test_cuts_inside_words_ignores_dropped_words_and_near_edges() -> None:
    from reelbox.contracts import Transcript

    transcript = Transcript(language="en", language_probability=1, duration_s=5,
                            backend="fake", model="fake", words=WORDS)
    inside = [Segment(start=0.0, end=0.85)]  # in the middle of "start." (0.7-1.0)
    assert evaluate.cuts_inside_words(inside, transcript, [], 0.03) == ["start. (0.85 s)"]
    assert evaluate.cuts_inside_words(inside, transcript, [1], 0.03) == []
    near_edge = [Segment(start=0.0, end=0.98)]
    assert evaluate.cuts_inside_words(near_edge, transcript, [], 0.03) == []


def test_unfinished_job_names_the_stage_to_rerun(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    jobs, job_id = _finished(clips, tmp_path)
    job = load_job(jobs, job_id)
    job.status = JobStatus.NEEDS_ATTENTION
    job.stages[-1].status = JobStatus.NEEDS_ATTENTION
    with pytest.raises(StageError, match="--from post"):
        evaluate.ensure_done(job)


def test_compare_marks_better_worse_same_and_changed() -> None:
    before = _report("a", {"true_peak": False, "size": True},
                     {"true_peak_db": 0.9, "longest_pause_ms": 300, "cuts_per_min": 10,
                      "caption_lag_ms": 100})
    after = _report("b", {"true_peak": True, "size": True},
                    {"true_peak_db": -1.5, "longest_pause_ms": 500, "cuts_per_min": 12,
                     "caption_lag_ms": 100.5})
    verdicts = {r.name: r.verdict for r in evaluate.compare(before, after, 0.01)}
    assert verdicts == {
        "true_peak": "better", "size": "same", "true_peak_db": "better",
        "longest_pause_ms": "worse", "cuts_per_min": "changed", "caption_lag_ms": "same",
    }


def test_set_keeps_tune_and_held_out_totals_apart() -> None:
    reports = {
        "t1": _report("x", {"a": True, "b": True}, {"length_s": 40}),
        "t2": _report("x", {"a": True, "b": False}, {"length_s": 50}),
        "h1": _report("x", {"a": False, "b": False}, {"length_s": 20}),
    }
    scored: list[str] = []

    def score(job_id: str) -> EvalReport:
        scored.append(job_id)
        return reports[job_id]

    totals = evaluate.evaluate_set({"tune": ["t1", "t2"], "held_out": ["h1"]}, score)
    assert (totals["tune"].hard_passed, totals["tune"].hard_total) == (3, 4)
    assert (totals["held_out"].hard_passed, totals["held_out"].hard_total) == (0, 2)
    assert totals["tune"].means["length_s"] == 45 and totals["held_out"].means["length_s"] == 20
    assert scored == ["t1", "t2", "h1"]


def test_loudness_jumps_skip_silence() -> None:
    timeline = [(t / 10, -20.0 if t <= 30 else -8.0) for t in range(1, 60)]
    assert evaluate.loudness_jumps(timeline, [3.0], -50) == [pytest.approx(12.0)]
    quiet = [(t / 10, -90.0) for t in range(1, 60)]
    assert evaluate.loudness_jumps(quiet, [3.0], -50) == []
    # short-term: compares the 3 s before with the 3 s after; near the end, the last value
    assert evaluate.loudness_jumps(timeline, [2.0], -50, 3.0) == [pytest.approx(12.0)]
    assert evaluate.loudness_jumps(timeline, [4.0], -50, 3.0) == [pytest.approx(0.0)]


def test_contact_times_cover_cuts_and_stay_inside_the_reel() -> None:
    times = evaluate.contact_times(5.0, [2.5], 2.0, 30)
    assert times == [0.0, 2.0, 2.47, 2.52, 4.0]
    assert evaluate.contact_times(4.0, [], 2.0, 30) == [0.0, 2.0]


def test_voice_snr_is_speech_over_the_noise_floor() -> None:
    import numpy as np

    from reelbox.evaluate import voice_snr_db

    rate = 16000
    t = np.arange(rate * 4) / rate
    noise = 0.001 * np.random.default_rng(1).standard_normal(len(t))
    speech = np.where((t % 1.0) < 0.6, 0.3 * np.sin(2 * np.pi * 220 * t), 0.0)
    snr = voice_snr_db((speech + noise).astype(np.float32), rate)
    assert snr is not None and 45 < snr < 55  # 0.21 rms vs 0.001 rms
    assert voice_snr_db(np.zeros(rate, dtype=np.float32), rate) is None  # digital silence


def test_face_in_frame_looks_at_the_rendered_reel(
    clips: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from reelbox.contracts import CropBox, Framing, JobFraming
    from reelbox.stages import frame
    from reelbox.stages.frame import Face

    found: list[list[Face]] = []

    class FakeDetector:
        def __init__(self, model: Path, min_confidence: float) -> None:
            pass

        def detect(self, frame: object) -> list[Face]:
            return found.pop(0)

    monkeypatch.setattr(frame, "YuNetDetector", FakeDetector)
    face = Framing(source_width=640, source_height=360, method="face",
                   crop=CropBox(x=218, y=0, width=202, height=360))
    segments = [Segment(start=0.5, end=1.5), Segment(start=2.0, end=3.0),
                Segment(start=4.0, end=5.0, kind="scene")]
    bounds = [(0.0, 6.0)]
    whole = Face(x=100, y=200, w=60, h=80, score=0.9)
    clipped = Face(x=5, y=200, w=60, h=80, score=0.9)  # half out of the left edge
    # piece 1: a whole face at once; piece 2: clipped, or nothing, at every look and scale
    found[:] = [[whole]] + [[clipped], []] * 3
    share = evaluate.face_in_frame_share(clips["ok"], JobFraming(clips=[face]), bounds,
                                         segments, [0.0, 0.0, 0.0], STYLE, (1080, 1920))
    assert share == 0.5 and found == []  # the scene is not checked
    found[:] = [[], [], [], [whole]]  # a turned head first, then the face at half scale
    one = evaluate.face_in_frame_share(clips["ok"], JobFraming(clips=[face]), bounds,
                                       segments[:1], [0.0], STYLE, (1080, 1920))
    assert one == 1.0 and found == []
    center = face.model_copy(update={"method": "center"})
    assert evaluate.face_in_frame_share(clips["ok"], JobFraming(clips=[center]), bounds,
                                        segments, [0.0, 0.0, 0.0], STYLE, (1080, 1920)) is None
    hidden = evaluate.face_in_frame_share(clips["ok"], JobFraming(clips=[face]), bounds,
                                          segments[:1], [0.0], STYLE, (1080, 1920),
                                          covered=[(0.0, 5.0)])
    assert hidden is None  # all of it under b-roll: nothing to look at
