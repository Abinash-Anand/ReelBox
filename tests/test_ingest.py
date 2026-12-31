from pathlib import Path

import pytest

from reelbox.contracts import JobStatus, StageError
from reelbox.stages.ingest import check_input, create_job, file_hash, hdr_warnings
from reelbox.store import save_job


def test_new_recording_gets_version_one(clips: dict[str, Path], tmp_path: Path) -> None:
    result = create_job(clips["ok"], tmp_path)
    assert result.duplicate_of is None and not result.resumed
    assert result.job.version == 1
    assert result.job.id.endswith("-v1") and len(result.job.source_hash) == 64
    assert not (tmp_path / result.job.id).exists()  # create_job writes nothing


def test_finished_recording_is_reported_as_duplicate(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    job = create_job(clips["ok"], tmp_path).job
    job.status = JobStatus.DONE
    save_job(tmp_path, job)
    again = create_job(clips["ok"], tmp_path)
    assert again.duplicate_of is not None and again.duplicate_of.id == job.id


def test_unfinished_recording_is_resumed(clips: dict[str, Path], tmp_path: Path) -> None:
    job = create_job(clips["ok"], tmp_path).job
    job.status = JobStatus.NEEDS_ATTENTION
    save_job(tmp_path, job)
    again = create_job(clips["ok"], tmp_path)
    assert again.resumed and again.job.id == job.id


def test_new_version_makes_v2(clips: dict[str, Path], tmp_path: Path) -> None:
    job = create_job(clips["ok"], tmp_path).job
    job.status = JobStatus.DONE
    save_job(tmp_path, job)
    v2 = create_job(clips["ok"], tmp_path, new_version=True).job
    assert v2.version == 2 and v2.id.endswith("-v2") and v2.source_hash == job.source_hash


def test_different_recordings_get_different_jobs(clips: dict[str, Path], tmp_path: Path) -> None:
    assert create_job(clips["ok"], tmp_path).job.id != create_job(clips["other"], tmp_path).job.id


@pytest.mark.parametrize(
    ("make_path", "message"),
    [
        (lambda c, t: t / "missing.mp4", "Can't find"),
        (lambda c, t: t, "is a folder"),
        (lambda c, t: (t / "notes.txt"), "doesn't look like a video"),
    ],
)
def test_bad_paths_raise_plain_errors(clips, tmp_path, make_path, message) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "notes.txt").write_text("hi")
    with pytest.raises(StageError, match=message):
        create_job(make_path(clips, tmp_path), tmp_path)


def test_check_input_accepts_good_clip(clips: dict[str, Path], tmp_path: Path) -> None:
    info = check_input(create_job(clips["ok"], tmp_path).job)
    assert info.has_audio and info.duration_s > 5


def test_check_input_refuses_too_short_clips(clips: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(StageError, match="only 2.0 s long"):
        check_input(create_job(clips["short"], tmp_path).job)
    # Two short clips together are long enough; a clip without sound is fine (scenery).
    job = create_job([clips["short"], clips["silent"]], tmp_path).job
    check_input(job)
    assert [c.media.has_audio for c in job.sources if c.media] == [True, False]


def test_clips_in_another_order_are_another_job(clips: dict[str, Path], tmp_path: Path) -> None:
    a = create_job([clips["ok"], clips["other"]], tmp_path).job
    b = create_job([clips["other"], clips["ok"]], tmp_path).job
    assert a.source_hash != b.source_hash and a.source_name == "talk+1"
    assert [c.name for c in a.sources] == ["talk", "other"]
    assert create_job([clips["ok"]], tmp_path).job.source_hash == file_hash(clips["ok"])


def test_hdr_clips_are_named_in_a_warning(
    sdr_and_pq: tuple[Path, Path], tmp_path: Path
) -> None:
    sdr, pq = sdr_and_pq
    note = "pq is HDR (HDR10/PQ); it is tone mapped to SDR."
    for clip, expected in [(sdr, []), (pq, [note])]:
        job = create_job(clip, tmp_path / clip.stem).job
        check_input(job)
        assert hdr_warnings(job) == expected
