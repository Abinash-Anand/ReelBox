import pytest
from pydantic import ValidationError

from reelbox.contracts import Job, JobStatus, MediaInfo, StageError

HASH = "a" * 64


def test_job_round_trips_through_json() -> None:
    job = Job(
        id="aaaaaaaaaaaa-v1",
        source_path="/clips/talk.mp4",
        source_name="talk",
        source_hash=HASH,
        version=1,
        media=MediaInfo(
            duration_s=12.5, width=1920, height=1080, fps=30.0, video_codec="h264", has_audio=True
        ),
    )
    again = Job.model_validate_json(job.model_dump_json())
    assert again == job
    assert again.status is JobStatus.WAITING


def test_job_rejects_short_hash_and_version_zero() -> None:
    with pytest.raises(ValidationError):
        Job(id="x", source_path="p", source_name="n", source_hash="abc", version=1)
    with pytest.raises(ValidationError):
        Job(id="x", source_path="p", source_name="n", source_hash=HASH, version=0)


def test_stage_error_carries_message_and_hint() -> None:
    err = StageError("No audio track.", "Record with the microphone on.")
    assert err.message == "No audio track."
    assert "microphone" in str(err)
