"""Command line and pipeline runner. The only module that changes a job's status."""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from reelbox import broll, cues, evaluate, proofread, shots
from reelbox.config import (
    job_style,
    load_clip_set,
    load_style,
    merge_patch,
    parse_override,
    read_patch,
)
from reelbox.contracts import (
    CachedPick,
    EditPlan,
    EvalReport,
    Job,
    JobFraming,
    JobStatus,
    OutputFormat,
    PacingStyle,
    Segment,
    Shots,
    StageError,
    StageRecord,
    StoryPick,
    Style,
    Transcript,
    Verdict,
    Verdicts,
    utc_now,
)
from reelbox.llm import LLMClient, LLMError, ask_cached
from reelbox.stages import frame, ingest, plan, post, render, transcribe
from reelbox.store import job_dir, list_jobs, load_artifact, load_job, save_artifact, save_job
from reelbox.timeline import clip_bounds, output_duration, overlaps
from reelbox.watch import FolderWatcher, move_to_done, videos_in

DEFAULT_JOBS_DIR = Path("jobs")
DEFAULT_OUT_DIR = Path("out")


@dataclass
class StageContext:
    jobs_root: Path
    style: Style
    out_dir: Path = DEFAULT_OUT_DIR
    preview: bool = False
    refresh_llm: bool = False
    resolution: str | None = None  # --resolution, else the job's, else the style's
    fps: str | None = None  # --fps (30, 60, source), else the job's, else the style's

    def folder(self, job: Job) -> Path:
        return job_dir(self.jobs_root, job.id)


def make_transcriber(style: Style) -> transcribe.Transcriber:
    """Tests replace this to avoid loading a real model."""
    return transcribe.FasterWhisperBackend(style.transcription)


def make_face_detector(style: Style) -> frame.FaceDetector | None:
    """Tests replace this; None means a plain centre crop."""
    model = Path(style.base_dir) / style.framing.face_model
    return frame.YuNetDetector(model, style.framing.min_confidence)


def make_llm(style: Style) -> LLMClient | None:
    """Tests replace this; None means no API key is set."""
    return LLMClient.from_env(style.llm)


def make_director(style: Style) -> LLMClient | None:
    """The client that orders the story arc and picks on-screen words (tests replace it)."""
    return LLMClient.from_env(style.llm)


def make_proofreader(style: Style) -> LLMClient | None:
    """The client for proofreading (tests replace it separately from the story model)."""
    return LLMClient.from_env(style.llm)


def make_vision(style: Style) -> LLMClient | None:
    """The client that rates and describes clips (tests replace it separately)."""
    return LLMClient.from_env(style.llm)


def make_writer(style: Style) -> LLMClient | None:
    """The client that writes the post text (tests replace it separately)."""
    return LLMClient.from_env(style.llm)


# A stage does its work and returns warnings to show the user.
StageFn = Callable[[Job, StageContext], list[str]]


def _stage_ingest(job: Job, ctx: StageContext) -> list[str]:
    job.media = ingest.check_input(job)
    return ingest.hdr_warnings(job)


def _ensure_media(job: Job) -> None:
    """Jobs from before multi-clip support (or reruns from a later stage) need clip lengths."""
    if job.media is None or any(clip.media is None for clip in job.sources):
        job.media = ingest.check_input(job)


def _stage_transcribe(job: Job, ctx: StageContext) -> list[str]:
    _ensure_media(job)
    clips = [(Path(c.path), c.media.duration_s if c.media else 0.0,
              bool(c.media and c.media.has_audio)) for c in job.sources]
    folder = ctx.folder(job)
    result = transcribe.transcribe(
        folder, clips, ctx.style.transcription, make_transcriber(ctx.style)
    )
    if not ctx.style.proofread.enabled or not result.transcript.words:
        return result.warnings
    client = make_proofreader(ctx.style)
    wav = folder / transcribe.AUDIO_FILE
    checked = proofread.proofread(
        folder, result.transcript, ctx.style.proofread, ctx.style.base_dir, client,
        ctx.style.llm.plan_model, wav.read_bytes() if wav.is_file() else None, client,
        ctx.refresh_llm,
    )
    if checked.transcript.fixes or checked.transcript.unheard:
        save_artifact(folder, transcribe.TRANSCRIPT_FILE, checked.transcript)
    return result.warnings + checked.warnings


def _load[M: BaseModel](folder: Path, name: str, model: type[M], stage: str) -> M:
    try:
        return load_artifact(folder, name, model)
    except FileNotFoundError as err:
        raise StageError(f"{name} is missing.", f"Run: reelbox rerun <job> --from {stage}") from err


def _stage_plan(job: Job, ctx: StageContext) -> list[str]:
    _ensure_media(job)
    folder = ctx.folder(job)
    transcript = _load(folder, transcribe.TRANSCRIPT_FILE, Transcript, "transcribe")
    bounds = clip_bounds(job.sources)
    seen: Shots | None = None
    notes: list[str] = []
    if ctx.style.shots.enabled:
        seen, notes = shots.measure_shots(
            folder, [Path(c.path) for c in job.sources], bounds, transcript, ctx.style,
            make_vision(ctx.style) if ctx.style.shots.vision else None, ctx.refresh_llm)
        save_artifact(folder, shots.SHOTS_FILE, seen)
    scenes = plan.find_scenes(transcript, bounds, ctx.style.pacing, seen,
                              ctx.style.shots.center_weight, _slow_clips(job, ctx))
    pacing = plan.speech_pacing(ctx.style.pacing, scenes)  # leaves the scenes their minimum
    speech: plan.PlanResult | None = None
    looks = shots.looks_by_clip(seen)
    if transcript.words:
        if ctx.style.llm.enabled:
            speech, told = _story_plan(folder, transcript, ctx, pacing, job.brief,
                                       shots.clip_notes(seen))
            notes += told
        if speech is None:
            speech = plan.plan_edit(transcript, pacing, ctx.style.captions)
    target = ctx.style.pacing.max_length_s
    budget = target
    arc: list[tuple[str, plan.Beat]] | None = None
    for _ in range(LENGTH_PASSES):  # transitions overlap pieces: scenes fill what they take
        full = ctx.style.pacing.model_copy(update={"max_length_s": budget})
        result = plan.with_scenes(speech, scenes, bounds, transcript, full,
                                  ctx.style.captions.min_duration_s, looks)
        if arc is None:  # decided once; later passes only shorten scenes
            arc, told = _story_arc(folder, result.plan, bounds, transcript, scenes, ctx,
                                   job.brief, seen)
            notes += told
        arranged = plan.arrange(result.plan, bounds, transcript.words, scenes, arc)
        held = plan.hold_short_captions(arranged, transcript, bounds,
                                        ctx.style.captions.min_duration_s)
        edit = plan.with_look(held, bounds, ctx.style.transitions, ctx.style.graphics,
                              ctx.style.captions.min_duration_s)
        planned = sum(s.played for s in edit.segments)
        played = output_duration(edit.segments,
                                 overlaps(edit.segments, edit.transitions, bounds))
        if planned < budget - LENGTH_SLACK_S or played >= target - LENGTH_SLACK_S:
            break  # all the material is in, or the Reel is as long as asked
        budget += target - played
    edit = plan.with_word_times(edit, transcript)
    if job.broll_dir and ctx.style.broll.enabled:
        overlays, told = broll.plan_broll(
            folder, edit, transcript, Path(job.broll_dir), ctx.style, make_vision(ctx.style),
            make_llm(ctx.style), ctx.refresh_llm)
        edit = edit.model_copy(update={"broll": overlays})
        notes += told
    picks, told = _cue_picks(folder, edit, transcript, ctx)
    notes += told
    edit = edit.model_copy(update={"cues": cues.plan_cues(
        edit, transcript, ctx.style.motion, ctx.style.cues, picks)})
    save_artifact(folder, plan.PLAN_FILE, edit)
    return notes + result.warnings


def _cue_picks(folder: Path, edit: EditPlan, transcript: Transcript, ctx: StageContext,
               ) -> tuple[tuple[list[int], list[tuple[int, str]]] | None, list[str]]:
    """GWDG's keyword pops and stat cards (llm/cues.json), or None for the rules."""
    style = ctx.style
    if not (style.cues.enabled and style.cues.llm and style.llm.enabled) or \
            not cues.kept_words(edit, transcript):
        return None, []
    minutes = sum(s.played for s in edit.segments) / 60
    system, user = cues.cue_prompt(edit, transcript, style.cues, minutes)
    try:
        answer = ask_cached(make_director(style), folder, cues.CUES_ANSWER, system, user,
                            style.llm.plan_model, refresh=ctx.refresh_llm)
    except LLMError as err:
        return None, [f"Picking the on-screen words failed ({err}); the rules picked them."]
    if answer is None:
        return None, []
    picks = cues.read_cue_answer(answer, edit, transcript)
    if picks is None:
        return None, ["The model's on-screen words didn't fit; the rules picked them."]
    return picks, []


ARC_MIN_BLOCKS = 3  # fewer blocks: nothing to arrange


def _story_arc(
    folder: Path, edit: EditPlan, bounds: list[tuple[float, float]], transcript: Transcript,
    scenes: list[Segment], ctx: StageContext, brief: str | None, seen: Shots | None,
) -> tuple[list[tuple[str, plan.Beat]], list[str]]:
    """Hook -> build -> payoff for the plan's blocks: GWDG's order for the brief (cached in
    llm/arc.json), else the recording order (with a warning when asking went wrong)."""
    style = ctx.style
    blocks = plan.plan_blocks(edit, bounds, transcript.words, scenes)
    kept = plan.source_arc(blocks)
    if style.pacing.arc != "llm" or not style.llm.enabled or len(blocks) < ARC_MIN_BLOCKS:
        return kept, []
    notes = {c.clip: c.description for c in seen.clips if c.description} if seen else {}
    system, user = plan.arc_prompt(blocks, brief, notes)
    try:
        answer = ask_cached(make_director(style), folder, plan.ARC_ANSWER, system, user,
                            style.llm.plan_model, refresh=ctx.refresh_llm)
    except LLMError as err:
        return kept, [f"Ordering the story failed ({err}); the recording order is kept."]
    if answer is None:  # no key: the story pick already said so
        return kept, []
    arc = plan.read_arc(answer, blocks)
    if arc is None:
        return kept, ["The model's story order didn't fit the clips; the recording order "
                      "is kept."]
    return arc, []


LENGTH_PASSES = 4  # plan passes to fill the length despite transition overlaps
LENGTH_SLACK_S = 0.3


def _story_plan(
    folder: Path, transcript: Transcript, ctx: StageContext, pacing: PacingStyle,
    brief: str | None = None, clip_notes: list[str] | None = None,
) -> tuple[plan.PlanResult | None, list[str]]:
    """Ask the LLM for the hook and story (or reuse its cached answer).

    Returns None and a warning when the rule plan must be used instead.
    """
    style = ctx.style
    sentences = plan.split_sentences(transcript.words)
    if len(sentences) < 2:
        return None, []  # nothing to choose between
    system, user = plan.story_prompt(transcript, sentences, pacing, brief, clip_notes)
    model = style.llm.plan_model
    digest = hashlib.sha256("\0".join([model, system, user]).encode()).hexdigest()
    pick: StoryPick | None = None
    if not ctx.refresh_llm and (folder / plan.PICK_FILE).is_file():
        try:
            cached = load_artifact(folder, plan.PICK_FILE, CachedPick)
        except (ValueError, OSError):
            cached = None
        if cached is not None and cached.prompt_sha256 == digest:
            pick = cached.pick
    fallback = "Kept the recording's order, without a hook."
    fresh = pick is None
    if pick is None:
        client = make_llm(style)
        if client is None:
            return None, [f"{style.llm.api_key_env} is not set, so no hook was picked. {fallback}"]
        try:
            pick = StoryPick.model_validate(client.chat_json(system, user))
        except LLMError as err:
            return None, [f"Picking the hook failed: {err} {fallback}"]
        except ValidationError:
            return None, [f"The model's hook pick was not in the expected form. {fallback}"]
    try:
        result = plan.plan_story(transcript, pacing, style.captions, pick)
    except plan.PickError as err:
        return None, [f"The model's hook pick can't be used: {err} {fallback}"]
    if fresh:
        record = CachedPick(prompt_sha256=digest, model=model, pick=pick)
        save_artifact(folder, plan.PICK_FILE, record)
    return result, []


def _stage_frame(job: Job, ctx: StageContext) -> list[str]:
    _ensure_media(job)
    folder = ctx.folder(job)
    edit = _load(folder, plan.PLAN_FILE, EditPlan, "plan")
    framing, warnings = frame.plan_job_framing(
        job.sources, clip_bounds(job.sources), edit, ctx.style.framing, ctx.style.safe_zone,
        make_face_detector(ctx.style), ctx.style.motion,
    )
    frame.stabilize_clips(framing, job.sources, clip_bounds(job.sources), edit,
                          _optional(folder, shots.SHOTS_FILE, Shots), ctx.style.shots,
                          ctx.style.stabilize, folder)
    save_artifact(folder, frame.FRAMING_FILE, framing)
    return warnings


def output_path(job: Job, ctx: StageContext) -> Path:
    return ctx.out_dir / f"{job.source_name}_v{job.version}.mp4"


def _optional[M: BaseModel](folder: Path, name: str, model: type[M]) -> M | None:
    try:
        return load_artifact(folder, name, model)
    except (FileNotFoundError, ValueError):
        return None


def _stage_post(job: Job, ctx: StageContext) -> list[str]:
    """Cover image and post text next to a final Reel (previews get none)."""
    if ctx.preview or not ctx.style.post.enabled or job.output is None \
            or job.output.kind != "final":
        return []
    folder = ctx.folder(job)
    edit = _load(folder, plan.PLAN_FILE, EditPlan, "plan")
    result = post.make_post(
        folder, Path(job.output.path), edit,
        _optional(folder, transcribe.TRANSCRIPT_FILE, Transcript),
        _optional(folder, shots.SHOTS_FILE, Shots), clip_bounds(job.sources),
        job.output.fps or _job_format(job, ctx)[0].fps,
        ctx.style, job.title, job.brief, make_vision(ctx.style), make_writer(ctx.style),
        ctx.refresh_llm, [Path(clip.path) for clip in job.sources],
        _optional(folder, frame.FRAMING_FILE, JobFraming))
    return result.warnings


def _job_format(job: Job, ctx: StageContext) -> tuple[OutputFormat, list[str]]:
    """The size and rate this run renders at: asked for now, else kept by the job."""
    kept = job.output_format
    return render.output_format(
        ctx.style, job.media,
        ctx.resolution or (kept.resolution if kept else None),
        ctx.fps or (f"{kept.fps:g}" if kept else None),
    )


def _slow_clips(job: Job, ctx: StageContext) -> dict[int, float]:
    """Clips whose scenery may play at `motion.scene_speed`: those with the frames for it
    (a 60 fps clip in a 30 fps Reel at half speed), so slow motion never repeats frames."""
    motion = ctx.style.motion
    if motion.scene_speed >= 1.0:
        return {}
    fps = _job_format(job, ctx)[0].fps
    return {k: motion.scene_speed for k, clip in enumerate(job.sources)
            if clip.media is not None and render.snap_fps(clip.media.fps, ctx.style)
            * motion.scene_speed >= fps * motion.slow_min_frame_share}


def _stage_render(job: Job, ctx: StageContext) -> list[str]:
    _ensure_media(job)
    folder = ctx.folder(job)
    edit = _load(folder, plan.PLAN_FILE, EditPlan, "plan")
    framing = _load(folder, frame.FRAMING_FILE, JobFraming, "frame")
    fmt, notes = _job_format(job, ctx)
    if not ctx.preview:
        job.output_format = fmt
    result = render.render(
        folder, job.sources, edit, framing, ctx.style, output_path(job, ctx), ctx.preview,
        fmt=fmt, title=job.title,
    )
    job.output = result.output
    return (notes if not ctx.preview else []) + result.warnings


# Stages in run order.
STAGES: list[tuple[str, StageFn]] = [
    ("ingest", _stage_ingest),
    ("transcribe", _stage_transcribe),
    ("plan", _stage_plan),
    ("frame", _stage_frame),
    ("render", _stage_render),
    ("post", _stage_post),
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
    ctx = replace(ctx, style=job_style(ctx.style, job))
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
        if job.output is not None:
            label = "Preview" if job.output.kind == "preview" else "Reel"
            print(f"  {label}: {job.output.path} ({job.output.duration_s:.1f} s)")
            reel = Path(job.output.path)
            for name, suffix in (("Cover", "_cover.jpg"), ("Post text", "_post.txt")):
                extra = reel.with_name(reel.stem + suffix)
                if job.output.kind == "final" and extra.is_file():
                    print(f"  {name}: {extra}")
        for warning in job.warnings:
            print(f"  Warning: {warning}")
        return 0
    print(f"Needs attention: {job.source_name} (job {job.id}).")
    print(f"  {job.message}")
    print(f"  Fix it, then run: reelbox rerun {job.id}")
    return 1


def style_patch(args: argparse.Namespace, kept: dict[str, Any] | None = None
                ) -> dict[str, Any]:
    """A job's style patch: what it kept, then --job-config, then each --override."""
    patch = dict(kept or {})
    if getattr(args, "job_config", None):
        patch = merge_patch(patch, read_patch(args.job_config))
    for text in getattr(args, "override", None) or []:
        patch = merge_patch(patch, parse_override(text))
    return patch


def _context(args: argparse.Namespace, mood: str | None,
             patch: dict[str, Any] | None = None) -> StageContext:
    ctx = StageContext(
        jobs_root=args.jobs_dir, style=load_style(args.style, mood, patch),
        out_dir=args.out_dir,
        preview=getattr(args, "preview", False),
        refresh_llm=getattr(args, "refresh_llm", False),
        resolution=getattr(args, "resolution", None),
        fps=getattr(args, "fps", None),
    )
    if ctx.resolution or ctx.fps:  # a wrong flag stops before any work
        render.output_format(ctx.style, None, ctx.resolution, ctx.fps)
    return ctx


# Replaced in tests: whether someone is at a terminal to answer questions.
def _is_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _choose(question: str, options: list[tuple[str, str]], default: str) -> str:
    """Ask until the answer is an option's number or name; Enter takes the default."""
    print(question)
    for i, (name, label) in enumerate(options, 1):
        print(f"  [{i}] {label}" + ("  (default)" if name == default else ""))
    names = [name for name, _ in options]
    while True:
        answer = input(f"Choice [{names.index(default) + 1}]: ").strip().lower()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return names[int(answer) - 1]
        if answer in names:
            return answer
        print(f"  Please type a number from 1 to {len(options)}.")


def _ask_format(ctx: StageContext) -> bool:
    """Ask for size and frame rate once, up front. False if the person cancelled."""
    r = ctx.style.render
    sizes = [(name, f"{name}  {s.width}x{s.height}") for name, s in r.resolutions.items()]
    rates = [("30", "30 fps"), ("60", "60 fps (smoother, bigger file)"),
             ("source", "same as the recording")]
    default_fps = str(r.fps) if str(r.fps) in {n for n, _ in rates} else rates[0][0]
    try:
        ctx.resolution = _choose("Output size?", sizes, r.resolution)
        ctx.fps = _choose("Frame rate?", rates, default_fps)
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return False
    return True


def _should_ask(ctx: StageContext, watching: bool) -> bool:
    return not watching and not ctx.preview and not ctx.resolution and not ctx.fps \
        and _is_terminal()


def _seconds(text: str) -> float:
    """--length: 5 to 180 seconds (0 on rerun goes back to the style's limit)."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {text}") from None
    if value != 0 and not 5 <= value <= 180:
        raise argparse.ArgumentTypeError("use 5 to 180 seconds")
    return value


def _job_options(job: Job, args: argparse.Namespace) -> None:
    """--title, --length, --brief and --broll win over what the job kept (empty: none)."""
    job.title = _title(args, job.title)
    length: float | None = getattr(args, "length", None)
    if length is not None:
        job.length_s = length or None  # --length 0: back to the style's limit
    brief: str | None = getattr(args, "brief", None)
    if brief is not None:
        job.brief = " ".join(brief.split()) or None
    folder: str | None = getattr(args, "broll", None)
    if folder is not None:
        job.broll_dir = str(Path(folder).expanduser().resolve()) if folder.strip() else None


def _title(args: argparse.Namespace, kept: str | None) -> str | None:
    """--title wins (an empty one removes the title card); else the job keeps its title."""
    given: str | None = getattr(args, "title", None)
    if given is None:
        return kept
    return " ".join(given.split()) or None


def make_reel(video: Path | list[Path], args: argparse.Namespace, new_version: bool = False,
              watching: bool = False, name: str | None = None) -> int:
    """Make (or finish) the Reel for one recording, or for clips joined in order.
    Shared by `run` and `watch`."""
    jobs_root: Path = args.jobs_dir
    try:
        patch = style_patch(args)
        ctx = _context(args, args.mood, patch)
        result = ingest.create_job(video, jobs_root, new_version=new_version, name=name)
        if result.resumed:  # an unfinished job keeps its mood and overrides
            patch = style_patch(args, result.job.style_patch)
            ctx = _context(args, args.mood or result.job.mood, patch)
    except StageError as err:
        print(f"Can't start: {err}", file=sys.stderr)
        return 1
    done = result.duplicate_of
    if done is not None and done.output and done.output.kind == "preview" and not ctx.preview:
        patch = style_patch(args, done.style_patch)
        try:  # the final matches the preview's mood and overrides
            ctx = _context(args, args.mood or done.mood, patch)
        except StageError as err:
            print(f"Can't start: {err}", file=sys.stderr)
            return 1
        same_mood = ctx.style.mood == done.mood and patch == done.style_patch
        done.mood, done.style_patch = ctx.style.mood, patch
        _job_options(done, args)
        if _should_ask(ctx, watching) and not _ask_format(ctx):
            return 130
        print(f"Rendering the final Reel for {done.id} (only a preview existed).")
        return _report(run_pipeline(done, ctx, from_stage="render" if same_mood else "plan"))
    if done is not None:
        print(f"Already made: {done.source_name} is job {done.id} (version {done.version}"
              + (f", mood {done.mood}" if done.mood else "") + ").")
        if watching:
            return 0
        print("  To make another version on purpose: reelbox run --new-version <video>")
        if args.mood and args.mood != done.mood:
            print(f"  For the {args.mood} mood: "
                  f"reelbox --mood {args.mood} run --new-version <video>")
        return 0
    result.job.mood, result.job.style_patch = ctx.style.mood, patch
    _job_options(result.job, args)
    if _should_ask(ctx, watching) and not _ask_format(ctx):
        return 130
    if result.resumed:
        print(f"Picking up unfinished job {result.job.id}.")
    else:
        print(f"New job {result.job.id} for {result.job.source_name}.")
    return _report(run_pipeline(result.job, ctx))


def cmd_run(args: argparse.Namespace) -> int:
    videos = [Path(v) for v in args.video]
    return make_reel(videos[0] if len(videos) == 1 else videos, args,
                     new_version=args.new_version)


# Replaced in tests, so a watch session needs no real waiting.
_clock: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


def _put_away(video: Path, done_dir: Path, jobs_root: Path) -> None:
    """Move a finished recording into the done folder; jobs that read it follow it there."""
    old = video.resolve()
    try:
        moved = move_to_done(video, done_dir).resolve()
    except OSError as err:
        print(f"  Couldn't move {video.name} to {done_dir.name}/ ({err.strerror or err}); "
              "it stays where it is.")
        return

    def follow(path: str) -> str:
        p = Path(path)
        if p == old:
            return str(moved)
        if p.is_relative_to(old):  # a clip inside a moved folder
            return str(moved / p.relative_to(old))
        return path

    for job in list_jobs(jobs_root):
        paths = [job.source_path, *(c.path for c in job.sources)]
        if any(follow(p) != p for p in paths):
            job.source_path = follow(job.source_path)
            for clip in job.sources:
                clip.path = follow(clip.path)
            save_job(jobs_root, job)
    print(f"  Moved to {done_dir.name}/{moved.name}")


def cmd_watch(args: argparse.Namespace) -> int:
    folder: Path = args.folder
    if not folder.is_dir():
        print(f"Can't watch {folder}: it isn't a folder.", file=sys.stderr)
        return 1
    try:
        settings = _context(args, args.mood, style_patch(args)).style.watch  # checks flags
    except StageError as err:
        print(f"Can't start: {err}", file=sys.stderr)
        return 1
    skip = (settings.done_folder,) if settings.done_folder else ()
    watcher = FolderWatcher(folder, settings.settle_s, clock=_clock, skip=skip)
    if args.once:
        print(f"Making Reels from the recordings in {folder}.")
    else:
        print(f"Watching {folder} for new recordings. Stop with Ctrl+C.")
    made = failed = 0
    try:
        while True:
            for video in watcher.poll():
                print(f"\n{video.name}:")
                try:
                    if video.is_dir():  # a subfolder of clips makes one Reel
                        clips = videos_in(video)
                        print(f"  {len(clips)} clip(s): " + ", ".join(c.name for c in clips))
                        code = make_reel(clips, args, watching=True, name=video.name)
                    else:
                        code = make_reel(video, args, watching=True)
                except Exception as err:  # the job is saved as needs_attention; keep watching
                    print(f"  Failed unexpectedly: {err!r}. See: reelbox status")
                    code = 1
                if code == 0 and settings.done_folder:
                    _put_away(video, folder / settings.done_folder, args.jobs_dir)
                made, failed = (made + 1, failed) if code == 0 else (made, failed + 1)
            if args.once and not watcher.settling:
                break
            _sleep(settings.poll_interval_s)
    except KeyboardInterrupt:
        print("\nStopped watching.")
        return 0
    print(f"\nFinished: {made} ok, {failed} need attention.")
    return 1 if failed else 0


def cmd_rerun(args: argparse.Namespace) -> int:
    jobs_root: Path = args.jobs_dir
    try:
        job = load_job(jobs_root, args.job_id)
    except FileNotFoundError:
        print(f"No job called {args.job_id}. List jobs with: reelbox status", file=sys.stderr)
        return 1
    try:
        patch = style_patch(args, job.style_patch)  # new overrides go on top of the job's
        ctx = _context(args, args.mood or job.mood, patch)  # a rerun keeps the job's mood
    except StageError as err:
        print(f"Can't start: {err}", file=sys.stderr)
        return 1
    if args.mood and args.mood != job.mood:
        print(f"Switching {job.id} to the {args.mood} mood.")
        if args.from_stage in ("frame", "render"):
            print("  Pacing and captions change only from the plan stage: --from plan")
    if patch != job.style_patch:
        print(f"Style overrides for {job.id}: {patch}")
    job.mood, job.style_patch = ctx.style.mood, patch
    changes_plan = any(getattr(args, k, None) is not None for k in ("length", "brief", "broll"))
    _job_options(job, args)
    if changes_plan and args.from_stage in ("frame", "render"):
        print("  --length, --brief and --broll change the edit only from the plan stage:"
              " --from plan")
    missing = [c.path for c in job.sources if not Path(c.path).is_file()]
    if missing:
        print(f"The recording for {job.id} is gone: {missing[0]}", file=sys.stderr)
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
        mood = f"  [{job.mood}]" if job.mood else ""
        print(f"{job.id}  {job.status.value:<15}  {job.source_name}{mood}")
        if job.message and job.status is not JobStatus.DONE:
            print(f"    {job.message}")
    return 0


def _fmt(value: float | bool | None) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "pass" if value else "FAIL"
    return f"{value:g}"


def _score(job_id: str, jobs_root: Path, args: argparse.Namespace, label: str,
           sheet: bool) -> tuple[EvalReport, Path]:
    try:
        job = load_job(jobs_root, job_id)
    except FileNotFoundError:
        raise StageError(f"No job called {job_id}.", "List jobs with: reelbox status") from None
    style = job_style(load_style(args.style, args.mood or job.mood,
                                 style_patch(args, job.style_patch)), job)
    folder = job_dir(jobs_root, job.id)
    report = evaluate.evaluate(job, folder, style, label)
    evaluate.save_report(folder, report)
    if sheet and job.output is not None:
        files = evaluate.load_files(folder)
        fps = evaluate.reel_shape(job, style)[2]
        bounds = clip_bounds(job.sources)
        segments = render.snap_segments(files.plan.segments, fps, bounds)
        shift = overlaps(segments, files.plan.transitions, bounds, fps)
        evaluate.contact_sheet(
            Path(job.output.path), evaluate.cut_times(segments, shift),
            min(output_duration(segments, shift), job.output.duration_s), fps, style.eval,
            folder / evaluate.EVALS_DIR / f"{label}.png",
        )
    return report, folder


def _eval_one(args: argparse.Namespace, label: str) -> int:
    jobs_root: Path = args.jobs_dir
    report, folder = _score(args.job_id, jobs_root, args, label, sheet=not args.no_sheet)
    passed = sum(report.hard.values())
    print(f"Evaluated {report.job_id} as '{label}' "
          f"({report.kind}, style {report.style_digest[:12]}).")
    if args.against:
        before = evaluate.load_report(folder, args.against)
        kept = load_job(jobs_root, report.job_id)
        style = load_style(args.style, args.mood or kept.mood,
                           style_patch(args, kept.style_patch))
        rows = evaluate.compare(before, report, style.eval.same_within)
        print(f"  {'':<24}{args.against:>12}{label:>16}")
        for row in rows:
            mark = {"better": "  better", "worse": "  WORSE"}.get(row.verdict, f"  {row.verdict}")
            print(f"  {row.name:<24}{_fmt(row.before):>12}{_fmt(row.after):>16}{mark}")
    else:
        print(f"  Hard checks: {passed}/{len(report.hard)} passed")
        for name, ok in report.hard.items():
            print(f"    {_fmt(ok):<5} {name}")
        print("  Metrics:")
        for name, value in report.metrics.items():
            print(f"    {name:<24}{value:g}")
    for note in report.skipped:
        print(f"  Skipped {note}")
    said = load_verdicts(jobs_root, report.job_id).verdicts
    if said:
        last = said[-1]
        print(f"  Your verdict ({len(said)} so far): {last.winner}"
              + (f", \"{last.note}\"" if last.note else ""))
    print(f"  Saved in {folder / evaluate.EVALS_DIR}")
    return 0 if passed == len(report.hard) else 1


def _eval_set(args: argparse.Namespace, label: str) -> int:
    clips = load_clip_set(args.set)
    jobs_root = Path(clips.jobs_dir) if clips.jobs_dir else args.jobs_dir
    groups = {"tune": clips.tune, "held_out": clips.held_out}
    totals = evaluate.evaluate_set(
        {k: v for k, v in groups.items() if v},
        lambda job_id: _score(job_id, jobs_root, args, label, sheet=False)[0],
    )
    names = sorted({n for t in totals.values() for n in t.means})
    print(f"Evaluated the set {args.set.name} as '{label}'.")
    print(f"  {'':<24}" + "".join(f"{g:>12}" for g in totals))
    print(f"  {'jobs':<24}" + "".join(f"{t.jobs:>12}" for t in totals.values()))
    print(f"  {'hard checks passed':<24}"
          + "".join(f"{f'{t.hard_passed}/{t.hard_total}':>12}" for t in totals.values()))
    for name in names:
        print(f"  {name:<24}" + "".join(
            f"{_fmt(t.means.get(name)):>12}" for t in totals.values()))
    wins = []
    for name in totals:
        said = [load_verdicts(jobs_root, j).verdicts for j in groups[name]]
        latest = [v[-1].winner for v in said if v]
        wins.append(f"{latest.count('reelbox')}/{latest.count('mine')}/{latest.count('tie')}")
    print(f"  {'verdicts (rb/mine/tie)':<24}" + "".join(f"{w:>12}" for w in wins))
    failed = any(t.hard_passed < t.hard_total for t in totals.values())
    return 1 if failed else 0


VERDICTS_FILE = "verdicts.json"  # in jobs/<id>/evals/


def load_verdicts(jobs_root: Path, job_id: str) -> Verdicts:
    folder = job_dir(jobs_root, job_id) / evaluate.EVALS_DIR
    return _optional(folder, VERDICTS_FILE, Verdicts) or Verdicts()


def cmd_verdict(args: argparse.Namespace) -> int:
    """Save the user's verdict: this Reel against their own edit of the same clips."""
    jobs_root: Path = args.jobs_dir
    try:
        job = load_job(jobs_root, args.job_id)
        style = job_style(load_style(args.style, job.mood, job.style_patch), job)
    except FileNotFoundError:
        print(f"No job called {args.job_id}. List jobs with: reelbox status", file=sys.stderr)
        return 1
    except StageError as err:
        print(f"Can't save the verdict: {err}", file=sys.stderr)
        return 1
    kept = load_verdicts(jobs_root, job.id)
    kept.verdicts.append(Verdict(winner=args.winner, note=" ".join(args.note.split()),
                                 style_digest=evaluate.style_digest(style)))
    save_artifact(job_dir(jobs_root, job.id) / evaluate.EVALS_DIR, VERDICTS_FILE, kept)
    tally = {w: sum(v.winner == w for v in kept.verdicts) for w in ("reelbox", "mine", "tie")}
    print(f"Saved your verdict on {job.id}: {args.winner}. So far: ReelBox {tally['reelbox']},"
          f" yours {tally['mine']}, tie {tally['tie']}.")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    if bool(args.job_id) == bool(args.set):
        print("Give a job id or --set <file>, not both.", file=sys.stderr)
        return 2
    label = args.label or evaluate.default_label()
    try:
        return _eval_set(args, label) if args.set else _eval_one(args, label)
    except StageError as err:
        print(f"Can't evaluate: {err}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reelbox", description="Raw recordings in, Reels out.")
    parser.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR,
                        help="where job folders live (default: ./jobs)")
    parser.add_argument("--style", type=Path, default=None,
                        help="style guide YAML (default: config/style.yaml in the repo)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR,
                        help="where finished Reels go (default: ./out)")
    parser.add_argument("--mood", default=None,
                        help="preset from config/presets/, e.g. crisp or calm "
                             "(default: the plain style guide; rerun keeps the job's mood)")
    parser.add_argument("--override", action="append", default=None, metavar="KEY=VALUE",
                        help="change one style setting for this job, e.g. "
                             "pacing.scene_max_s=14 (repeatable; the job keeps it)")
    parser.add_argument("--job-config", type=Path, default=None, metavar="PATCH.yaml",
                        help="a partial style file for this job (the job keeps it)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="make a Reel from a recording")
    run.add_argument("video", nargs="+",
                     help="a recording, or several clips joined into one Reel in this order")
    run.add_argument("--new-version", action="store_true",
                     help="make a new version even if this recording was already done")
    run.add_argument("--preview", action="store_true",
                     help="fast low-resolution render into the job folder")
    run.add_argument("--refresh-llm", action="store_true",
                     help="ask the model again instead of reusing its saved answer")
    run.add_argument("--resolution", default=None,
                     help="output size: 1080p, 2k or 4k (default: render.resolution in the style)")
    run.add_argument("--fps", default=None, choices=list(render.FPS_CHOICES),
                     help="frame rate: 30, 60 or source (default: render.fps in the style)")
    run.add_argument("--length", type=_seconds, default=None,
                     help="target length in seconds, e.g. 30 (default: pacing.max_length_s)")
    run.add_argument("--brief", default=None,
                     help="what to focus on and the vibe, e.g. \"the demo, inspiring\"")
    run.add_argument("--title", default=None,
                     help="title card shown at the start, e.g. \"Stuttgart in winter\"")
    run.add_argument("--broll", default=None,
                     help="folder of clips and photos to show over the talk where they fit")
    run.set_defaults(func=cmd_run)

    rerun = sub.add_parser("rerun", help="run a job again, optionally from one stage")
    rerun.add_argument("job_id")
    rerun.add_argument("--from", dest="from_stage", choices=STAGE_NAMES, default=None)
    rerun.add_argument("--preview", action="store_true",
                       help="fast low-resolution render into the job folder")
    rerun.add_argument("--refresh-llm", action="store_true",
                       help="ask the model again instead of reusing its saved answer")
    rerun.add_argument("--resolution", default=None,
                     help="output size: 1080p, 2k or 4k (default: render.resolution in the style)")
    rerun.add_argument("--fps", default=None, choices=list(render.FPS_CHOICES),
                     help="frame rate: 30, 60 or source (default: render.fps in the style)")
    rerun.add_argument("--title", default=None,
                       help="change the title card (\"\" removes it); --from render is enough")
    rerun.add_argument("--length", type=_seconds, default=None,
                     help="change the target length (0: the style's limit); needs --from plan")
    rerun.add_argument("--brief", default=None,
                     help="what to focus on and the vibe, e.g. \"the demo, inspiring\"")
    rerun.add_argument("--broll", default=None,
                       help="b-roll folder (\"\" removes it); needs --from plan")
    rerun.set_defaults(func=cmd_rerun)

    watch = sub.add_parser("watch", help="make a Reel from each new recording in a folder")
    watch.add_argument("folder", type=Path)
    watch.add_argument("--once", action="store_true",
                       help="handle the recordings there now, then stop")
    watch.add_argument("--preview", action="store_true",
                       help="fast low-resolution renders into the job folders")
    watch.add_argument("--refresh-llm", action="store_true",
                       help="ask the model again instead of reusing its saved answers")
    watch.add_argument("--resolution", default=None,
                     help="output size: 1080p, 2k or 4k (default: render.resolution in the style)")
    watch.add_argument("--fps", default=None, choices=list(render.FPS_CHOICES),
                     help="frame rate: 30, 60 or source (default: render.fps in the style)")
    watch.add_argument("--length", type=_seconds, default=None,
                     help="target length in seconds, e.g. 30 (default: pacing.max_length_s)")
    watch.add_argument("--brief", default=None,
                     help="what to focus on and the vibe, e.g. \"the demo, inspiring\"")
    watch.set_defaults(func=cmd_watch)

    vd = sub.add_parser("verdict", help="say which was better: this Reel or your own edit")
    vd.add_argument("job_id")
    vd.add_argument("winner", choices=["reelbox", "mine", "tie"])
    vd.add_argument("--note", default="", help="what made the difference, in your words")
    vd.set_defaults(func=cmd_verdict)

    ev = sub.add_parser("eval", help="score a finished job (or a tuning set) for tuning")
    ev.add_argument("job_id", nargs="?")
    ev.add_argument("--label", default=None,
                    help="name for this score, e.g. baseline (default: date and time)")
    ev.add_argument("--against", default=None,
                    help="compare with an earlier score of the same job, by its label")
    ev.add_argument("--set", type=Path, default=None,
                    help="score every job in a tuning set file (tune / held_out)")
    ev.add_argument("--no-sheet", action="store_true", help="skip the contact sheet")
    ev.set_defaults(func=cmd_eval)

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
