"""Stage 1: turn a video file into a job, catch duplicates, check the input is usable."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from reelbox import media
from reelbox.contracts import Job, JobStatus, MediaInfo, StageError
from reelbox.store import jobs_for_hash

MIN_DURATION_S = 5.0
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class IngestResult:
    job: Job
    duplicate_of: Job | None = None  # set when a finished job already exists for this recording
    resumed: bool = False  # True when an unfinished job for this recording is picked up again


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def create_job(source: Path, jobs_root: Path, new_version: bool = False) -> IngestResult:
    """Find or make the job for `source`. Doesn't write anything; the caller saves the job."""
    if not source.exists():
        raise StageError(f"Can't find {source}.", "Check the path and the file name.")
    if not source.is_file():
        raise StageError(f"{source} is a folder, not a video file.", "Pass one video file.")
    if source.suffix.lower() not in VIDEO_SUFFIXES:
        allowed = ", ".join(sorted(VIDEO_SUFFIXES))
        raise StageError(f"{source.name} doesn't look like a video.", f"Supported: {allowed}.")

    digest = file_hash(source)
    existing = jobs_for_hash(jobs_root, digest)
    latest = existing[-1] if existing else None

    if latest is not None and not new_version:
        if latest.status is JobStatus.DONE:
            return IngestResult(job=latest, duplicate_of=latest)
        latest.source_path = str(source.resolve())
        return IngestResult(job=latest, resumed=True)

    version = (latest.version + 1) if latest else 1
    job = Job(
        id=f"{digest[:12]}-v{version}",
        source_path=str(source.resolve()),
        source_name=source.stem,
        source_hash=digest,
        version=version,
    )
    return IngestResult(job=job)


def check_input(job: Job) -> MediaInfo:
    """Probe the source and refuse inputs no later stage can use."""
    info = media.probe(Path(job.source_path))
    if not info.has_audio:
        raise StageError(
            f"{job.source_name} has no audio track.",
            "ReelBox edits by what you say; record with sound and try again.",
        )
    if info.duration_s < MIN_DURATION_S:
        raise StageError(
            f"{job.source_name} is only {info.duration_s:.1f} s long.",
            f"Use a recording of at least {MIN_DURATION_S:.0f} s.",
        )
    return info
