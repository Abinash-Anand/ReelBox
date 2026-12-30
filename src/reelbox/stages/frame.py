"""Stage 4: choose the 9:16 crop over time (framing.json).

Follows the speaker's face smoothly, lifts a low face out of Instagram's bottom UI zone,
and adds the mood's motion: punch-ins at new sentences, slow drifts. Falls back to a centre
crop when no face is found.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from reelbox import media
from reelbox.contracts import (
    CaptionChunk,
    CropBox,
    Drift,
    EditPlan,
    FacePoint,
    Framing,
    FramingStyle,
    JobFraming,
    MediaInfo,
    MotionStyle,
    SafeZone,
    Shots,
    ShotSample,
    ShotStyle,
    SourceClip,
    StabilizeStyle,
    StageError,
    Zoom,
)
from reelbox.shots import camera_shake
from reelbox.timeline import Bounds, piece_starts, to_output

FRAMING_FILE = "framing.json"
STAB_DIR = "stab"  # vid.stab motion files, one per steadied clip
TARGET_W, TARGET_H = 9, 16
DETECT_WIDTH = 640
SENTENCE_END = (".", "!", "?", "…")


@dataclass(frozen=True)
class Face:
    x: float  # centre, in the pixels of the frame given to the detector
    y: float
    w: float
    h: float
    score: float


class FaceDetector(Protocol):
    def detect(self, frame: NDArray[np.uint8]) -> list[Face]: ...


@dataclass
class FramingResult:
    framing: Framing
    warnings: list[str] = field(default_factory=list)


def _even(n: float) -> int:
    return max(2, int(n) // 2 * 2)


def upright_size(media_info: MediaInfo) -> tuple[int, int]:
    """Frame size as the viewer sees it; ffmpeg applies phone rotation when decoding."""
    if media_info.rotation in (90, 270):
        return media_info.height, media_info.width
    return media_info.width, media_info.height


def center_crop(width: int, height: int) -> CropBox:
    if width * TARGET_H > height * TARGET_W:  # wider than 9:16: use full height
        h = _even(height)
        w = _even(h * TARGET_W / TARGET_H)
    else:  # narrower or equal: use full width
        w = _even(width)
        h = _even(min(height, w * TARGET_H / TARGET_W))
        w = _even(min(width, h * TARGET_W / TARGET_H))
    return CropBox(x=_even((width - w) / 2) if width > w else 0,
                   y=_even((height - h) / 2) if height > h else 0, width=w, height=h)


class YuNetDetector:
    """OpenCV's YuNet face detector (model in config/models/)."""

    def __init__(self, model: Path, min_confidence: float) -> None:
        import cv2

        self._cv2: Any = cv2
        self._net: Any = cv2.FaceDetectorYN.create(str(model), "", (320, 320), min_confidence)
        self._size = (320, 320)

    def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
        h, w = frame.shape[:2]
        if (w, h) != self._size:
            self._net.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self._net.detect(frame)
        if faces is None:
            return []
        return [Face(x=float(f[0] + f[2] / 2), y=float(f[1] + f[3] / 2), w=float(f[2]),
                     h=float(f[3]), score=float(f[14])) for f in faces]


def _pick(faces: list[Face], previous: tuple[float, float] | None) -> Face:
    """The main speaker: the biggest confident face, or the one nearest the last one."""
    if previous is None or len(faces) == 1:
        return max(faces, key=lambda f: f.w * f.h * f.score)
    px, py = previous
    return min(faces, key=lambda f: (f.x - px) ** 2 + (f.y - py) ** 2)


def _fill_gaps(values: list[float | None]) -> list[float]:
    known = [i for i, v in enumerate(values) if v is not None]
    out: list[float] = []
    for i, v in enumerate(values):
        if v is not None:
            out.append(v)
            continue
        before = [k for k in known if k < i]
        after = [k for k in known if k > i]
        if before and after:
            a, b = before[-1], after[0]
            va, vb = values[a], values[b]
            assert va is not None and vb is not None
            out.append(va + (vb - va) * (i - a) / (b - a))
        else:
            ref = values[before[-1]] if before else values[after[0]]
            assert ref is not None
            out.append(ref)
    return out


def _median(values: list[float], window: int = 5) -> list[float]:
    half = window // 2
    return [statistics.median(values[max(0, i - half): i + half + 1]) for i in range(len(values))]


def smooth_path(
    times: list[float], xs: list[float], ys: list[float], crop_w: float, style: FramingStyle
) -> list[FacePoint]:
    """Hold still inside a dead zone; otherwise move toward the face at a capped speed."""
    xs, ys = _median(xs), _median(ys)
    dead = style.dead_zone * crop_w
    points = [FacePoint(t=times[0], x=xs[0], y=ys[0])]
    cx, cy = xs[0], ys[0]
    moving = False
    for i in range(1, len(times)):
        dt = times[i] - times[i - 1]
        dx, dy = xs[i] - cx, ys[i] - cy
        dist = (dx * dx + dy * dy) ** 0.5
        if dist > dead:
            moving = True
        if moving:
            step = min(dist, style.max_speed * crop_w * dt)
            if dist > 0:
                cx, cy = cx + dx / dist * step, cy + dy / dist * step
            if dist - step < dead / 4:
                moving = False
        points.append(FacePoint(t=times[i], x=cx, y=cy))
    return points


def lift_scale(
    path: list[FacePoint], crop: CropBox, height: int, style: FramingStyle, zone: SafeZone
) -> float:
    """Smallest zoom that lifts most face positions above the bottom UI zone."""
    limit = 1 - zone.bottom - 0.05
    needed = []
    for p in path:
        free = height - p.y  # space below the face
        if free <= 0:
            needed.append(style.max_scale)
            continue
        # with zoom s the box is crop.height/s tall and can sit as low as the frame bottom
        needed.append(crop.height * (1 - limit) / free)
    needed.sort()
    s = needed[int(0.9 * (len(needed) - 1))] if needed else 1.0
    return min(max(1.0, s), style.max_scale)


def size_scale(sizes: list[float], crop: CropBox, style: FramingStyle) -> float:
    """Zoom that makes a small face (median height) min_face_share of the frame height,
    at most max_scale. 1.0 when the face is big enough or the setting is off."""
    if style.min_face_share <= 0 or not sizes:
        return 1.0
    share = statistics.median(sizes) / crop.height
    return min(max(1.0, style.min_face_share / share), style.max_scale)


def _sentence_starts(chunks: list[CaptionChunk]) -> list[int]:
    starts = [0] if chunks else []
    for g in range(1, len(chunks)):
        if chunks[g - 1].lines[-1].rstrip("\"'”“»)]").endswith(SENTENCE_END):
            starts.append(g)
    return starts


def plan_zooms(plan: EditPlan, motion: MotionStyle) -> list[Zoom]:
    """A punch-in at new sentences, at most one per zoom_every_s output seconds: the bigger
    zoom_scale_max on key points (plan.emphasis), zoom_scale_min elsewhere."""
    if motion.zoom_scale_max <= 1.0 or not plan.captions:
        return []
    key = set(plan.emphasis)
    zooms: list[Zoom] = []
    last_out = -motion.zoom_every_s
    chunks = plan.captions
    for g in _sentence_starts(chunks):
        scale = motion.zoom_scale_max if g in key else motion.zoom_scale_min
        start = chunks[g].start
        start_out = to_output(plan.segments, start)
        if scale <= 1.0 or start_out - last_out < motion.zoom_every_s:
            continue
        end = chunks[g].end
        for c in chunks[g:]:
            end = c.end
            held = to_output(plan.segments, end, not_before=start_out) - start_out
            if held >= motion.zoom_hold_s or c.lines[-1].endswith(SENTENCE_END):
                break
        zooms.append(Zoom(start=start, end=end, scale=scale, ramp_s=motion.zoom_ramp_s))
        last_out = start_out
    return zooms


def _bounce(t: float, low: float, high: float, speed: float, rising: bool) -> float:
    """Scale after t seconds moving at `speed` between low and high, turning at the ends."""
    span = high - low
    if span <= 0:
        return low
    pos = (t * speed) % (2 * span)
    up = pos if pos <= span else 2 * span - pos
    return low + up if rising else high - up


def plan_drifts(
    plan: EditPlan, bounds: Bounds, clip: int, centred: bool, motion: MotionStyle
) -> list[Drift]:
    """Slow push-ins / pull-outs for one clip's segments, continuous within a piece and
    alternating direction from piece to piece. Each Drift is one straight stretch."""
    if motion.drift == "off":
        return []
    segs = plan.segments
    starts = piece_starts(segs, bounds)
    low, high, speed = motion.drift_scale_min, motion.drift_scale_max, motion.drift_speed
    period = (high - low) / speed if high > low else float("inf")
    drifts: list[Drift] = []
    for n, first in enumerate(starts):
        last = starts[n + 1] if n + 1 < len(starts) else len(segs)
        start, end = bounds[clip]
        if not start - 1e-6 <= segs[first].start < end:
            continue
        rising = n % 2 == 0
        t = 0.0  # seconds into the piece
        for seg in segs[first:last]:
            moving = motion.drift == "all" or seg.kind == "scene" or centred
            a = seg.start
            while moving and a < seg.end - 1e-6:
                local = t + (a - seg.start)
                to_turn = period - (local % period) if period != float("inf") else float("inf")
                if to_turn < 1e-6:  # on a turning point (float rounding): a whole leg
                    to_turn = period
                b = min(seg.end, a + to_turn)
                drifts.append(Drift(
                    start=a, end=b,
                    scale_from=_bounce(local, low, high, speed, rising),
                    scale_to=_bounce(local + (b - a) - 1e-9, low, high, speed, rising),
                ))
                a = b
            t += seg.duration
    return drifts


Pair = tuple[float, float, float, float]  # two faces: left edge, right edge, mean y, face w


def _pair(faces: list[Face], style: FramingStyle) -> Pair | None:
    """The two biggest faces, when the second is big enough to be a person in the shot (not
    a passer-by): the box around both."""
    if len(faces) < 2:
        return None
    a, b = sorted(faces, key=lambda f: f.w * f.h, reverse=True)[:2]
    if b.w * b.h < style.second_face_min_share * a.w * a.h:
        return None
    return (min(a.x - a.w / 2, b.x - b.w / 2), max(a.x + a.w / 2, b.x + b.w / 2),
            (a.y + b.y) / 2, a.w)


def detect_path(
    source: Path, width: int, height: int, style: FramingStyle, detector: FaceDetector,
    sizes: list[float] | None = None, pairs: list[Pair | None] | None = None,
) -> tuple[list[float], list[float | None], list[float | None]]:
    """Face centre per sampled frame (None: no face). Face heights go into `sizes`; with
    `pairs`, two people's box per sampled frame (None: not two) in source pixels."""
    dw = min(DETECT_WIDTH, width) // 2 * 2
    dh = max(2, round(dw * height / width / 2) * 2)
    sx, sy = width / dw, height / dh
    times: list[float] = []
    xs: list[float | None] = []
    ys: list[float | None] = []
    previous: tuple[float, float] | None = None
    for t, frame in media.sample_frames(source, style.sample_fps, dw, dh):
        faces = [f for f in detector.detect(frame)
                 if f.score >= style.min_confidence and f.h * sy >= style.min_face_px]
        times.append(t)
        if pairs is not None:
            two = _pair(faces, style)
            pairs.append(None if two is None
                         else (two[0] * sx, two[1] * sx, two[2] * sy, two[3] * sx))
        if faces:
            face = _pick(faces, previous)
            previous = (face.x, face.y)
            xs.append(face.x * sx)
            ys.append(face.y * sy)
            if sizes is not None:
                sizes.append(face.h * sy)
        else:
            xs.append(None)
            ys.append(None)
    return times, xs, ys


def plan_framing(
    media_info: MediaInfo,
    source: Path,
    plan: EditPlan,
    style: FramingStyle,
    zone: SafeZone,
    detector: FaceDetector | None,
    offset: float = 0.0,
    zooms: list[Zoom] | None = None,
) -> FramingResult:
    """Framing for one clip that starts at `offset` on the joined timeline."""
    width, height = upright_size(media_info)
    if width < 16 or height < 16:
        raise StageError(f"The video is only {width}x{height} pixels.", "Use a real recording.")
    crop = center_crop(width, height)
    if zooms is None:
        zooms = []
    framing = Framing(source_width=width, source_height=height, crop=crop, zooms=zooms)
    if detector is None:
        return FramingResult(framing)
    sizes: list[float] = []
    pairs: list[Pair | None] = []
    times, xs, ys = detect_path(source, width, height, style, detector, sizes, pairs)
    times = [offset + t for t in times]
    found = sum(x is not None for x in xs)
    if not times or found / len(times) < style.min_face_ratio:
        share = 0 if not times else round(100 * found / len(times))
        return FramingResult(
            framing,
            [f"A face was found in only {share}% of the video, so it uses a centre crop."],
        )
    together = steady_pairs(pairs, style)
    if style.two_face_ratio > 0 and \
            sum(p is not None for p in together) / len(times) >= style.two_face_ratio:
        return group_framing(framing, times, together, style)
    path = smooth_path(times, _fill_gaps(xs), _fill_gaps(ys), crop.width, style)
    framing = framing.model_copy(update={
        "method": "face",
        "path": path,
        "face_target_y": style.face_target_y,
        "base_scale": max(lift_scale(path, crop, height, style, zone),
                          size_scale(sizes, crop, style)),
    })
    return FramingResult(framing)


def steady_pairs(pairs: list[Pair | None], style: FramingStyle) -> list[Pair | None]:
    """The pairs that are two people together: runs of consecutive samples in which the gap
    between the faces changes by less than group_max_change face widths, lasting at least
    group_min_run_s. Others become None (a crowd's second face changes every sample)."""
    out: list[Pair | None] = [None] * len(pairs)
    need = max(1, round(style.group_min_run_s * style.sample_fps))
    run: list[int] = []
    for i, pair in enumerate([*pairs, None]):
        last = pairs[run[-1]] if run else None
        if pair is not None and last is not None and \
                abs((pair[1] - pair[0]) - (last[1] - last[0])) \
                < style.group_max_change * max(pair[3], last[3]):
            run.append(i)
            continue
        if len(run) >= need:
            for k in run:
                out[k] = pairs[k]
        run = [i] if pair is not None else []
    return out


def group_framing(framing: Framing, times: list[float], pairs: list[Pair | None],
                  style: FramingStyle) -> FramingResult:
    """Two people: the crop follows the middle of both faces (frames with one face keep the
    last middle), with no base zoom; punch-ins are capped so both faces and group_margin stay
    in. Too far apart for 9:16 (in most frames): the crop sits between them, with a warning."""
    crop = framing.crop
    xs = [None if p is None else (p[0] + p[1]) / 2 for p in pairs]
    ys = [None if p is None else p[2] for p in pairs]
    path = smooth_path(times, _fill_gaps(xs), _fill_gaps(ys), crop.width, style)
    widths = sorted(p[1] - p[0] for p in pairs if p is not None)
    need = widths[int(0.9 * (len(widths) - 1))] + 2 * style.group_margin * crop.width
    room = crop.width / need  # the largest zoom that still shows both
    zooms = [z.model_copy(update={"scale": min(z.scale, room)}) for z in framing.zooms
             if room > 1.001]
    warnings = [] if room >= 1 else [
        "The two people are too far apart for a 9:16 frame, so it sits between them."]
    framing = framing.model_copy(update={
        "method": "group", "path": path, "face_target_y": style.face_target_y,
        "base_scale": 1.0, "zooms": zooms,
    })
    return FramingResult(framing, warnings)


def plan_job_framing(
    clips: list[SourceClip],
    bounds: Bounds,
    plan: EditPlan,
    style: FramingStyle,
    zone: SafeZone,
    detector: FaceDetector | None,
    motion: MotionStyle | None = None,
) -> tuple[JobFraming, list[str]]:
    """Frame each clip on its own: the face where one is clear, else a steady centre crop.
    Clips the plan doesn't use get a centre crop without looking for faces. `motion` adds
    punch-ins and drifts (none without it)."""
    zooms = plan_zooms(plan, motion) if motion else []
    framings: list[Framing] = []
    warnings: list[str] = []
    for k, clip in enumerate(clips):
        start, end = bounds[k]
        if clip.media is None:
            raise StageError(f"{clip.name} wasn't checked yet.", "Run: reelbox rerun <job>")
        used = any(start - 1e-6 <= seg.start < end for seg in plan.segments)
        own = [z.model_copy(update={"end": min(z.end, end)})
               for z in zooms if start - 1e-6 <= z.start < end]
        result = plan_framing(clip.media, Path(clip.path), plan, style, zone,
                              detector if used else None, offset=start, zooms=own)
        if motion is not None:
            centred = result.framing.method == "center"
            result.framing.drifts = plan_drifts(plan, bounds, k, centred, motion)
        framings.append(result.framing)
        speech = any(start - 1e-6 <= seg.start < end and seg.kind == "speech"
                     for seg in plan.segments)
        if speech:  # for scenery a steady centre crop is the plan, not a fallback
            prefix = f"{clip.name}: " if len(clips) > 1 else ""
            warnings += [prefix + w for w in result.warnings]
    return JobFraming(clips=framings), warnings


def used_shake(samples: list[ShotSample], plan: EditPlan, start: float, end: float
               ) -> float | None:
    """Mean shake of the samples inside the clip's planned segments; None if none fall there."""
    spans = [(seg.start, seg.end) for seg in plan.segments if start - 1e-6 <= seg.start < end]
    inside = [s.shake for s in samples if any(a - 1e-6 <= s.t < b for a, b in spans)]
    return statistics.fmean(inside) if inside else None


def stabilize_clips(framing: JobFraming, clips: list[SourceClip], bounds: Bounds,
                    plan: EditPlan, shots: Shots | None, shot_style: ShotStyle,
                    settings: StabilizeStyle, folder: Path) -> None:
    """Steady used centre-crop clips that shake more than settings.shake_threshold: record
    each one's shake and its vid.stab motion file (made once, kept in the job folder).
    Shake comes from shots.json, measured here for clips it has no samples for (speech)."""
    for k, (clip, clip_framing) in enumerate(zip(clips, framing.clips, strict=True)):
        clip_framing.shake, clip_framing.stabilize = None, ""
        start, end = bounds[k]
        if not settings.enabled or clip_framing.method != "center":
            continue
        if not any(start - 1e-6 <= seg.start < end for seg in plan.segments):
            continue
        known = next((c.samples for c in shots.clips if c.clip == k), []) if shots else []
        if not known:
            frames = media.gray_frames(Path(clip.path), 0.0, end - start,
                                       shot_style.sample_fps, shot_style.analysis_px)
            known = [ShotSample(t=start + i / shot_style.sample_fps, shake=shake)
                     for i, shake in enumerate(camera_shake(frames))]
        shake = used_shake(known, plan, start, end)
        if shake is None:
            continue
        clip_framing.shake = round(shake, 4)
        if shake <= settings.shake_threshold:
            continue
        name = f"{STAB_DIR}/clip_{k}_s{settings.shakiness}a{settings.accuracy}.trf"
        if not (folder / name).is_file():
            media.stab_detect(Path(clip.path), folder / name, settings)
        clip_framing.stabilize = name
