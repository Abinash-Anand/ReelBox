"""Scores a finished job the same way every time, so tuning is a measured hill climb.

Reads the job's files and its Reel; never changes job status (only cli.py does that).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw

from reelbox import media
from reelbox.contracts import (
    EditPlan,
    EvalReport,
    EvalStyle,
    Job,
    JobFraming,
    JobStatus,
    Segment,
    StageError,
    Style,
    Transcript,
)
from reelbox.geometry import crop_at
from reelbox.stages import frame, plan, render, transcribe
from reelbox.store import load_artifact, save_artifact
from reelbox.timeline import (
    Bounds,
    clip_at,
    clip_bounds,
    output_duration,
    overlaps,
    piece_starts,
    to_output,
    to_source,
)

EVALS_DIR = "evals"

# Which way is better for each soft metric; None means it depends on the mood (just "changed").
DIRECTION: dict[str, str | None] = {
    "loudness_error_lu": "lower",
    "true_peak_db": "lower",
    "jump_level_step_db_max": "lower",
    "jump_level_step_db_mean": "lower",
    "longest_pause_ms": "lower",
    "crop_speed_p95": "lower",
    "crop_reversals_per_s": "lower",
    "caption_lag_ms": "lower",
    "voice_snr_db": "higher",
    "face_in_frame_share": "higher",
    "shortest_segment_s": None,
    "cuts_per_min": None,
    "zooms_per_min": None,
    "length_s": None,
    "length_share": None,
    "words_kept_share": None,
    "scene_shortest_s": None,
    "scene_longest_s": None,
    "transitions": None,
    "broll_per_min": None,
    "accents_per_min": None,
}


SNR_FRAME_S = 0.05
DIGITAL_SILENCE_DB = -90.0


def voice_snr_db(samples: NDArray[np.float32], rate: int) -> float | None:
    """Speech level (95th percentile of 50 ms frames) over the noise floor (10th percentile),
    in dB; digital silence (made, not recorded) is left out. None for too little audio."""
    n = int(rate * SNR_FRAME_S)
    frames = len(samples) // n
    if frames < 20:
        return None
    rms = np.sqrt(np.mean(samples[: frames * n].reshape(frames, n) ** 2, axis=1))
    db = 20 * np.log10(np.maximum(rms, 1e-9))
    db = db[db > DIGITAL_SILENCE_DB]
    if len(db) < 20:
        return None
    return float(np.percentile(db, 95) - np.percentile(db, 10))


def style_digest(style: Style) -> str:
    return hashlib.sha256(style.model_dump_json(exclude={"base_dir"}).encode()).hexdigest()


def default_label() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def ensure_done(job: Job) -> Path:
    """The job's Reel, or a plain error naming the stage to rerun."""
    if job.status is not JobStatus.DONE or job.output is None:
        stage = next((r.name for r in reversed(job.stages) if r.status is not JobStatus.DONE),
                     "render")
        raise StageError(
            f"Job {job.id} isn't finished ({job.status.value}).",
            f"Run: reelbox rerun {job.id} --from {stage}",
        )
    reel = Path(job.output.path)
    if not reel.is_file():
        raise StageError(
            f"The Reel of {job.id} is gone: {reel}", f"Run: reelbox rerun {job.id} --from render"
        )
    return reel


def cut_times(segments: list[Segment], shift: list[float] | None = None) -> list[float]:
    """Output seconds of every cut between segments (a crossfade's start)."""
    times, total = [], 0.0
    for i, seg in enumerate(segments[:-1]):
        total += seg.played - (shift[i + 1] if shift else 0.0)
        times.append(total)
    return times


def captions_across_jumps(
    layouts: list[render.CaptionLayout], segments: list[Segment], shift: list[float],
    bounds: Bounds, slack: float,
) -> list[str]:
    """Captions that stay up across a jump (another clip, a scene, the hook's end): shown
    before the jump begins and still after its transition is over."""
    cuts = [0.0, *cut_times(segments, shift)]
    jumps = [(cuts[n], cuts[n] + shift[n]) for n in piece_starts(segments, bounds)[1:]]
    return [" ".join(lay.lines) for lay in layouts
            if any(lay.start < a - slack and lay.end > b + slack for a, b in jumps)]


def accents_capped(times: list[float], per_min: int) -> bool:
    """No minute of the Reel holds more than `per_min` accents."""
    return all(sum(t <= u < t + 60 for u in times) <= per_min for t in times)


def cuts_inside_words(
    segments: list[Segment], transcript: Transcript, dropped: list[int], tolerance_s: float
) -> list[str]:
    """Words that a cut lands in the middle of (dropped fillers don't count)."""
    skip = set(dropped)
    hits = []
    for i, word in enumerate(transcript.words):
        if i in skip:
            continue
        for seg in segments:
            for edge in (seg.start, seg.end):
                if word.start + tolerance_s < edge < word.end - tolerance_s:
                    hits.append(f"{word.text} ({edge:.2f} s)")
    return hits


def _kept_words(plan_: EditPlan, transcript: Transcript, segments: list[Segment],
                tolerance_s: float, shift: list[float] | None = None,
                ) -> list[tuple[float, float, int]]:
    """(output start, output end, index) of every word heard in the Reel, in output order."""
    skip = set(plan_.dropped_words)
    out = []
    for i, word in enumerate(transcript.words):
        if i in skip:
            continue
        if not any(s.start - tolerance_s <= word.start and word.end <= s.end + tolerance_s
                   for s in segments):
            continue
        start = to_output(segments, word.start, overlaps=shift)
        out.append((start, to_output(segments, word.end, not_before=start, overlaps=shift), i))
    return sorted(out)


def loudness_jumps(
    timeline: list[tuple[float, float]], cuts: list[float], silence_lufs: float,
    window_s: float = 0.4,
) -> list[float]:
    """Loudness step across each cut: the `window_s` ending at it vs the `window_s` after it
    (the timeline's values are loudness over the window before each moment)."""
    if not timeline:
        return []
    times = np.array([t for t, _ in timeline])
    values = np.array([v for _, v in timeline])
    last = float(times[-1])

    def at(t: float) -> float:
        return float(values[int(np.abs(times - t).argmin())])

    jumps = []
    for cut in cuts:
        before, after = at(cut), at(min(cut + window_s, last))
        if before > silence_lufs and after > silence_lufs:
            jumps.append(abs(after - before))
    return jumps


def crop_motion(
    framing: JobFraming, bounds: Bounds, segments: list[Segment], fps: float, deadband: float,
    shift: list[float] | None = None,
) -> tuple[float, float]:
    """(95th percentile crop speed in crop widths per second, direction reversals per second).

    Steps that cross a cut are left out: a jump there is a new shot, not a moving frame.
    """
    duration = output_duration(segments, shift)
    frames = max(2, round(duration * fps))  # frame k is at k / fps
    cuts = cut_times(segments, shift)
    centres = []
    for k in range(frames):
        t = to_source(segments, k / fps, shift)
        box = crop_at(framing.clips[clip_at(bounds, t)], t, with_zooms=False)
        centres.append((box.x + box.width / 2, box.y + box.height / 2, box.width))
    speeds, signs = [], []
    for k in range(1, frames):
        a, b = (k - 1) / fps, k / fps
        if any(a < c <= b for c in cuts):
            continue
        (x0, y0, w), (x1, y1, _) = centres[k - 1], centres[k]
        speeds.append(math.hypot(x1 - x0, y1 - y0) / w * fps)
        step = (x1 - x0) / w
        if abs(step) > deadband:
            signs.append(1 if step > 0 else -1)
    reversals = sum(1 for p, q in zip(signs, signs[1:], strict=False) if p != q)
    p95 = float(np.percentile(speeds, 95)) if speeds else 0.0
    return p95, reversals / duration if duration > 0 else 0.0


def reel_shape(job: Job, style: Style) -> tuple[int, int, float]:
    """(width, height, fps) the job's Reel was meant to have."""
    fmt = job.output_format or render.output_format(style, job.media, None, None)[0]
    if job.output is not None and job.output.kind == "preview":
        p = style.render.preview
        return p.width, p.height, min(fmt.fps, style.render.preview_max_fps)
    return fmt.width, fmt.height, fmt.fps


@dataclass
class JobFiles:
    transcript: Transcript
    plan: EditPlan
    framing: JobFraming


def load_files(job_dir: Path) -> JobFiles:
    return JobFiles(
        transcript=load_artifact(job_dir, transcribe.TRANSCRIPT_FILE, Transcript),
        plan=load_artifact(job_dir, plan.PLAN_FILE, EditPlan),
        framing=load_artifact(job_dir, frame.FRAMING_FILE, JobFraming),
    )


def evaluate(job: Job, job_dir: Path, style: Style, label: str) -> EvalReport:
    """Hard checks and soft metrics for a finished job."""
    reel = ensure_done(job)
    assert job.output is not None
    files = load_files(job_dir)
    ev = style.eval
    workdir = job_dir / EVALS_DIR
    workdir.mkdir(parents=True, exist_ok=True)
    kind = job.output.kind
    width, height, fps = reel_shape(job, style)
    bounds = clip_bounds(job.sources)
    segments = render.snap_segments(files.plan.segments, fps, bounds)
    shift = overlaps(segments, files.plan.transitions, bounds, fps)
    tolerance = ev.word_cut_tolerance_ms / 1000
    hard: dict[str, bool] = {}
    metrics: dict[str, float] = {}
    skipped: list[str] = []

    info = media.probe(reel)
    hard["size"] = (info.width, info.height) == (width, height)
    hard["fps"] = abs(info.fps - fps) < 0.01
    hard["output_color"] = (info.pix_fmt, info.color_range, info.color_space,
                            info.color_transfer, info.color_primaries) == (
        "yuv420p", "tv", "bt709", "bt709", "bt709")  # SPEC 29: bt709 limited range, tagged
    if info.video_duration_s is not None and info.audio_duration_s is not None:
        hard["av_sync"] = abs(info.video_duration_s - info.audio_duration_s) <= 1 / fps
    else:
        skipped.append("av_sync: the file doesn't give stream lengths")

    level = media.measure_loudness(reel, workdir)
    target_lufs = render.audio_style(files.plan, style.render).loudness_lufs
    metrics["loudness_error_lu"] = round(abs(level.integrated - target_lufs), 2)
    metrics["true_peak_db"] = level.true_peak
    hard["loudness"] = metrics["loudness_error_lu"] <= style.render.loudness_tolerance
    hard["true_peak"] = level.true_peak <= style.render.true_peak_db
    if kind == "preview":
        skipped.append("preview: loudness is one-pass, size is the preview size")

    hard["no_cut_inside_word"] = not cuts_inside_words(
        segments, files.transcript, files.plan.dropped_words, tolerance
    )

    accents = files.plan.accents
    layouts, _ = render.layout_captions(
        files.plan.captions, segments, style, shift, {a.chunk for a in accents}
    )
    shown = [lay for lay in layouts if lay.end > lay.start]
    slack = 1 / fps
    hard["captions_long_enough"] = all(
        lay.end - lay.start >= style.captions.min_duration_s - slack for lay in shown
    )
    zone = render.safe_box(style.safe_zone)
    hard["captions_in_safe_zone"] = all(render.inside(lay.box, zone) for lay in shown)
    ordered = sorted(shown, key=lambda lay: lay.start)
    hard["captions_one_at_a_time"] = all(
        a.end <= b.start + 1e-6 for a, b in zip(ordered, ordered[1:], strict=False)
    )
    hard["captions_within_a_shot"] = not captions_across_jumps(shown, segments, shift, bounds,
                                                               slack)
    graphics = [render.callout_box(lay, style.graphics) for lay in shown
                if style.graphics.callouts and lay.chunk in set(files.plan.emphasis)]
    title = render.layout_title(job.title, style) if job.title else None
    graphics += [title.box] if title else []
    if graphics:
        hard["graphics_in_safe_zone"] = all(render.inside(b, zone) for b in graphics)
    if accents:
        times = [layouts[a.chunk].start for a in accents if a.chunk < len(layouts)]
        hard["accents_capped"] = accents_capped(times, style.graphics.accents_per_min)
    if files.plan.source == "llm" and files.plan.hook is not None:
        hook = files.plan.hook
        hard["hook_first"] = abs(files.plan.segments[0].start - hook.start) < tolerance
    else:
        skipped.append("hook_first: rule plan, no hook picked")

    cuts = cut_times(segments, shift)
    # Speech level on each side of a jump (a moved hook, another clip, a scene): short-term
    # loudness of the 3 s before vs the 3 s after. Only jumps: across a removed pause the
    # step is the speaker's own, and 400 ms windows mostly measure a word's decay vs the
    # next onset.
    short_term = [(t, st) for t, _, st in media.loudness_timeline(reel)]
    jump_times = [cuts[n - 1] for n in piece_starts(segments, bounds)[1:]
                  if segments[n - 1].kind == segments[n].kind == "speech"]  # scenery: silent
    steps = loudness_jumps(short_term, jump_times, ev.silence_lufs, media.SHORT_TERM_S)
    if steps:
        metrics["jump_level_step_db_max"] = round(max(steps), 2)
        metrics["jump_level_step_db_mean"] = round(sum(steps) / len(steps), 2)
    if files.plan.captions:  # speech: how far the voice stands above the room
        samples, rate = media.load_pcm16(media.extract_audio(reel, workdir / "reel_audio.wav"))
        snr = voice_snr_db(samples, rate)
        if snr is not None:
            metrics["voice_snr_db"] = round(snr, 1)
    length = output_duration(segments, shift)
    hard["length_matches_plan"] = abs(info.duration_s - length) <= 0.1
    metrics["length_s"] = round(length, 2)
    metrics["length_share"] = round(length / style.pacing.max_length_s, 3)
    metrics["shortest_segment_s"] = round(min(s.played for s in segments), 2)
    metrics["cuts_per_min"] = round(len(cuts) / length * 60, 2)
    zooms = sum(len(f.zooms) for f in files.framing.clips)
    metrics["zooms_per_min"] = round(zooms / length * 60, 2)
    metrics["transitions"] = sum(1 for d in shift if d > 0)
    metrics["accents_per_min"] = round(len(accents) / length * 60, 2)
    scenes = [s.played for s in segments if s.kind == "scene"]
    if scenes:
        metrics["scene_shortest_s"] = round(min(scenes), 2)
        metrics["scene_longest_s"] = round(max(scenes), 2)

    words = _kept_words(files.plan, files.transcript, segments, tolerance, shift)
    if words:
        gaps = [b[0] - a[1] for a, b in zip(words, words[1:], strict=False)]
        metrics["longest_pause_ms"] = round(max(gaps, default=0.0) * 1000)
        metrics["words_kept_share"] = round(len(words) / len(files.transcript.words), 3)
    lags = []
    for chunk, lay in zip(files.plan.captions, layouts, strict=True):
        first = files.transcript.words[chunk.word_indices[0]]
        lags.append(abs(lay.start - to_output(segments, first.start, overlaps=shift)))
    if lags:
        metrics["caption_lag_ms"] = round(sum(lags) / len(lags) * 1000, 1)

    covered = []
    for shot in files.plan.broll:
        inside = [s for s in segments if s.kind == "speech" and s.start - tolerance <= shot.start
                  and shot.end <= s.end + tolerance]
        a = to_output(segments, shot.start, overlaps=shift)
        covered.append((a, to_output(segments, shot.end, not_before=a, overlaps=shift)))
        hard["broll_in_speech"] = hard.get("broll_in_speech", True) and bool(inside)
    if files.plan.broll:
        metrics["broll_per_min"] = round(len(files.plan.broll) / length * 60, 2)
    faces = face_in_frame_share(reel, files.framing, bounds, segments, shift, style,
                                (width, height), covered)
    if faces is None:
        skipped.append("face_in_frame: no speech framed on a face")
    else:
        metrics["face_in_frame_share"] = round(faces, 3)
        hard["face_in_frame"] = faces >= ev.face_share_min
    speed, reversals = crop_motion(files.framing, bounds, segments, fps, ev.jitter_deadband,
                                   shift)
    metrics["crop_speed_p95"] = round(speed, 4)
    metrics["crop_reversals_per_s"] = round(reversals, 3)

    return EvalReport(
        job_id=job.id, label=label, style_digest=style_digest(style), kind=kind,
        hard=hard, metrics=metrics, skipped=skipped,
    )


FACE_PEEKS = (0.25, 0.5, 0.75)  # where in a speech piece the Reel is looked at


def _whole_face(detector: frame.YuNetDetector, bgr: NDArray[np.uint8]) -> bool:
    height, width = bgr.shape[:2]
    return any(f.x - f.w / 2 >= 0 and f.x + f.w / 2 <= width and f.y - f.h / 2 >= 0
               and f.y + f.h / 2 <= height for f in detector.detect(bgr))


def face_in_frame_share(
    reel: Path, framing: JobFraming, bounds: Bounds, segments: list[Segment],
    shift: list[float], style: Style, size: tuple[int, int],
    covered: list[tuple[float, float]] | None = None,
) -> float | None:
    """Share of speech pieces from face-framed clips in which the rendered Reel shows a
    whole face (YuNet, box inside the frame) at a quarter, half or three quarters of the
    piece, at full or half check width (YuNet misses some faces at one scale only).
    Moments under b-roll (`covered`, output seconds) are not looked at.
    None: nothing to check. Looks at the output itself: the crop is centred on the face
    path by construction."""
    ev = style.eval
    tracked = ("face", "group")
    pieces = [s for s in segments
              if s.kind == "speech" and framing.clips[clip_at(bounds, s.start)].method in tracked]
    if not pieces:
        return None
    pieces = pieces[::max(1, math.ceil(len(pieces) / ev.face_checks_max))]
    width = min(ev.face_check_px, size[0]) // 2 * 2
    height = round(width * size[1] / size[0] / 2) * 2
    detector = frame.YuNetDetector(Path(style.base_dir) / style.framing.face_model,
                                   style.framing.min_confidence)
    seen = checked = 0
    for piece in pieces:
        peeks = [to_output(segments, piece.start + k * piece.duration, overlaps=shift)
                 for k in FACE_PEEKS]
        peeks = [t for t in peeks if not any(a <= t <= b for a, b in covered or [])]
        checked += bool(peeks)
        for t in peeks:
            bgr = np.ascontiguousarray(media.grab_frame(reel, t, width, height)[:, :, ::-1])
            half = np.ascontiguousarray(bgr[::2, ::2])
            if _whole_face(detector, bgr) or _whole_face(detector, half):
                seen += 1
                break
    return seen / checked if checked else None


def save_report(job_dir: Path, report: EvalReport) -> Path:
    return save_artifact(job_dir / EVALS_DIR, f"{report.label}.json", report)


def load_report(job_dir: Path, label: str) -> EvalReport:
    path = job_dir / EVALS_DIR / f"{label}.json"
    if not path.is_file():
        raise StageError(f"No saved evaluation called {label!r} for this job.",
                         f"Saved ones are in {job_dir / EVALS_DIR}.")
    return load_artifact(job_dir / EVALS_DIR, f"{label}.json", EvalReport)


@dataclass
class Row:
    name: str
    before: float | bool | None
    after: float | bool | None
    verdict: str  # better, worse, same, changed, new, gone


def compare(before: EvalReport, after: EvalReport, same_within: float) -> list[Row]:
    """Before/after rows: hard checks first, then metrics, each marked better/worse/same."""
    rows = []
    for name in sorted(set(before.hard) | set(after.hard)):
        b, a = before.hard.get(name), after.hard.get(name)
        if b is None or a is None:
            verdict = "new" if b is None else "gone"
        else:
            verdict = "same" if a == b else ("better" if a else "worse")
        rows.append(Row(name, b, a, verdict))
    for name in sorted(set(before.metrics) | set(after.metrics)):
        bm, am = before.metrics.get(name), after.metrics.get(name)
        if bm is None or am is None:
            rows.append(Row(name, bm, am, "new" if bm is None else "gone"))
            continue
        scale = max(abs(bm), abs(am), 1e-9)
        if abs(am - bm) / scale <= same_within:
            verdict = "same"
        elif DIRECTION.get(name) is None:
            verdict = "changed"
        else:
            lower_better = DIRECTION[name] == "lower"
            verdict = "better" if (am < bm) == lower_better else "worse"
        rows.append(Row(name, bm, am, verdict))
    return rows


@dataclass
class GroupTotals:
    jobs: int
    hard_passed: int
    hard_total: int
    means: dict[str, float]


def group_totals(reports: list[EvalReport]) -> GroupTotals:
    names = sorted({n for r in reports for n in r.metrics})
    means = {}
    for name in names:
        values = [r.metrics[name] for r in reports if name in r.metrics]
        means[name] = round(sum(values) / len(values), 3)
    return GroupTotals(
        jobs=len(reports),
        hard_passed=sum(sum(r.hard.values()) for r in reports),
        hard_total=sum(len(r.hard) for r in reports),
        means=means,
    )


def evaluate_set(
    groups: dict[str, list[str]], score: Callable[[str], EvalReport]
) -> dict[str, GroupTotals]:
    """Totals per group (tune, held_out); a job is scored once even if listed twice."""
    seen: dict[str, EvalReport] = {}
    totals = {}
    for group, job_ids in groups.items():
        reports = []
        for job_id in job_ids:
            if job_id not in seen:
                seen[job_id] = score(job_id)
            reports.append(seen[job_id])
        totals[group] = group_totals(reports)
    return totals


def contact_times(
    duration: float, cuts: list[float], every_s: float, fps: float
) -> list[float]:
    """Contact sheet frame times: every `every_s`, and the frames either side of each cut."""
    last = max(0.0, duration - 1 / fps)
    times = {round(k * every_s, 2) for k in range(int(duration / every_s) + 1)}
    for cut in cuts:
        times.add(round(max(0.0, cut - 1 / fps), 2))
        times.add(round(min(last, cut + 0.5 / fps), 2))
    return sorted(t for t in times if t <= last)


def contact_sheet(reel: Path, cuts: list[float], duration: float, fps: float, ev: EvalStyle,
                  target: Path) -> Path:
    """A grid of frames from the Reel, each labelled with its time; cut frames marked."""
    width = ev.contact_tile_width // 2 * 2
    height = round(width * 16 / 9) // 2 * 2
    times = contact_times(duration, cuts, ev.contact_every_s, fps)
    cols = ev.contact_columns
    rows = math.ceil(len(times) / cols)
    sheet = Image.new("RGB", (cols * width, rows * height), "black")
    draw = ImageDraw.Draw(sheet)
    near_cut = {t for t in times if any(abs(t - c) <= 1.5 / fps for c in cuts)}
    for i, t in enumerate(times):
        x, y = (i % cols) * width, (i // cols) * height
        sheet.paste(Image.fromarray(media.grab_frame(reel, t, width, height)), (x, y))
        colour = "red" if t in near_cut else "white"
        draw.rectangle((x, y, x + 64, y + 16), fill="black")
        draw.text((x + 3, y + 2), f"{t:.2f}s", fill=colour)
        if t in near_cut:
            draw.rectangle((x, y, x + width - 1, y + height - 1), outline="red", width=2)
    target.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target)
    return target
