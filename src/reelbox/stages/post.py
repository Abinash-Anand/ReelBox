"""Stage 6: the post kit next to a final Reel: a cover image and the post text with hashtags.
Design: docs/features/post-kit.md."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from reelbox import media
from reelbox.broll import kept_sentences
from reelbox.contracts import EditPlan, JobFraming, PostKit, Shots, Style, Transcript
from reelbox.geometry import crop_at
from reelbox.llm import Asker, Attachment, LLMError, ask_cached
from reelbox.shots import clip_notes, looks_by_clip
from reelbox.stages.render import snap_segments
from reelbox.store import save_artifact
from reelbox.timeline import Bounds, clip_at, overlaps, to_local, to_output, to_source

POST_FILE = "post.json"
HASHTAG = re.compile(r"^#\w{1,60}$")

COVER_SYSTEM = """You choose the cover of an Instagram Reel. You get numbered frames from the
Reel. Pick the one that makes the best cover: a clear face or subject, good light, a
readable title if there is one, nothing cut off, eyes open, a natural expression.
Answer with JSON only: {"best": <number>}"""

POST_SYSTEM = """You write the Instagram post for a Reel. Write in the Reel's language.
Write as the creator posting it, in the first person where it fits; never "This Reel" or
"In this video". Use only what is said or shown in it: invent no facts, names, places or
numbers.
Answer with JSON only:
{{"caption": "<2-4 short lines: a hook line first, then what the Reel is about; no hashtags>",
 "hashtags": ["#...", ...]}}
At most {max_tags} hashtags, specific ones before general ones, no spaces inside a hashtag."""


@dataclass(frozen=True)
class PostResult:
    kit: PostKit
    warnings: list[str]


def cover_times(plan: EditPlan, bounds: Bounds, fps: float, title: str | None,
                style: Style) -> list[float]:
    """Candidate cover moments (Reel seconds): the title card's hold, then the middle of each
    shot, spread evenly over the Reel, at most post.cover_candidates in all."""
    segments = snap_segments(plan.segments, fps, bounds)
    shift = overlaps(segments, plan.transitions, bounds, fps)
    mids = []
    for seg in segments:
        t0 = to_output(segments, seg.start, overlaps=shift)
        t1 = to_output(segments, seg.end, not_before=t0, overlaps=shift)
        mids.append(round((t0 + t1) / 2, 3))
    gfx = style.graphics
    first = [(gfx.title_in_ms + gfx.title_hold_ms / 2) / 1000] if title else []
    room = max(style.post.cover_candidates - len(first), 0)
    if len(mids) > room:
        mids = [mids[round(k * (len(mids) - 1) / max(room - 1, 1))] for k in range(room)]
    return first + mids


def _best(answer: dict[str, Any] | None, count: int) -> int | None:
    best = answer.get("best") if answer else None
    return best if isinstance(best, int) and not isinstance(best, bool) and \
        0 <= best < count else None


def _jpeg(frame: NDArray[np.uint8], height: int) -> bytes:
    """A small JPEG of a frame, for the vision model."""
    image = Image.fromarray(frame)
    image.thumbnail((height, height))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=85)
    return out.getvalue()


def pick_cover(folder: Path, frames: list[NDArray[np.uint8]], times: list[float],
               fallback: int, style: Style, client: Asker | None, refresh: bool
               ) -> tuple[int, list[str]]:
    """Index of the cover among `frames` (shown at `times`): GWDG's choice, else `fallback`."""
    if len(frames) == 1:
        return 0, []
    stills = [Attachment("image", _jpeg(f, style.llm.frame_height)) for f in frames]
    user = "Frames: " + ", ".join(f"[{n}] at {t:.1f} s" for n, t in enumerate(times))
    try:
        answer = ask_cached(client, folder, "cover", COVER_SYSTEM, user,
                            style.llm.vision_model, stills, refresh)
    except LLMError as err:
        return fallback, [f"Choosing the cover failed: {err} Used a frame from the best clip."]
    chosen = _best(answer, len(frames))
    return (fallback, []) if chosen is None else (chosen, [])


def cover_frames(reel: Path, times: list[float], titled: bool, plan: EditPlan,
                 bounds: Bounds, fps: float, sources: list[Path], framing: JobFraming | None,
                 style: Style) -> list[NDArray[np.uint8]]:
    """The candidate covers at full size. A shot's frame comes from its clip with the Reel's
    crop and grade but no captions (a half sentence on a cover looks unfinished); the title
    card's frame, and every frame when the framing is unknown, comes from the Reel."""
    info = media.probe(reel)
    segments = snap_segments(plan.segments, fps, bounds)
    shift = overlaps(segments, plan.transitions, bounds, fps)
    frames = []
    for n, t in enumerate(times):
        if (titled and n == 0) or framing is None or len(sources) != len(framing.clips):
            frames.append(media.grab_frame(reel, t, info.width, info.height))
            continue
        at = to_source(segments, t, overlaps=shift)
        clip, local = to_local(bounds, at)
        frames.append(media.grab_frame(sources[clip], local, info.width, info.height,
                                       crop=crop_at(framing.clips[clip], at),
                                       grade=style.grade, color=style.color))
    return frames


def clean_hashtags(tags: object, limit: int) -> list[str]:
    """Hashtags that Instagram takes: '#' + letters, digits or '_', no repeats, at most limit."""
    out: list[str] = []
    if not isinstance(tags, list):
        return out
    for tag in tags:
        if not isinstance(tag, str):
            continue
        tag = tag.strip()
        tag = tag if tag.startswith("#") else "#" + tag
        if HASHTAG.match(tag) and tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out[:limit]


def post_prompt(texts: list[str], notes: list[str], language: str, title: str | None,
                brief: str | None, style: Style) -> tuple[str, str]:
    lines = [f"Language: {language}"]
    if title:
        lines.append(f"Title: {title}")
    if brief:
        lines.append(f"Creator's brief: {brief}")
    if notes:
        lines += ["What the clips show:", *notes]
    if texts:
        lines += ["What is said, in order:", *texts]
    return POST_SYSTEM.format(max_tags=style.post.max_hashtags), "\n".join(lines)


def write_text(folder: Path, transcript: Transcript | None, plan: EditPlan,
               shots: Shots | None, title: str | None, brief: str | None, style: Style,
               client: Asker | None, refresh: bool) -> tuple[str, list[str], str, list[str]]:
    """(caption, hashtags, source, warnings). Without GWDG: the title or first sentence."""
    texts = ([" ".join(transcript.words[i].text for i in s)
              for s in kept_sentences(plan, transcript)] if transcript else [])
    fallback = title or (texts[0] if texts else "")
    language = transcript.language if transcript else "en"
    system, user = post_prompt(texts, clip_notes(shots), language, title, brief, style)
    try:
        answer = ask_cached(client, folder, "post", system, user, style.llm.plan_model,
                            refresh=refresh)
    except LLMError as err:
        return fallback, [], "rules", [f"Writing the post text failed: {err} Used the "
                                       "title or first sentence, without hashtags."]
    caption = answer.get("caption") if answer else None
    if not isinstance(caption, str) or not caption.strip():
        note = (f"{style.llm.api_key_env} is not set, so the post text is the title or first "
                "sentence, without hashtags." if answer is None and client is None
                else "The post text came back empty; used the title or first sentence.")
        return fallback, [], "rules", [note]
    limit = style.post.max_caption_chars
    text = "\n".join(line.strip() for line in caption.strip().splitlines())
    return (text[:limit].rsplit(" ", 1)[0] if len(text) > limit else text,
            clean_hashtags(answer.get("hashtags") if answer else None,
                           style.post.max_hashtags), "llm", [])


def make_post(
    folder: Path, reel: Path, plan: EditPlan, transcript: Transcript | None,
    shots: Shots | None, bounds: Bounds, fps: float, style: Style, title: str | None,
    brief: str | None, vision: Asker | None, writer: Asker | None, refresh: bool = False,
    sources: list[Path] | None = None, framing: JobFraming | None = None,
) -> PostResult:
    """Write <reel>_cover.jpg and <reel>_post.txt next to the Reel, and post.json."""
    times = cover_times(plan, bounds, fps, title, style)
    looks = looks_by_clip(shots)
    segments = snap_segments(plan.segments, fps, bounds)
    shift = overlaps(segments, plan.transitions, bounds, fps)
    clips = [clip_at(bounds, to_source(segments, t, overlaps=shift)) for t in times]
    fallback = 0 if title or not looks else max(range(len(times)),
                                                key=lambda n: looks.get(clips[n], -1.0))
    frames = cover_frames(reel, times, bool(title), plan, bounds, fps, sources or [],
                          framing, style)
    chosen, warnings = pick_cover(folder, frames, times, fallback, style, vision, refresh)
    cover = reel.with_name(reel.stem + "_cover.jpg")
    Image.fromarray(frames[chosen]).save(cover, quality=92)
    caption, hashtags, source, told = write_text(folder, transcript, plan, shots, title,
                                                 brief, style, writer, refresh)
    text_file = reel.with_name(reel.stem + "_post.txt")
    body = caption + ("\n\n" + " ".join(hashtags) if hashtags else "") + "\n"
    text_file.write_text(body, encoding="utf-8")
    kit = PostKit(caption=caption, hashtags=hashtags, cover_time_s=round(times[chosen], 3),
                  cover_path=str(cover), text_path=str(text_file), source=source)
    save_artifact(folder, POST_FILE, kit)
    return PostResult(kit, warnings + told)
