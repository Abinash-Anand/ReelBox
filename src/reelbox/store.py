"""Reads and writes job folders: jobs/<job-id>/job.json."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel

from reelbox.contracts import Job, utc_now

JOB_FILE = "job.json"


def job_dir(jobs_root: Path, job_id: str) -> Path:
    return jobs_root / job_id


def save_job(jobs_root: Path, job: Job) -> Path:
    """Write job.json atomically, so a crash never leaves half a file."""
    folder = job_dir(jobs_root, job.id)
    folder.mkdir(parents=True, exist_ok=True)
    job.updated_at = utc_now()
    target = folder / JOB_FILE
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(job.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_job(jobs_root: Path, job_id: str) -> Job:
    path = job_dir(jobs_root, job_id) / JOB_FILE
    return Job.model_validate_json(path.read_text(encoding="utf-8"))


def list_jobs(jobs_root: Path) -> list[Job]:
    if not jobs_root.is_dir():
        return []
    jobs = [
        Job.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted(jobs_root.glob(f"*/{JOB_FILE}"))
    ]
    return sorted(jobs, key=lambda j: j.created_at)


def jobs_for_hash(jobs_root: Path, source_hash: str) -> list[Job]:
    """All versions made from the same recording, oldest first."""
    return sorted(
        (j for j in list_jobs(jobs_root) if j.source_hash == source_hash),
        key=lambda j: j.version,
    )


def save_artifact(folder: Path, name: str, model: BaseModel) -> Path:
    """Write a stage's JSON output (e.g. transcript.json) atomically into a job folder."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_artifact[ModelT: BaseModel](folder: Path, name: str, model_type: type[ModelT]) -> ModelT:
    return model_type.model_validate_json((folder / name).read_text(encoding="utf-8"))
