from pathlib import Path

import pytest

from reelbox.cli import main
from reelbox.contracts import JobStatus
from reelbox.store import list_jobs, load_job


def _run(tmp_path: Path, *args: str) -> int:
    return main(["--jobs-dir", str(tmp_path / "jobs"), *args])


def test_run_finishes_and_saves_job(
    clips: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, "run", str(clips["ok"])) == 0
    [job] = list_jobs(tmp_path / "jobs")
    assert job.status is JobStatus.DONE
    assert job.media is not None and job.media.has_audio
    assert [s.name for s in job.stages] == ["ingest"]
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
    assert _run(tmp_path, "rerun", job.id, "--from", "ingest") == 0
    assert len(load_job(tmp_path / "jobs", job.id).stages) == 2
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
