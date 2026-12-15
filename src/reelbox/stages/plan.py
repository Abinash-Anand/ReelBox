"""Stage 3: decide what to keep (pauses, fillers, length) and how captions are grouped.

`plan_edit` uses rules only. `plan_story` applies an LLM's StoryPick: the hook sentences
go first, then the kept sentences in source order. Writes edit_plan.json.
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
    StoryPick,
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


PICK_FILE = "llm_pick.json"
LONG_SENTENCE_WORDS = 40

STORY_SYSTEM = """You edit talking-head recordings into short vertical videos (Instagram Reels).
You get the transcript split into numbered sentences, each with its length in seconds.
Choose:
- "hook": 1 or 2 consecutive sentences that grab attention in the first seconds: a bold
  claim, a surprising fact, a question or a strong result. They are moved to the very start.
- "keep": the sentences that tell the clearest, strongest story after the hook, in their
  given order. Leave out false starts, repeats, tangents and small talk. Do not list the
  hook sentences again.
Hook plus kept sentences must add up to at most {max_s:.0f} seconds.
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
    transcript: Transcript, sentences: list[list[int]], pacing: PacingStyle
) -> tuple[str, str]:
    """System and user messages asking for a StoryPick. Only transcript text is sent."""
    fillers = set(find_fillers(transcript, pacing))
    words = transcript.words
    lines = [f"Language: {transcript.language}", "Sentences:"]
    for n, sent in enumerate(sentences):
        text = " ".join(words[i].text for i in sent if i not in fillers) or "(filler only)"
        length = words[sent[-1]].end - words[sent[0]].start
        lines.append(f"[{n}] ({length:.1f} s) {text}")
    return STORY_SYSTEM.format(max_s=pacing.max_length_s), "\n".join(lines)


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
    while True:
        hook_cut, story_segments = _separate(hook_segments, segments_for(keep_ids))
        total = output_duration(hook_cut) + output_duration(story_segments)
        if total <= pacing.max_length_s or not keep_ids:
            hook_segments = hook_cut
            break
        dropped_story.insert(0, keep_ids.pop())
    if dropped_story:
        warnings.append(
            f"The model's pick was over the {pacing.max_length_s:.0f} s limit; "
            f"left out its last {len(dropped_story)} sentence(s)."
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
