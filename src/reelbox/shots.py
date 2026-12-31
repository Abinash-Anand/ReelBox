"""What the clips look like. GWDG's vision model rates and describes each clip; camera shake
is measured here (per-frame analysis, like face tracking). Used by the plan stage to place
and weigh scenery; saved as jobs/<id>/shots.json."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from reelbox import media
from reelbox.contracts import ClipShots, Shots, ShotSample, Style, Transcript
from reelbox.llm import ANSWERS_DIR, Asker, Attachment, LLMError, ask_cached
from reelbox.timeline import Bounds

SHOTS_FILE = "shots.json"

LOOK_SYSTEM = """You judge raw phone clips for a cinematic Instagram Reel.
You get stills from ONE clip, in time order. Answer with JSON only:
{"description": "<one short sentence: what the clip shows>", "look": <number 0-10>}
"look" is how good the clip looks as a shot. Use the whole range:
9-10 striking (beautiful light, strong composition, a clear subject),
6-8 good, 5 ordinary, 3-4 weak (flat, cluttered, badly framed),
0-2 unusable (dark, blurred, tilted, nothing to see)."""


def camera_shake(frames: NDArray[np.uint8]) -> list[float]:
    """Per frame: how much the camera's frame-to-frame shift changed (pixels). A steady pan
    scores near 0, a wobbling hand high. Phase correlation follows the whole picture, so
    people and boats moving through it barely count."""
    import cv2

    if len(frames) < 2:
        return [0.0] * len(frames)
    size = frames.shape[1:]
    window = cv2.createHanningWindow((size[1], size[0]), cv2.CV_32F)
    shifts = [(0.0, 0.0)]
    for a, b in zip(frames[:-1], frames[1:], strict=True):
        (dx, dy), _ = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32), window)
        shifts.append((float(dx), float(dy)))
    shifts[0] = shifts[1]
    shake = [float(np.hypot(b[0] - a[0], b[1] - a[1]))
             for a, b in zip(shifts[:-1], shifts[1:], strict=True)]
    return [shake[0], *shake]


def look_prompt(times: list[float]) -> tuple[str, str]:
    user = "Stills at " + ", ".join(f"{t:.1f} s" for t in times) + " of the clip."
    return LOOK_SYSTEM, user


def _look_answer(answer: dict[str, Any] | None) -> tuple[str, float | None]:
    if answer is None:
        return "", None
    text = answer.get("description")
    look = answer.get("look")
    description = text.strip()[:200] if isinstance(text, str) else ""
    if isinstance(look, (int, float)) and not isinstance(look, bool):
        return description, min(max(float(look), 0.0), 10.0)
    return description, None


def measure_shots(
    folder: Path, paths: list[Path], bounds: Bounds, transcript: Transcript, style: Style,
    client: Asker | None, refresh: bool = False,
) -> tuple[Shots, list[str]]:
    """Shake samples for clips without speech, and GWDG's look and description per clip
    (saved answers are reused). A GWDG failure leaves looks out, with one warning."""
    settings = style.shots
    words = transcript.words
    clips: list[ClipShots] = []
    warnings: list[str] = []
    asking = client if settings.vision and style.llm.enabled else None
    for k, (path, (start, end)) in enumerate(zip(paths, bounds, strict=True)):
        duration = end - start
        samples: list[ShotSample] = []
        if not any(start <= w.start < end for w in words):
            frames = media.gray_frames(path, 0.0, duration, settings.sample_fps,
                                       settings.analysis_px)
            samples = [ShotSample(t=round(start + i / settings.sample_fps, 3),
                                  shake=round(s, 4))
                       for i, s in enumerate(camera_shake(frames))]
        description, look = "", None
        saved = (folder / ANSWERS_DIR / f"shots_{k}.json").is_file()
        if settings.vision and style.llm.enabled and not warnings and (asking or saved):
            n = settings.stills_per_clip
            times = [(i + 0.5) * duration / n for i in range(n)]
            system, user = look_prompt(times)
            try:
                stills = [Attachment("image", media.proxy_still(path, t, style.llm.frame_height,
                                                          style.color))
                          for t in times]
                answer = ask_cached(asking, folder, f"shots_{k}", system, user,
                                    style.llm.vision_model, stills, refresh)
            except LLMError as err:
                warnings.append(f"Rating the clips failed: {err} Scenes are weighed equally.")
                answer = None
            description, look = _look_answer(answer)
        clips.append(ClipShots(clip=k, description=description, look=look, samples=samples))
    return Shots(clips=clips), warnings


def best_start(start: float, end: float, keep: float, samples: list[ShotSample],
               center_weight: float, step: float = 0.1) -> float:
    """Start of the steadiest `keep`-second window inside [start, end]: least mean shake,
    plus `center_weight` per share of the stretch away from its middle."""
    room = end - start - keep
    if room <= 0 or not samples:
        return start + max(room, 0.0) / 2
    middle = (start + end) / 2
    best, best_cost = start + room / 2, float("inf")
    for i in range(int(room / step) + 1):
        s = start + i * step
        inside = [p.shake for p in samples if s <= p.t <= s + keep]
        if not inside:
            continue
        cost = sum(inside) / len(inside) + center_weight * abs(s + keep / 2 - middle) / (
            end - start)
        if cost < best_cost - 1e-9:
            best, best_cost = s, cost
    return best


def looks_by_clip(shots: Shots | None) -> dict[int, float]:
    return {} if shots is None else {c.clip: c.look for c in shots.clips if c.look is not None}


def clip_notes(shots: Shots | None) -> list[str]:
    """One line per described clip, for the story model."""
    if shots is None:
        return []
    return [f"Clip {c.clip + 1}: {c.description}" for c in shots.clips if c.description]
