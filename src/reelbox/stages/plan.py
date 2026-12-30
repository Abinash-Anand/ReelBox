"""Stage 3: decide what to keep (pauses, fillers, length) and how captions are grouped.

`plan_edit` uses rules only. `plan_story` applies an LLM's StoryPick: the hook sentences
go first, then the kept sentences in source order. Writes edit_plan.json.
"""

from __future__ import annotations

import string
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from reelbox.contracts import (
    Accent,
    CaptionChunk,
    CaptionStyle,
    EditPlan,
    GraphicsStyle,
    PacingStyle,
    Segment,
    Shots,
    ShotSample,
    StageError,
    StoryPick,
    Transcript,
    Transition,
    TransitionStyle,
    Word,
)
from reelbox.shots import best_start
from reelbox.timeline import (
    Bounds,
    clip_at,
    output_duration,
    overlaps,
    piece_starts,
    split_at_clips,
    to_output,
)

PLAN_FILE = "edit_plan.json"
SENTENCE_END = (".", "!", "?", "…")
MIN_SEGMENT_S = 0.05
ACCENT_WINDOW_S = 60.0  # accents_per_min counts accents in any window this long
_STRIP = string.punctuation + "„“”‚‘’«»…–—"


@dataclass
class PlanResult:
    plan: EditPlan
    warnings: list[str] = field(default_factory=list)


def normalize(text: str) -> str:
    return text.strip(_STRIP + " ").lower()


def ends_sentence(word: Word) -> bool:
    return word.text.rstrip("\"'”“»)]").endswith(SENTENCE_END)


def find_fillers(transcript: Transcript, pacing: PacingStyle) -> list[int]:
    if not pacing.drop_fillers:
        return []
    lists = pacing.fillers.get(transcript.language)
    if lists is None:  # unknown language: use every list
        lists = [f for fs in pacing.fillers.values() for f in fs]
    fillers = {normalize(f) for f in lists}
    return [i for i, w in enumerate(transcript.words) if normalize(w.text) in fillers]


def build_segments(
    words: list[Word], kept: list[int], dropped: set[int], pacing: PacingStyle, duration: float
) -> list[Segment]:
    """Keep the kept words; cut only inside gaps between words."""
    first, last = words[kept[0]], words[kept[-1]]
    segments: list[Segment] = []
    start = max(0.0, first.start - pacing.lead_in_ms / 1000)
    if kept[0] > 0:  # never show the end of a word that was left out
        start = min(first.start, max(start, words[kept[0] - 1].end))
    for a, b in zip(kept, kept[1:], strict=False):
        prev, nxt = words[a], words[b]
        between = [i for i in range(a + 1, b) if i in dropped]
        allowance = (
            pacing.sentence_pause_ms if ends_sentence(prev) else pacing.max_pause_ms
        ) / 1000
        if not between and nxt.start - prev.end <= allowance:
            continue
        left_limit = words[between[0]].start if between else nxt.start
        right_limit = words[between[-1]].end if between else prev.end
        half = allowance / 2
        cut_out = prev.end + min(half, max(0.0, left_limit - prev.end))
        resume = nxt.start - min(half, max(0.0, nxt.start - right_limit))
        if resume <= cut_out:
            continue
        if cut_out - start >= MIN_SEGMENT_S:
            segments.append(Segment(start=start, end=cut_out))
        start = resume
    end = min(duration, last.end + pacing.tail_ms / 1000)
    if kept[-1] + 1 < len(words):
        end = min(end, words[kept[-1] + 1].start)
    end = max(end, last.end)
    if end - start >= MIN_SEGMENT_S:
        segments.append(Segment(start=start, end=end))
    elif segments:
        segments[-1] = Segment(start=segments[-1].start, end=end)
    else:
        segments.append(Segment(start=start, end=start + MIN_SEGMENT_S))
    return segments


def _greedy(texts: list[str], max_chars: int) -> list[str]:
    lines: list[str] = []
    for text in texts:
        if lines and len(lines[-1]) + 1 + len(text) <= max_chars:
            lines[-1] = f"{lines[-1]} {text}"
        else:
            lines.append(text)
    return lines


def wrap(texts: list[str], max_chars: int) -> list[str]:
    """Line wrap; two lines are balanced so no word is left alone on the second line.
    A word longer than max_chars gets a line of its own."""
    lines = _greedy(texts, max_chars)
    if len(lines) != 2:
        return lines
    best = lines
    best_cost = max(len(line) for line in lines)
    for k in range(1, len(texts)):
        a, b = " ".join(texts[:k]), " ".join(texts[k:])
        if len(a) <= max_chars and len(b) <= max_chars and max(len(a), len(b)) < best_cost:
            best, best_cost = [a, b], max(len(a), len(b))
    return best


def _fits(words: list[Word], idx: list[int], style: CaptionStyle) -> bool:
    return len(wrap([words[i].text for i in idx], style.max_chars)) <= style.max_lines


def _borrow(groups: list[list[int]], g: int, words: list[Word], style: CaptionStyle,
            shown: Callable[[int], float]) -> None:
    """A caption still too short (at the end of a clip, or a lone word before a cut) takes
    the previous caption's last words, or else the next caption's first words, while those
    fit, stay in the same sentence, and the neighbour stays long enough."""
    while g > 0 and len(groups[g - 1]) > 1 and shown(g) < style.min_duration_s:
        before, here = groups[g - 1], groups[g]
        if ends_sentence(words[before[-1]]) or not _fits(words, [before[-1], *here], style):
            break
        groups[g - 1], groups[g] = before[:-1], [before[-1], *here]
        if shown(g - 1) < style.min_duration_s:
            groups[g - 1], groups[g] = before, here
            break
    while g + 1 < len(groups) and len(groups[g + 1]) > 1 and shown(g) < style.min_duration_s:
        here, after = groups[g], groups[g + 1]
        if ends_sentence(words[here[-1]]) or not _fits(words, [*here, after[0]], style):
            return
        groups[g], groups[g + 1] = [*here, after[0]], after[1:]
        if shown(g + 1) < style.min_duration_s:
            groups[g], groups[g + 1] = here, after
            return


def build_captions(
    words: list[Word],
    kept: list[int],
    segments: list[Segment],
    pacing: PacingStyle,
    style: CaptionStyle,
) -> list[CaptionChunk]:
    groups: list[list[int]] = []
    current: list[int] = []
    for i in kept:
        if current:
            prev = words[current[-1]]
            too_long = words[i].end - words[current[0]].start > style.max_duration_s
            pause = words[i].start - prev.end > pacing.max_pause_ms / 1000
            if ends_sentence(prev) or pause or too_long or not _fits(words, [*current, i], style):
                groups.append(current)
                current = []
        current.append(i)
    if current:
        groups.append(current)

    # Don't leave one word alone at the end of a sentence: take the word before it along.
    for g in range(1, len(groups)):
        before, here = groups[g - 1], groups[g]
        if (len(here) == 1 and len(before) >= 3 and not ends_sentence(words[before[-1]])
                and _fits(words, [before[-1], *here], style)):
            groups[g - 1], groups[g] = before[:-1], [before[-1], *here]

    def shown(g: int) -> float:
        start = words[groups[g][0]].start
        end = words[groups[g + 1][0]].start if g + 1 < len(groups) else segments[-1].end
        return to_output(segments, end) - to_output(segments, start)

    # Merge captions that would flash by too fast, when the text still fits.
    g = 0
    while g < len(groups):
        if len(groups) > 1 and shown(g) < style.min_duration_s:
            if g + 1 < len(groups) and _fits(words, groups[g] + groups[g + 1], style):
                groups[g : g + 2] = [groups[g] + groups[g + 1]]
                continue
            if g > 0 and _fits(words, groups[g - 1] + groups[g], style):
                groups[g - 1 : g + 1] = [groups[g - 1] + groups[g]]
                g -= 1
                continue
            _borrow(groups, g, words, style, shown)
        g += 1

    chunks = []
    for g, idx in enumerate(groups):
        end = words[groups[g + 1][0]].start if g + 1 < len(groups) else segments[-1].end
        chunks.append(
            CaptionChunk(
                start=words[idx[0]].start,
                end=max(end, words[idx[-1]].end),
                lines=wrap([words[i].text for i in idx], style.max_chars),
                word_indices=idx,
            )
        )
    return chunks


def _truncate(
    words: list[Word], kept: list[int], dropped: set[int], pacing: PacingStyle, duration: float
) -> list[int]:
    """Longest prefix of kept words that fits max_length_s, ending on a sentence if possible."""
    limit = pacing.max_length_s
    fitting = []
    for n in range(1, len(kept) + 1):
        segs = build_segments(words, kept[:n], dropped, pacing, duration)
        if output_duration(segs) > limit:
            break
        fitting.append(n)
    if not fitting:
        return kept[:1]
    sentence_ends = [n for n in fitting if ends_sentence(words[kept[n - 1]])]
    return kept[: (sentence_ends or fitting)[-1]]


def plan_edit(transcript: Transcript, pacing: PacingStyle, captions: CaptionStyle) -> PlanResult:
    words = transcript.words
    dropped = set(find_fillers(transcript, pacing))
    kept = [i for i in range(len(words)) if i not in dropped]
    if not kept:
        raise StageError(
            "The recording only has filler words (um, äh ...).", "Record the point again."
        )
    warnings: list[str] = []
    segments = build_segments(words, kept, dropped, pacing, transcript.duration_s)
    full = output_duration(segments)
    if full > pacing.max_length_s:
        kept = _truncate(words, kept, dropped, pacing, transcript.duration_s)
        segments = build_segments(words, kept, dropped, pacing, transcript.duration_s)
        warnings.append(
            f"Trimmed recording is {full:.0f} s, over the {pacing.max_length_s:.0f} s limit; "
            f"kept the first {output_duration(segments):.0f} s, ending on a full sentence."
        )
    plan = EditPlan(
        segments=segments,
        captions=build_captions(words, kept, segments, pacing, captions),
        dropped_words=sorted(i for i in dropped if i < kept[-1]),
    )
    return PlanResult(plan=plan, warnings=warnings)


PICK_FILE = "llm_pick.json"
LONG_SENTENCE_WORDS = 40

STORY_SYSTEM = """You edit talking-head recordings into short vertical videos (Instagram Reels).
You get the transcript split into numbered sentences, each with its length in seconds
as it will play (pauses already shortened).
Choose:
- "hook": 1 or 2 consecutive sentences that grab attention in the first seconds: a bold
  claim, a surprising fact, a question or a strong result. They are moved to the very start.
- "keep": the sentences that tell the clearest, strongest story after the hook, in their
  given order. Leave out false starts, repeats, tangents and small talk. Do not list the
  hook sentences again.
Hook plus kept sentences must add up to at most {max_s:.0f} seconds. Use the time: aim for
{min_s:.0f} to {max_s:.0f} seconds when there is enough good material.
If the creator gives a brief, choose the hook and sentences that fit it best; the brief
never lets you exceed the length or rewrite the text.
Never rewrite the text; only choose sentence numbers.
Answer with JSON only, no other text:
{{"hook": [numbers], "keep": [numbers], "reason": "one short sentence"}}"""


class PickError(ValueError):
    """The LLM's pick can't be used. The message is safe to show the user."""


def split_sentences(words: list[Word]) -> list[list[int]]:
    """Word indices of each sentence. Very long unpunctuated runs split at their longest pause."""
    sentences: list[list[int]] = []
    current: list[int] = []
    for i, word in enumerate(words):
        current.append(i)
        if ends_sentence(word):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)
    out: list[list[int]] = []
    pending = list(reversed(sentences))
    while pending:
        sent = pending.pop()
        if len(sent) <= LONG_SENTENCE_WORDS:
            out.append(sent)
            continue
        # Cut at the longest pause, never leaving a piece under a quarter of the limit;
        # equal pauses (Whisper often gives none at all) go to the cut nearest the middle.
        edge = LONG_SENTENCE_WORDS // 4
        mid = len(sent) / 2
        cut = max(
            range(edge, len(sent) - edge + 1),
            key=lambda k: (words[sent[k]].start - words[sent[k - 1]].end, -abs(k - mid)),
        )
        pending.extend([sent[cut:], sent[:cut]])
    return out


def story_prompt(
    transcript: Transcript, sentences: list[list[int]], pacing: PacingStyle,
    brief: str | None = None, clip_notes: list[str] | None = None,
) -> tuple[str, str]:
    """System and user messages asking for a StoryPick, with the creator's brief and what
    the clips show, if known."""
    fillers = set(find_fillers(transcript, pacing))
    words = transcript.words
    lines = [f"Language: {transcript.language}"]
    if brief:
        lines.append(f"Creator's brief: {brief}")
    if clip_notes:
        lines.append("What the clips show, in order:")
        lines += clip_notes
    lines.append("Sentences:")
    for n, sent in enumerate(sentences):
        kept = [i for i in sent if i not in fillers]
        text = " ".join(words[i].text for i in kept) or "(filler only)"
        length = _played_length(transcript, kept, pacing)
        lines.append(f"[{n}] ({length:.1f} s) {text}")
    system = STORY_SYSTEM.format(max_s=pacing.max_length_s,
                                 min_s=pacing.max_length_s * STORY_FILL)
    return system, "\n".join(lines)


STORY_FILL = 0.8  # the model is asked to fill at least this share of the length


def _played_length(transcript: Transcript, kept: list[int], pacing: PacingStyle) -> float:
    """How long these words play once cut (pauses shortened, padding added)."""
    if not kept:
        return 0.0
    words = transcript.words
    others = set(range(len(words))) - set(kept)
    return output_duration(build_segments(words, kept, others, pacing, transcript.duration_s))


def _separate(
    first: list[Segment], second: list[Segment]
) -> tuple[list[Segment], list[Segment]]:
    """Cut both lists at the middle of any source overlap, so no moment plays twice.

    Overlaps only come from padding (lead-in, tail), so the middle lies between words.
    """
    a = [[seg.start, seg.end] for seg in first]
    b = [[seg.start, seg.end] for seg in second]
    for x in a:
        for y in b:
            lo, hi = max(x[0], y[0]), min(x[1], y[1])
            if lo >= hi:
                continue
            mid = (lo + hi) / 2
            if x[0] <= y[0]:  # x comes first in the source
                x[1], y[0] = mid, mid
            else:
                y[1], x[0] = mid, mid

    def keep(spans: list[list[float]]) -> list[Segment]:
        return [Segment(start=s, end=e) for s, e in spans if e - s >= MIN_SEGMENT_S]

    return keep(a), keep(b)


def plan_story(
    transcript: Transcript, pacing: PacingStyle, captions: CaptionStyle, pick: StoryPick
) -> PlanResult:
    """Hook sentences first, then the kept sentences in source order."""
    words = transcript.words
    sentences = split_sentences(words)
    count = len(sentences)
    for n in [*pick.hook, *pick.keep]:
        if not 0 <= n < count:
            raise PickError(f"The pick names sentence {n}, but there are only {count}.")
    hook_ids = sorted(set(pick.hook))
    keep_ids = sorted(set(pick.keep) - set(hook_ids))
    fillers = set(find_fillers(transcript, pacing))

    def kept_words(ids: list[int]) -> list[int]:
        return [i for n in ids for i in sentences[n] if i not in fillers]

    def segments_for(ids: list[int]) -> list[Segment]:
        kept = kept_words(ids)
        if not kept:
            return []
        others = set(range(len(words))) - set(kept)
        return build_segments(words, kept, others, pacing, transcript.duration_s)

    hook_segments = segments_for(hook_ids)
    if not hook_segments:
        raise PickError("The hook the model picked has only filler words.")
    if output_duration(hook_segments) > pacing.max_length_s:
        raise PickError(
            f"The hook the model picked is {output_duration(hook_segments):.0f} s long, "
            f"over the {pacing.max_length_s:.0f} s limit."
        )
    warnings: list[str] = []
    dropped_story: list[int] = []

    def total_for(ids: list[int]) -> float:
        hook_cut, story = _separate(hook_segments, segments_for(ids))
        return output_duration(hook_cut) + output_duration(story)

    while keep_ids and total_for(keep_ids) > pacing.max_length_s:
        # Drop the one sentence that leaves the Reel fullest within the limit; if no single
        # sentence is enough, the last one goes and the loop goes on.
        fits = [(total_for([k for k in keep_ids if k != n]), n) for n in keep_ids]
        fits = [(t, n) for t, n in fits if t <= pacing.max_length_s]
        drop = max(fits)[1] if fits else keep_ids[-1]
        keep_ids.remove(drop)
        dropped_story.append(drop)
    hook_segments, story_segments = _separate(hook_segments, segments_for(keep_ids))
    if dropped_story:
        warnings.append(
            f"The model's pick was over the {pacing.max_length_s:.0f} s limit; "
            f"left out {len(dropped_story)} of its sentences."
        )
    hook_kept, story_kept = kept_words(hook_ids), kept_words(keep_ids)
    chunks = build_captions(words, hook_kept, hook_segments, pacing, captions)
    if story_kept and story_segments:
        chunks += build_captions(words, story_kept, story_segments, pacing, captions)
    shown = set(hook_kept) | set(story_kept)
    shown_sentences = {i for n in [*hook_ids, *keep_ids] for i in sentences[n]}
    plan = EditPlan(
        segments=[*hook_segments, *story_segments],
        captions=chunks,
        dropped_words=sorted(shown_sentences - shown),
        hook=Segment(start=hook_segments[0].start, end=hook_segments[-1].end),
        source="llm",
    )
    return PlanResult(plan=plan, warnings=warnings)


# --- Scenes: speechless picture kept between scene_min_s and scene_max_s (multi-clip jobs) ---

_EPS = 1e-6


LOOK_TOP = 10.0  # GWDG's look scale is 0-10; an unrated clip counts as the middle


def _window(start: float, end: float, keep: float, anchor: str, speed: float = 1.0
            ) -> Segment:
    """A scene of `keep` source seconds inside [start, end], held against `anchor`
    (start/end/middle), played at `speed`."""
    if anchor == "end":
        return Segment(start=end - keep, end=end, kind="scene", speed=speed)
    if anchor == "start":
        return Segment(start=start, end=start + keep, kind="scene", speed=speed)
    mid = (start + end) / 2
    return Segment(start=mid - keep / 2, end=mid + keep / 2, kind="scene", speed=speed)


def highlight_windows(start: float, end: float, pacing: PacingStyle, samples: list[ShotSample],
                      center_weight: float, speed: float = 1.0) -> list[Segment]:
    """Up to pacing.scene_windows scenes from one speechless clip, in source order: the
    steadiest full-length window first (its middle without shake samples), then more from
    what is left, each at least scene_window_gap_s from the others and scene_min_s long
    (all in played seconds; a clip shorter than scene_min_s is kept whole)."""
    longest = pacing.scene_max_s * speed
    keep = min(end - start, longest)
    if keep < MIN_SEGMENT_S:
        return []
    first = best_start(start, end, keep, samples, center_weight)
    windows = [Segment(start=first, end=first + keep, kind="scene", speed=speed)
               if samples else _window(start, end, keep, "middle", speed)]
    gap = pacing.scene_window_gap_s * speed
    while len(windows) < pacing.scene_windows:
        spans, edge = [], start
        for w in sorted(windows, key=lambda w: w.start):
            spans.append((edge, w.start - gap))
            edge = w.end + gap
        spans.append((edge, end))
        a, b = max(spans, key=lambda span: span[1] - span[0])
        if b - a < pacing.scene_min_s * speed - _EPS:
            break
        keep = min(b - a, longest)
        at = best_start(a, b, keep, samples, center_weight)
        windows.append(Segment(start=at, end=at + keep, kind="scene", speed=speed)
                       if samples else _window(a, b, keep, "middle", speed))
    return sorted(windows, key=lambda w: w.start)


def find_scenes(
    transcript: Transcript, bounds: Bounds, pacing: PacingStyle, shots: Shots | None = None,
    center_weight: float = 0.0, speeds: dict[int, float] | None = None,
) -> list[Segment]:
    """Speechless stretches to keep. A clip without speech gives its steadiest stretch when
    `shots` has its shake, else its middle (a clip shorter than scene_min_s is kept whole);
    with `clip_edges`, so do the stretches before and after the speech in each clip, next to
    the speech. `speeds` slows a speechless clip's scene (slow motion); scene_max_s then
    limits its played length."""
    words = transcript.words
    shaky = {c.clip: c.samples for c in shots.clips} if shots is not None else {}
    scenes: list[Segment] = []
    for k, (start, end) in enumerate(bounds):
        inside = [w for w in words if start - _EPS <= w.start < end]
        if not inside:
            scenes += highlight_windows(start, end, pacing, shaky.get(k, []), center_weight,
                                        (speeds or {}).get(k, 1.0))
            continue
        if pacing.scenes != "clip_edges":
            continue
        lead_end = inside[0].start - pacing.lead_in_ms / 1000
        if lead_end - start >= pacing.scene_min_s:
            keep = min(lead_end - start, pacing.scene_max_s)
            scenes.append(_window(start, lead_end, keep, "end"))
        tail_start = inside[-1].end + pacing.tail_ms / 1000
        if end - tail_start >= pacing.scene_min_s:
            keep = min(end - tail_start, pacing.scene_max_s)
            scenes.append(_window(tail_start, end, keep, "start"))
    return scenes


def speech_pacing(pacing: PacingStyle, scenes: list[Segment]) -> PacingStyle:
    """Pacing for the speech part: the length limit minus what the scenes need at least."""
    if not scenes:
        return pacing
    reserved = sum(min(s.played, pacing.scene_min_s) for s in scenes)
    return pacing.model_copy(update={"max_length_s": max(pacing.max_length_s - reserved, 1.0)})


def _has_word(seg: Segment, words: list[Word]) -> bool:
    """A word belongs to the piece holding its middle (a word cut off at a clip's end
    doesn't make the next clip's first moments speech)."""
    return any(seg.start <= (w.start + w.end) / 2 < seg.end for w in words)


def _shrink(scenes: list[Segment], speech: list[Segment], excess: float, floor: float,
            weights: list[float] | None = None) -> list[Segment]:
    """Shorten scenes by `excess` played seconds in total, none below `floor`: evenly, or in
    proportion to `weights` (weaker shots give more). A scene next to speech keeps its side
    next to the speech."""
    out = list(scenes)
    weight = weights if weights is not None else [1.0] * len(out)
    for _ in range(len(out) + 1):
        room = [max(0.0, s.played - floor) for s in out]
        if excess <= _EPS or sum(room) <= _EPS:
            break
        total = sum(w for w, r in zip(weight, room, strict=True) if r > _EPS)
        planned = excess
        for i, seg in enumerate(out):
            cut = min(room[i], planned * weight[i] / total) if total > 0 else 0.0
            if cut <= _EPS:
                continue
            anchor = ("end" if any(abs(s.start - seg.end) < 0.01 for s in speech)
                      else "start" if any(abs(s.end - seg.start) < 0.01 for s in speech)
                      else "middle")
            out[i] = _window(seg.start, seg.end, (seg.played - cut) * seg.speed, anchor,
                             seg.speed)
            excess -= cut
    return out


def _drop_weakest(scenes: list[Segment], weights: list[float] | None) -> list[Segment]:
    """Leave out the weakest shot (highest weight); the last one on a tie or without looks."""
    drop = (len(scenes) - 1 if weights is None
            else max(range(len(scenes)), key=lambda i: (weights[i], i)))
    return scenes[:drop] + scenes[drop + 1:]


def _segment_of(word: Word, segments: list[Segment]) -> int | None:
    mid = (word.start + word.end) / 2
    for i, seg in enumerate(segments):
        if seg.start - _EPS <= mid <= seg.end + _EPS:
            return i
    return None


def _split_at_jumps(
    chunk: CaptionChunk, segments: list[Segment], bounds: Bounds, words: list[Word],
    min_s: float,
) -> list[CaptionChunk]:
    """Split a caption whose words play on both sides of a jump (a scene put between them,
    another clip, a moved hook), so no caption stays up across it."""
    parts: list[list[int]] = [[]]
    last: int | None = None
    for i in chunk.word_indices:
        at = _segment_of(words[i], segments)
        if parts[-1] and at is not None and last is not None and at != last and (
            at != last + 1 or segments[at].start < segments[last].end - _EPS
            or clip_at(bounds, segments[at].start) != clip_at(bounds, segments[last].start)
        ):
            parts.append([])
        parts[-1].append(i)
        last = at if at is not None else last
    if len(parts) == 1:
        return [chunk]
    width = max(len(line) for line in chunk.lines)
    out = []
    for n, idx in enumerate(parts):
        start = chunk.start if n == 0 else words[idx[0]].start
        end = chunk.end if n == len(parts) - 1 else words[idx[-1]].end
        own = _segment_of(words[idx[0]], segments)
        if end - start < min_s and own is not None:  # stay readable, inside its own segment
            seg = segments[own]
            end = min(max(end, start + min_s), seg.end)
            start = max(seg.start, min(start, end - min_s))
        out.append(CaptionChunk(start=start, end=end, word_indices=idx,
                                lines=wrap([words[i].text for i in idx], width)))
    return out


def with_scenes(
    result: PlanResult | None, scenes: list[Segment], bounds: Bounds, transcript: Transcript,
    pacing: PacingStyle, min_caption_s: float = 0.0, looks: dict[int, float] | None = None,
) -> PlanResult:
    """Put the scenes into a speech plan (or make a scenes-only plan when nobody speaks).

    Speech is split at clip boundaries (padding that spills into the next clip is left out),
    the hook stays first and everything else plays in source order. With `looks` (GWDG's
    0–10 per clip), weaker shots shorten more and are left out first.
    """
    words = transcript.words

    def weights(kept: list[Segment]) -> list[float] | None:
        if not looks:
            return None
        return [LOOK_TOP + 1 - looks.get(clip_at(bounds, sc.start), LOOK_TOP / 2)
                for sc in kept]

    if result is None:
        if not scenes:
            raise StageError("There is nothing to keep: no speech and no scenes.",
                             "Check the clips aren't empty.")
        warnings: list[str] = []
        total = output_duration(scenes)
        if total > pacing.max_length_s:  # down to scene_min_s: shorter scenes only flash by
            scenes = _shrink(scenes, [], total - pacing.max_length_s,
                             min(pacing.scene_min_s, pacing.scene_max_s), weights(scenes))
        while len(scenes) > 1 and output_duration(scenes) > pacing.max_length_s + _EPS:
            scenes = _drop_weakest(scenes, weights(scenes))
            warnings.append("Left out a scene to stay within the length limit.")
        if output_duration(scenes) > pacing.max_length_s + _EPS:  # one scene: trim it to fit
            scenes = _shrink(scenes, [], output_duration(scenes) - pacing.max_length_s,
                             MIN_SEGMENT_S)
        return PlanResult(EditPlan(segments=scenes, captions=[]), warnings)
    plan = result.plan
    speech = [s for s in split_at_clips(plan.segments, bounds, MIN_SEGMENT_S)
              if len(bounds) == 1 or _has_word(s, words)]
    if not scenes and speech == plan.segments:
        return result
    head = 0
    if plan.hook is not None:
        while (head < len(speech) and speech[head].start >= plan.hook.start - _EPS
               and speech[head].end <= plan.hook.end + _EPS):
            head += 1
    kept_scenes = []
    for scene in scenes:  # never show a moment twice
        if all(scene.end <= s.start + _EPS or scene.start >= s.end - _EPS for s in speech):
            kept_scenes.append(scene)
    warnings = list(result.warnings)
    total = output_duration(speech) + output_duration(kept_scenes)
    if total > pacing.max_length_s:
        kept_scenes = _shrink(kept_scenes, speech, total - pacing.max_length_s,
                              min(pacing.scene_min_s, pacing.scene_max_s), weights(kept_scenes))
        while kept_scenes and output_duration(speech) + output_duration(kept_scenes) \
                > pacing.max_length_s + _EPS:
            kept_scenes = _drop_weakest(kept_scenes, weights(kept_scenes))
            warnings.append("Left out a scene to stay within the length limit.")
    body = sorted(speech[head:] + kept_scenes, key=lambda s: s.start)
    segments = speech[:head] + body
    captions = []
    pieces = [part for chunk in plan.captions
              for part in _split_at_jumps(chunk, segments, bounds, words, min_caption_s)]
    for chunk in pieces:  # a caption ends with its speech, not across a scene
        last = words[chunk.word_indices[-1]]
        at = _segment_of(last, segments)  # by its middle: an end can spill past the clip
        end = chunk.end if at is None else min(chunk.end, segments[at].end)
        if at is not None and last.end <= segments[at].end:
            end = max(end, last.end)
        captions.append(chunk.model_copy(update={"end": max(end, chunk.start)}))
    new = plan.model_copy(update={"segments": segments, "captions": captions})
    return PlanResult(plan=new, warnings=warnings)


Beat = Literal["hook", "build", "payoff"]
ARC_ANSWER = "arc"  # llm/arc.json


@dataclass(frozen=True)
class Block:
    """A piece of the story the arc can move: the hook, a run of one clip's speech in
    order, or one scene. `key` stays the same while the length passes shorten scenes."""

    key: str
    indices: list[int]  # into plan.segments
    kind: str  # "speech" or "scene"
    clip: int
    seconds: float  # played
    text: str  # the words, for speech


def plan_blocks(plan: EditPlan, bounds: Bounds, words: list[Word], scenes: list[Segment]
                ) -> list[Block]:
    """The plan cut into blocks in its current order. A scene's key is the found scene it
    came from (scenes only shrink inside their window); speech's is its first word."""
    segs = plan.segments
    head = hook_end(plan)
    out: list[Block] = []
    group: list[int] = []

    def close(hook: bool = False) -> None:
        if not group:
            return
        first = segs[group[0]]
        clip = clip_at(bounds, first.start)
        idx = [i for i, w in enumerate(words)
               if any(segs[g].start <= (w.start + w.end) / 2 < segs[g].end for g in group)]
        if first.kind == "scene":
            n = next((k for k, sc in enumerate(scenes) if sc.start - _EPS <= first.start
                      and first.end <= sc.end + _EPS), group[0])
            key = f"scene:{n}"
        else:
            key = "speech:hook" if hook else f"speech:{clip}:{idx[0] if idx else group[0]}"
        out.append(Block(key, list(group), first.kind, clip,
                         sum(segs[g].played for g in group),
                         " ".join(words[i].text for i in idx)))
        group.clear()

    start = 0
    if head is not None:
        group.extend(range(head + 1))
        close(hook=True)
        start = head + 1
    for i in range(start, len(segs)):
        seg = segs[i]
        if group:
            last = segs[group[-1]]
            if seg.kind == "scene" or last.kind == "scene" or \
                    clip_at(bounds, seg.start) != clip_at(bounds, last.start) or \
                    seg.start < last.end - _EPS:
                close()
        group.append(i)
    close()
    return out


ARC_SYSTEM = (
    "You edit short vertical videos (Instagram Reels). Order the blocks below into a story "
    "arc for the creator's brief: hook (the first seconds: grabs attention, usually one "
    "block), build (develops it), payoff (the moment it builds to; usually the last one or "
    "two). Speech blocks keep their words; scenes are speechless shots. Use every block id "
    "exactly once. Answer only JSON: "
    '{"hook": [ids], "build": [ids], "payoff": [ids], "reason": "one sentence"}'
)


def arc_prompt(blocks: list[Block], brief: str | None, clip_notes: dict[int, str]
               ) -> tuple[str, str]:
    """System and user messages asking for the arc; blocks listed in their current order
    (the recording's, with a speech hook first)."""
    lines = [f"Creator's brief: {brief}" if brief else "No brief: make it engaging."]
    lines.append("Blocks:")
    for n, block in enumerate(blocks):
        what = (f'speech: "{block.text}"' if block.kind == "speech"
                else f"scene: {clip_notes.get(block.clip) or 'scenery'}")
        lines.append(f"[{n}] clip {block.clip + 1}, {block.seconds:.1f} s, {what}")
    return ARC_SYSTEM, "\n".join(lines)


def read_arc(answer: dict[str, Any] | None, blocks: list[Block]
             ) -> list[tuple[str, Beat]] | None:
    """The model's arc as (block key, beat) in play order; None when it isn't usable (an
    unknown or repeated id, or no hook). Blocks it leaves out join the build, in order."""
    if not answer:
        return None
    seen: set[int] = set()
    order: list[tuple[str, Beat]] = []
    beats: tuple[Beat, ...] = ("hook", "build", "payoff")
    for beat in beats:
        ids = answer.get(beat, [])
        if not isinstance(ids, list):
            return None
        for item in ids:
            if not isinstance(item, int) or isinstance(item, bool) or \
                    not 0 <= item < len(blocks) or item in seen:
                return None
            seen.add(item)
            order.append((blocks[item].key, beat))
    if not any(beat == "hook" for _, beat in order):
        return None
    missing: list[tuple[str, Beat]] = [(b.key, "build") for n, b in enumerate(blocks)
                                       if n not in seen]
    cut = next((n for n, (_, beat) in enumerate(order) if beat == "payoff"), len(order))
    return order[:cut] + missing + order[cut:]


def source_arc(blocks: list[Block]) -> list[tuple[str, Beat]]:
    """The current order: the first block is the hook, the last the payoff."""
    out: list[tuple[str, Beat]] = []
    for n, block in enumerate(blocks):
        beat: Beat = "hook" if n == 0 else "payoff" if n == len(blocks) - 1 else "build"
        out.append((block.key, beat))
    return out


def arrange(plan: EditPlan, bounds: Bounds, words: list[Word], scenes: list[Segment],
            arc: list[tuple[str, Beat]]) -> EditPlan:
    """Segments reordered by block to follow `arc`, each tagged with its beat. Blocks the
    arc doesn't know (new in a later pass) keep their place in the build. A speech hook
    that no longer plays first stops being plan.hook."""
    blocks = plan_blocks(plan, bounds, words, scenes)
    rank = {key: n for n, (key, _) in enumerate(arc)}
    beats = dict(arc)
    build_at = next((n for n, (_, b) in enumerate(arc) if b == "build"), len(arc))
    ordered = sorted(enumerate(blocks),
                     key=lambda nb: (rank.get(nb[1].key, build_at), nb[0]))
    segments: list[Segment] = []
    for _, block in ordered:
        beat = beats.get(block.key, "build")
        segments += [plan.segments[i].model_copy(update={"beat": beat})
                     for i in block.indices]
    hook = plan.hook
    if hook is not None and ordered and ordered[0][1].key != "speech:hook":
        hook = None
    return plan.model_copy(update={"segments": segments, "hook": hook})


def hook_end(plan: EditPlan) -> int | None:
    """Index of the hook's last segment (the hook plays first), or None without a hook."""
    if plan.hook is None:
        return None
    last = None
    for i, seg in enumerate(plan.segments):
        if seg.start >= plan.hook.start - _EPS and seg.end <= plan.hook.end + _EPS:
            last = i
        else:
            break
    return last


def plan_transitions(plan: EditPlan, bounds: Bounds, style: TransitionStyle,
                     min_caption_s: float = 0.0) -> list[Transition]:
    """Crossfades or dips where the Reel jumps: to another clip, and after a moved hook.
    A transition is shortened (or left out) where its overlap would cut the last caption
    before it under `min_caption_s`."""
    if style.kind == "cut" or style.duration_ms <= 0:
        return []
    segs = plan.segments
    where: set[int] = set()
    for n in piece_starts(segs, bounds)[1:]:
        if style.at_clip_changes and clip_at(bounds, segs[n].start) != clip_at(
            bounds, segs[n - 1].start
        ):
            where.add(n - 1)
    head = hook_end(plan)
    if style.after_hook and head is not None and head + 1 in piece_starts(segs, bounds):
        where.add(head)
    out: list[Transition] = []
    for i in sorted(where):
        duration = style.duration_ms / 1000
        room = _caption_room(plan, i, min_caption_s)
        if room is not None:
            duration = min(duration, room)
        if duration >= MIN_TRANSITION_S:
            out.append(Transition(after=i, kind=style.kind, duration_s=round(duration, 3)))
    return out


MIN_TRANSITION_S = 0.1  # a shorter crossfade or dip isn't worth it: plain cut


def _caption_room(plan: EditPlan, last: int, min_caption_s: float) -> float | None:
    """How much overlap the last caption before the jump after segment `last` can lose and
    still show for `min_caption_s` (None: no caption there)."""
    segs = plan.segments
    end = to_output(segs, segs[last].end - _EPS) + _EPS
    starts = [to_output(segs, c.start) for c in plan.captions
              if any(s.start - _EPS <= c.start < s.end for s in segs[: last + 1])]
    before = [t for t in starts if t < end]
    if not before:
        return None
    return max(0.0, end - max(before) - min_caption_s)


def _key_point(chunk: CaptionChunk) -> bool:
    text = " ".join(chunk.lines)
    return text.rstrip("\"'”“»)]").endswith(("!", "?")) or any(ch.isdigit() for ch in text)


def plan_emphasis(plan: EditPlan) -> list[int]:
    """Key-point captions: the hook's first caption, questions, exclamations, numbers."""
    marked = {g for g, c in enumerate(plan.captions) if _key_point(c)}
    if plan.hook is not None:
        first = [g for g, c in enumerate(plan.captions)
                 if plan.hook.start - _EPS <= c.start < plan.hook.end]
        if first:
            marked.add(min(first, key=lambda g: plan.captions[g].start))
    return sorted(marked)


def _accent_word(g: int, chunk: CaptionChunk, min_letters: int) -> Accent | None:
    """The word to highlight: the first with a digit, else the longest long-enough word."""
    best: tuple[int, int, int] | None = None  # (score, line, word)
    for li, line in enumerate(chunk.lines):
        for wi, word in enumerate(line.split(" ")):
            core = normalize(word)
            if any(ch.isdigit() for ch in core):
                score = 1000
            elif sum(ch.isalpha() for ch in core) >= min_letters:
                score = len(core)
            else:
                continue
            if best is None or score > best[0]:
                best = (score, li, wi)
    return None if best is None else Accent(chunk=g, line=best[1], word=best[2])


def plan_accents(plan: EditPlan, bounds: Bounds, style: GraphicsStyle) -> list[Accent]:
    """Highlighted words, never more than accents_per_min in any minute of the Reel and
    spread out: at least a minute / accents_per_min apart. Over the cap, the earliest are
    kept."""
    if style.accents_per_min <= 0:
        return []
    shift = overlaps(plan.segments, plan.transitions, bounds)
    candidates = []
    for g, chunk in enumerate(plan.captions):
        accent = _accent_word(g, chunk, style.accent_min_letters)
        if accent is not None:
            candidates.append((to_output(plan.segments, chunk.start, overlaps=shift), g, accent))
    gap = ACCENT_WINDOW_S / style.accents_per_min
    kept: list[tuple[float, Accent]] = []
    for t, _, accent in sorted(candidates, key=lambda c: (c[0], c[1])):
        recent = [k for k, _ in kept if t - k < ACCENT_WINDOW_S]
        if len(recent) < style.accents_per_min and (not kept or t - kept[-1][0] >= gap - 1e-9):
            kept.append((t, accent))
    return sorted((a for _, a in kept), key=lambda a: a.chunk)


def with_look(plan: EditPlan, bounds: Bounds, transitions: TransitionStyle,
              graphics: GraphicsStyle, min_caption_s: float = 0.0) -> EditPlan:
    """Add the mood's transitions, key points and caption accents to a finished plan."""
    planned = plan_transitions(plan, bounds, transitions, min_caption_s)
    plan = plan.model_copy(update={"transitions": planned})
    plan.emphasis = plan_emphasis(plan)
    plan.accents = plan_accents(plan, bounds, graphics)
    return plan


def with_word_times(plan: EditPlan, transcript: Transcript) -> EditPlan:
    """Give each caption the start time of each word it shows (for the word highlight).
    A caption whose text doesn't split into its words one to one gets none."""
    words = transcript.words
    captions = []
    for chunk in plan.captions:
        shown = " ".join(chunk.lines).split(" ")
        starts = [words[i].start for i in chunk.word_indices]
        ok = len(shown) == len(starts)
        captions.append(chunk.model_copy(update={"word_starts": starts if ok else []}))
    return plan.model_copy(update={"captions": captions})


def hold_short_captions(plan: EditPlan, transcript: Transcript, bounds: Bounds,
                        min_caption_s: float) -> EditPlan:
    """A caption cut short by the end of its piece (the Reel's last words, a jump) holds into
    the pause after it, up to `min_caption_s`, when no word, other piece or clip edge is
    there."""
    segments = list(plan.segments)
    captions = list(plan.captions)
    starts = sorted(w.start for w in transcript.words)
    for g, chunk in enumerate(captions):
        k = next((i for i, s in enumerate(segments)
                  if s.start - _EPS <= chunk.start < s.end), None)
        if k is None:
            continue
        seg = segments[k]
        later = [c for c in captions if seg.start <= c.start < seg.end and c.start > chunk.start]
        want = chunk.start + min_caption_s
        if later or seg.end >= want - _EPS:
            continue
        clip_end = bounds[clip_at(bounds, seg.start)][1]
        next_word = next((t for t in starts if t > seg.end + _EPS), clip_end)
        taken = [s.start for s in segments if s is not seg and s.start >= seg.end - _EPS]
        limit = min([clip_end, next_word, *taken])
        end = min(want, limit)
        if end > seg.end + _EPS:
            segments[k] = seg.model_copy(update={"end": end})
            captions[g] = chunk.model_copy(update={"end": max(chunk.end, end)})
    return plan.model_copy(update={"segments": segments, "captions": captions})
