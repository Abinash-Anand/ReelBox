"""Stage 3: decide what to keep (pauses, fillers, length) and how captions are grouped.

Rules only for now; M5 adds hook and story selection by an LLM. Writes edit_plan.json.
"""

from __future__ import annotations

import string
from dataclasses import dataclass, field

from reelbox.contracts import (
    CaptionChunk,
    CaptionStyle,
    EditPlan,
    PacingStyle,
    Segment,
    StageError,
    Transcript,
    Word,
)
from reelbox.timeline import output_duration, to_output

PLAN_FILE = "edit_plan.json"
SENTENCE_END = (".", "!", "?", "…")
MIN_SEGMENT_S = 0.05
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
