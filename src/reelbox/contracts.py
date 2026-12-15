"""Data contracts shared by all stages. Stages import from here, never from each other.

Times are seconds (float) in the source video's timeline.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class StageError(Exception):
    """A stage could not finish. `message` says what happened; `hint` says what to check next."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        return f"{self.message} {self.hint}".strip()


class JobStatus(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    NEEDS_ATTENTION = "needs_attention"


class MediaInfo(BaseModel):
    """What ffprobe reports about the source file."""

    duration_s: float = Field(ge=0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    fps: float = Field(ge=0)
    rotation: int = 0
    video_codec: str
    has_audio: bool
    audio_codec: str | None = None
    audio_sample_rate: int | None = None


class StageRecord(BaseModel):
    """One run of one stage inside a job."""

    name: str
    status: JobStatus
    started_at: datetime
    finished_at: datetime | None = None
    message: str = ""


def utc_now() -> datetime:
    return datetime.now(UTC)


class Job(BaseModel):
    """One recording turned into one Reel version. Stored as jobs/<id>/job.json."""

    id: str
    source_path: str
    source_name: str
    source_hash: str = Field(min_length=64, max_length=64)
    version: int = Field(ge=1)
    status: JobStatus = JobStatus.WAITING
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    media: MediaInfo | None = None
    stages: list[StageRecord] = Field(default_factory=list)
    message: str = ""
    warnings: list[str] = Field(default_factory=list)
