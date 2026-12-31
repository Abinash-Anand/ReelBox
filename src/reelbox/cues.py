"""Motion-graphic cues for the edit (EditPlan.cues): zoom punches, keyword pops, stat cards,
b-roll cuts and speed ramps, anchored to words or scene starts (joined source seconds).

Shared by the plan stage (which plans them) and the frame stage (which turns zoom punches
into crop zooms). Rules pick the words; GWDG may pick them instead (validated here)."""

from __future__ import annotations

import math
import re
from typing import Any

from reelbox.contracts import (
    CaptionChunk,
    Cue,
    CueStyle,
    EditPlan,
    MotionStyle,
    Transcript,
    Word,
    Zoom,
)
from reelbox.timeline import output_duration, to_output

SENTENCE_END = (".", "!", "?", "…")
CUES_ANSWER = "cues"  # llm/cues.json

# Words never popped on their own (EN/DE): they carry no meaning out of the sentence.
STOPWORDS = frozenset("""
a an and are as at be because been but by can could did do does for from had has have how
i if in into is it its just like me more most my no not of on or our out so some than that
the their them then there these they this those to too up very was we were what when where
which who why will with would you your about after again also always because before being
really something things think know going actually there's that's it's i'm don't can't
der die das und ist ich du er sie es wir ihr ein eine einen einem einer nicht mit von zu
den dem des auf für aus bei nach wie was wenn aber oder auch noch schon sehr hier dann
""".split())

NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
    "hundred": "100", "thousand": "1000", "million": "1M", "billion": "1B",
    "eins": "1", "zwei": "2", "drei": "3", "vier": "4", "fünf": "5", "sechs": "6",
    "sieben": "7", "acht": "8", "neun": "9", "zehn": "10", "zwanzig": "20",
    "hundert": "100", "tausend": "1000",
}
UNITS = frozenset("""
second seconds minute minutes hour hours day days week weeks month months year years
percent % times people euros euro dollars dollar km kilometres kilometers miles kg steps
sekunden minuten stunden tage tag wochen monate jahre jahr prozent mal leute menschen
""".split())
_NUMBER = re.compile(r"^\d+([.,]\d+)?(%|k|m)?$", re.IGNORECASE)


def _bare(text: str) -> str:
    return text.strip(".,!?;:…\"'“”»«()[]").lower()


def _number(text: str) -> str | None:
    """The word as a number for a card ("30", "50%", "3"), or None."""
    bare = _bare(text)
    if _NUMBER.match(bare):
        return bare.upper() if bare[-1:] in "km" and not bare.isdigit() else bare
    return NUMBER_WORDS.get(bare)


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


def zooms_of(plan: EditPlan, motion: MotionStyle) -> list[Zoom]:
    """The crop's punch-ins: the plan's zoom_punch cues, or for a plan made before cues
    existed (cues None), the zooms planned from its captions."""
    if plan.cues is None:
        return plan_zooms(plan, motion)
    return [Zoom(start=c.start, end=c.end, scale=c.scale, ramp_s=c.ramp_s)
            for c in plan.cues if c.kind == "zoom_punch"]


def kept_words(plan: EditPlan, transcript: Transcript) -> list[int]:
    """Indices of the words the Reel plays (inside a segment, not dropped), in play order."""
    dropped = set(plan.dropped_words)
    words = transcript.words
    out: list[int] = []
    for seg in plan.segments:
        out += [i for i, w in enumerate(words) if i not in dropped
                and seg.start <= (w.start + w.end) / 2 < seg.end]
    return out


def _segment_end(plan: EditPlan, t: float) -> float:
    return next((s.end for s in plan.segments if s.start - 1e-6 <= t < s.end), t)


def _strong(word: Word) -> int:
    """How well a word stands alone on screen: numbers first, then long non-filler words."""
    bare = _bare(word.text)
    if _number(word.text):
        return 100
    if bare in STOPWORDS or len(bare) < 4:
        return 0
    return len(bare)


def rule_pops(plan: EditPlan, transcript: Transcript, style: CueStyle) -> list[int]:
    """One strong word per key-point caption, spaced, at most pops_per_min."""
    if style.pops_per_min <= 0:
        return []
    words = transcript.words
    kept = set(kept_words(plan, transcript))
    picks: list[int] = []
    for g in sorted(plan.emphasis):
        if g >= len(plan.captions):
            continue
        options = [i for i in plan.captions[g].word_indices if i in kept]
        best = max(options, key=lambda i: (_strong(words[i]), -i), default=None)
        if best is not None and _strong(words[best]) > 0:
            picks.append(best)
    return picks


def rule_cards(plan: EditPlan, transcript: Transcript) -> list[tuple[int, str]]:
    """Spoken numbers with a unit after them ("30 seconds" -> "30 SECONDS"): (word, text)."""
    words = transcript.words
    order = kept_words(plan, transcript)
    cards: list[tuple[int, str]] = []
    for n, i in enumerate(order):
        number = _number(words[i].text)
        if number is None:
            continue
        unit = _bare(words[order[n + 1]].text) if n + 1 < len(order) else ""
        if number.endswith("%"):
            cards.append((i, number))
        elif unit in UNITS:
            cards.append((i, f"{number} {unit}".upper().replace(" PERCENT", "%")))
    return cards


CUES_SYSTEM = (
    "You add motion graphics to a short vertical video. From the spoken words below (each "
    "with its number in brackets), pick: pops = up to {pops} single words worth showing big "
    "on screen for a second (the punchline of a key point, a striking noun, a number); "
    "cards = up to {cards} facts with a number worth a small card, each with the card's text "
    "(at most {chars} characters, e.g. \"30 SECONDS\", \"3X FASTER\"). Pick nothing rather "
    "than something weak. Answer only JSON: "
    '{{"pops": [word numbers], "cards": [{{"word": word number, "text": "..."}}]}}'
)
CARD_CHARS = 24


def cue_prompt(plan: EditPlan, transcript: Transcript, style: CueStyle, minutes: float
               ) -> tuple[str, str]:
    words = transcript.words
    kept = kept_words(plan, transcript)
    lines = []
    for chunk in plan.captions:
        shown = [f"[{i}]{words[i].text}" for i in chunk.word_indices if i in set(kept)]
        if shown:
            lines.append(" ".join(shown))
    system = CUES_SYSTEM.format(pops=pop_limit(style, minutes), cards=style.cards_max,
                                chars=CARD_CHARS)
    return system, "\n".join(lines)


def read_cue_answer(answer: dict[str, Any] | None, plan: EditPlan, transcript: Transcript,
                    ) -> tuple[list[int], list[tuple[int, str]]] | None:
    """GWDG's pops and cards, kept words only; None when the answer isn't usable."""
    if not answer or not isinstance(answer.get("pops", []), list) or \
            not isinstance(answer.get("cards", []), list):
        return None
    kept = set(kept_words(plan, transcript))
    pops = [i for i in answer.get("pops", [])
            if isinstance(i, int) and not isinstance(i, bool) and i in kept]
    cards: list[tuple[int, str]] = []
    for card in answer.get("cards", []):
        if not isinstance(card, dict):
            continue
        i, text = card.get("word"), card.get("text")
        if isinstance(i, int) and not isinstance(i, bool) and i in kept and \
                isinstance(text, str) and 0 < len(text.strip()) <= CARD_CHARS:
            cards.append((i, " ".join(text.split()).upper()))
    return pops, cards


def pop_limit(style: CueStyle, minutes: float) -> int:
    return max(1, math.ceil(style.pops_per_min * minutes - 1e-9)) if style.pops_per_min > 0 else 0


def _spaced(cues: list[Cue], plan: EditPlan, gap_s: float, limit: int) -> list[Cue]:
    """In play order, each at least gap_s output seconds after the last, at most `limit`."""
    out: list[Cue] = []
    last = -1e9
    for cue in sorted(cues, key=lambda c: to_output(plan.segments, c.start)):
        at = to_output(plan.segments, cue.start)
        if at - last >= gap_s and len(out) < limit:
            out.append(cue)
            last = at
    return out


def plan_cues(plan: EditPlan, transcript: Transcript, motion: MotionStyle, style: CueStyle,
              picks: tuple[list[int], list[tuple[int, str]]] | None = None) -> list[Cue]:
    """Every cue for the plan. `picks` (GWDG's pops and cards) replace the rules' words."""
    if not style.enabled:
        return [Cue(kind="zoom_punch", start=z.start, end=z.end, scale=z.scale,
                    ramp_s=z.ramp_s) for z in plan_zooms(plan, motion)]
    words = transcript.words
    minutes = output_duration(plan.segments) / 60
    cues = [Cue(kind="zoom_punch", start=z.start, end=z.end, scale=z.scale, ramp_s=z.ramp_s)
            for z in plan_zooms(plan, motion)]
    pop_words, card_words = picks if picks is not None else (
        rule_pops(plan, transcript, style), rule_cards(plan, transcript))
    pops = []
    for i in pop_words:
        start = words[i].start
        end = min(start + style.pop_s, _segment_end(plan, start))
        if end > start:
            pops.append(Cue(kind="keyword_pop", start=start, end=end, word=i,
                            text=_number(words[i].text)
                            or words[i].text.strip(".,!?;:…\"'“”»«()[]")))
    cues += _spaced(pops, plan, style.pop_gap_s, pop_limit(style, minutes))
    cards = []
    for i, text in card_words:
        start = words[i].start
        end = min(start + style.card_s, _segment_end(plan, start))
        if end > start:
            cards.append(Cue(kind="stat_card", start=start, end=end, word=i, text=text))
    cues += _spaced(cards, plan, style.card_s, style.cards_max)
    cues += [Cue(kind="broll_cut", start=b.start, end=b.end, text=b.description[:60])
             for b in plan.broll]
    cues += [Cue(kind="speed_ramp", start=s.start, end=min(s.end, s.start + style.ramp_s),
                 speed=s.speed, ramp_s=min(style.ramp_s, s.duration))
             for s in plan.segments if s.kind == "scene" and s.speed < 1]
    return sorted(cues, key=lambda c: (c.start, c.kind))
