"""Stage 1: turn a video file into a job, catch duplicates, check the input is usable."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from reelbox import media
from reelbox.contracts import Job, JobStatus, MediaInfo, SourceClip, StageError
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


def _check_file(source: Path) -> None:
    if not source.exists():
        raise StageError(f"Can't find {source}.", "Check the path and the file name.")
    if not source.is_file():
        raise StageError(f"{source} is a folder, not a video file.", "Pass video files.")
    if source.suffix.lower() not in VIDEO_SUFFIXES:
        allowed = ", ".join(sorted(VIDEO_SUFFIXES))
        raise StageError(f"{source.name} doesn't look like a video.", f"Supported: {allowed}.")


def joined_hash(hashes: list[str]) -> str:
    """A job's identity: the clip's own hash, or a hash of the clip hashes in order."""
    if len(hashes) == 1:
        return hashes[0]
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


def create_job(
    source: Path | list[Path], jobs_root: Path, new_version: bool = False,
    name: str | None = None,
) -> IngestResult:
    """Find or make the job for one recording or several clips joined in the given order.

    Doesn't write anything; the caller saves the job.
    """
    paths = [source] if isinstance(source, Path) else list(source)
    if not paths:
        raise StageError("No video given.", "Pass one or more video files.")
    for path in paths:
        _check_file(path)
    hashes = [file_hash(path) for path in paths]
    digest = joined_hash(hashes)
    clips = [SourceClip(path=str(p.resolve()), name=p.stem, hash=h)
             for p, h in zip(paths, hashes, strict=True)]
    existing = jobs_for_hash(jobs_root, digest)
    latest = existing[-1] if existing else None

    if latest is not None and not new_version:
        if latest.status is JobStatus.DONE:
            return IngestResult(job=latest, duplicate_of=latest)
        latest.source_path = clips[0].path
        for old, new in zip(latest.sources, clips, strict=False):
            old.path = new.path  # the clips may have moved since
        return IngestResult(job=latest, resumed=True)

    version = (latest.version + 1) if latest else 1
    if name is None:
        name = paths[0].stem if len(paths) == 1 else f"{paths[0].stem}+{len(paths) - 1}"
    job = Job(
        id=f"{digest[:12]}-v{version}",
        source_path=clips[0].path,
        source_name=name,
        source_hash=digest,
        version=version,
        sources=clips,
    )
    return IngestResult(job=job)


def check_input(job: Job) -> MediaInfo:
    """Probe every clip and refuse inputs no later stage can use. Returns the first clip's info.

    Clips without sound are fine (scenery); the joined length must reach MIN_DURATION_S.
    """
    for clip in job.sources:
        clip.media = media.probe(Path(clip.path))
    total = sum(c.media.duration_s for c in job.sources if c.media)
    if total < MIN_DURATION_S:
        what = job.source_name if len(job.sources) == 1 else "The clips together"
        raise StageError(
            f"{what} {'is' if len(job.sources) == 1 else 'are'} only {total:.1f} s long.",
            f"Use at least {MIN_DURATION_S:.0f} s of video.",
        )
    first = job.sources[0].media
    assert first is not None
    return first


def hdr_warnings(job: Job) -> list[str]:
    """One plain note per HDR clip (SPEC 30): it is tone mapped to SDR for the Reel."""
    names = {"pq": "HDR10/PQ", "hlg": "HLG"}
    return [f"{clip.name} is HDR ({names[clip.media.hdr]}); it is tone mapped to SDR."
            for clip in job.sources if clip.media and clip.media.hdr != "none"]
