from pathlib import Path

import pytest

from conftest import FakeTranscriber
from reelbox import cli
from reelbox.cli import main
from reelbox.contracts import JobStatus
from reelbox.store import list_jobs, load_job


@pytest.fixture(autouse=True)
def fake_whisper(monkeypatch: pytest.MonkeyPatch) -> FakeTranscriber:
    fake = FakeTranscriber()
    monkeypatch.setattr(cli, "make_transcriber", lambda style: fake)
    return fake


def _run(tmp_path: Path, *args: str) -> int:
    return main(["--jobs-dir", str(tmp_path / "jobs"), *args])


def test_run_finishes_and_saves_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE
    assert job.media is not None and job.media.has_audio
    assert [s.name for s in job.stages] == ["ingest", "transcribe"]
    assert (tmp_path / "jobs" / job.id / "transcript.json").is_file()
    assert "Done:" in capsys.readouterr().out


def test_second_run_reports_duplicate_and_new_version_makes_v2(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, "run", str(clips["ok"]))
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    assert "Already made" in capsys.readouterr().out
    assert len(list_jobs(tmp_path / "jobs")) == 1
    assert _run(tmp_path, "run", "--new-version", str(clips["ok"])) == 0
    assert [j.version for j in list_jobs(tmp_path / "jobs")] == [1, 2]


def test_unusable_clip_needs_attention_then_rerun_works(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["silent"])) == 1
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.NEEDS_ATTENTION and "no audio" in job.message
    out = capsys.readouterr().out
    assert "Needs attention" in out and f"reelbox rerun {job.id}" in out

    # Running the same file again resumes the unfinished job instead of making a new one.
    assert _run(tmp_path, "run", str(clips["silent"])) == 1
    assert "Picking up unfinished job" in capsys.readouterr().out
    assert len(list_jobs(tmp_path / "jobs")) == 1


def test_rerun_from_stage_and_unknown_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, "run", str(clips["ok"]))
    [job] = list_jobs(tmp_path / "jobs")
    assert _run(tmp_path, "rerun", job.id, "--from", "transcribe") == 0
    names = [s.name for s in load_job(tmp_path / "jobs", job.id).stages]
    assert names == ["ingest", "transcribe", "transcribe"]
    assert _run(tmp_path, "rerun", "nope-v1") == 1
    assert "No job called nope-v1" in capsys.readouterr().err


def test_missing_file_fails_without_creating_a_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(tmp_path / "missing.mp4")) == 1
    assert "Can't find" in capsys.readouterr().err
    assert list_jobs(tmp_path / "jobs") == []


def test_status_lists_jobs(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "status") == 0
    assert "No jobs yet" in capsys.readouterr().out
    _run(tmp_path, "run", str(clips["short"]))
    capsys.readouterr()
    assert _run(tmp_path, "status") == 0
    out = capsys.readouterr().out
    assert "needs_attention" in out and "only" in out


def test_no_speech_needs_attention(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber
) -> None:
    fake_whisper.words = []
    assert _run(tmp_path, "run", str(clips["ok"])) == 1
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.NEEDS_ATTENTION and "No speech found" in job.message


def test_language_warning_is_shown_once_after_rerun(
    clips: dict[str, Path], tmp_path: Path, fake_whisper: FakeTranscriber,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_whisper.language = "fr"
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert len(job.warnings) == 1
    _run(tmp_path, "rerun", job.id, "--from", "transcribe")
    assert len(load_job(tmp_path / "jobs", job.id).warnings) == 1
    assert "Warning: Detected language 'fr'" in capsys.readouterr().out


def test_bad_style_file_is_reported(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "style.yaml"
    bad.write_text("transcription: {model: tiny}\n")
    assert main(["--jobs-dir", str(tmp_path / "jobs"), "--style", str(bad),
                 "run", str(clips["ok"])]) == 1
    assert "style guide style.yaml has a problem" in capsys.readouterr().err
