"""Command line and pipeline runner. The only module that changes a job's status."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from reelbox.config import load_style
from reelbox.contracts import Job, JobStatus, StageError, StageRecord, Style, utc_now
from reelbox.stages import ingest, transcribe
from reelbox.store import job_dir, list_jobs, load_job, save_job

DEFAULT_JOBS_DIR = Path("jobs")


@dataclass
class StageContext:
    jobs_root: Path
    style: Style

    def folder(self, job: Job) -> Path:
        return job_dir(self.jobs_root, job.id)


def make_transcriber(style: Style) -> transcribe.Transcriber:
    """Tests replace this to avoid loading a real model."""
    return transcribe.FasterWhisperBackend(style.transcription)


# A stage does its work and returns warnings to show the user.
StageFn = Callable[[Job, StageContext], list[str]]


def _stage_ingest(job: Job, ctx: StageContext) -> list[str]:
    job.media = ingest.check_input(job)
    return []


def _stage_transcribe(job: Job, ctx: StageContext) -> list[str]:
    result = transcribe.transcribe(
        ctx.folder(job), Path(job.source_path), ctx.style.transcription, make_transcriber(ctx.style)
    )
    return result.warnings


# Stages in run order. Later milestones append plan, frame and render.
STAGES: list[tuple[str, StageFn]] = [
    ("ingest", _stage_ingest),
    ("transcribe", _stage_transcribe),
]
STAGE_NAMES = [name for name, _ in STAGES]


def _current_warnings(job: Job) -> list[str]:
    """Warnings from the latest run of each stage, in stage order."""
    latest: dict[str, StageRecord] = {}
    for record in job.stages:
        latest[record.name] = record
    return [w for name in STAGE_NAMES if name in latest for w in latest[name].warnings]


def run_pipeline(job: Job, ctx: StageContext, from_stage: str | None = None) -> Job:
    """Run stages from `from_stage` (default: the first) to the end, saving status as it goes."""
    jobs_root = ctx.jobs_root
    start = STAGE_NAMES.index(from_stage) if from_stage else 0
    job.status, job.message = JobStatus.RUNNING, ""
    save_job(jobs_root, job)
    for name, stage in STAGES[start:]:
        record = StageRecord(name=name, status=JobStatus.RUNNING, started_at=utc_now())
        job.stages.append(record)
        save_job(jobs_root, job)
        try:
            record.warnings = stage(job, ctx)
        except StageError as err:
            record.status, record.finished_at, record.message = (
                JobStatus.NEEDS_ATTENTION, utc_now(), str(err),
            )
            job.status, job.message = JobStatus.NEEDS_ATTENTION, f"{name}: {err}"
            save_job(jobs_root, job)
            return job
        except Exception as err:  # unexpected bug: keep the job inspectable, don't lose it
            record.status, record.finished_at = JobStatus.NEEDS_ATTENTION, utc_now()
            record.message = f"Unexpected error: {err!r}"
            job.status = JobStatus.NEEDS_ATTENTION
            job.message = f"{name} failed unexpectedly ({type(err).__name__}). See job.json."
            save_job(jobs_root, job)
            raise
        record.status, record.finished_at = JobStatus.DONE, utc_now()
        job.warnings = _current_warnings(job)
        save_job(jobs_root, job)
    job.status, job.message = JobStatus.DONE, "All stages finished."
    save_job(jobs_root, job)
    return job


def _report(job: Job) -> int:
    if job.status is JobStatus.DONE:
        print(f"Done: {job.source_name} (job {job.id}).")
        for warning in job.warnings:
            print(f"  Warning: {warning}")
        return 0
    print(f"Needs attention: {job.source_name} (job {job.id}).")
    print(f"  {job.message}")
    print(f"  Fix it, then run: reelbox rerun {job.id}")
    return 1


def _context(args: argparse.Namespace) -> StageContext:
    return StageContext(jobs_root=args.jobs_dir, style=load_style(args.style))


def cmd_run(args: argparse.Namespace) -> int:
    jobs_root: Path = args.jobs_dir
    try:
        ctx = _context(args)
        result = ingest.create_job(Path(args.video), jobs_root, new_version=args.new_version)
    except StageError as err:
        print(f"Can't start: {err}", file=sys.stderr)
        return 1
    if result.duplicate_of is not None:
        done = result.duplicate_of
        print(f"Already made: {done.source_name} is job {done.id} (version {done.version}).")
        print("  To make another version on purpose: reelbox run --new-version <video>")
        return 0
    if result.resumed:
        print(f"Picking up unfinished job {result.job.id}.")
    else:
        print(f"New job {result.job.id} for {result.job.source_name}.")
    return _report(run_pipeline(result.job, ctx))


def cmd_rerun(args: argparse.Namespace) -> int:
    jobs_root: Path = args.jobs_dir
    try:
        job = load_job(jobs_root, args.job_id)
    except FileNotFoundError:
        print(f"No job called {args.job_id}. List jobs with: reelbox status", file=sys.stderr)
        return 1
    try:
        ctx = _context(args)
    except StageError as err:
        print(f"Can't start: {err}", file=sys.stderr)
        return 1
    if not Path(job.source_path).is_file():
        print(f"The recording for {job.id} is gone: {job.source_path}", file=sys.stderr)
        return 1
    return _report(run_pipeline(job, ctx, from_stage=args.from_stage))


def cmd_status(args: argparse.Namespace) -> int:
    jobs = list_jobs(args.jobs_dir)
    if args.job_id:
        jobs = [j for j in jobs if j.id == args.job_id]
        if not jobs:
            print(f"No job called {args.job_id}.", file=sys.stderr)
            return 1
    if not jobs:
        print("No jobs yet. Start one with: reelbox run <video>")
        return 0
    for job in jobs:
        print(f"{job.id}  {job.status.value:<15}  {job.source_name}")
        if job.message and job.status is not JobStatus.DONE:
            print(f"    {job.message}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reelbox", description="Raw recordings in, Reels out.")
    parser.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR,
                        help="where job folders live (default: ./jobs)")
    parser.add_argument("--style", type=Path, default=None,
                        help="style guide YAML (default: config/style.yaml in the repo)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="make a Reel from a recording")
    run.add_argument("video")
    run.add_argument("--new-version", action="store_true",
                     help="make a new version even if this recording was already done")
    run.set_defaults(func=cmd_run)

    rerun = sub.add_parser("rerun", help="run a job again, optionally from one stage")
    rerun.add_argument("job_id")
    rerun.add_argument("--from", dest="from_stage", choices=STAGE_NAMES, default=None)
    rerun.set_defaults(func=cmd_rerun)

    status = sub.add_parser("status", help="list jobs and their status")
    status.add_argument("job_id", nargs="?")
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
