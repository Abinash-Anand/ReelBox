"""Proofreading: GWDG fixes misheard words (names, terms) in the transcript.

One word is replaced by one word, so every word keeps its time and cuts stay between words.
The model sees the numbered words, the creator's word list and, as a second opinion, what
GWDG's own Whisper heard. A fix is kept only when the new word is on the word list, or the
second recognizer heard that word too and it looks like the word it replaces: two sources
must agree, so the model can't rewrite what was said.

Before that, a sentence Whisper was unsure of that the second recognizer didn't hear is left
out: crowd and wind noise that Whisper turned into words.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

from reelbox.contracts import ProofreadStyle, Transcript, Word
from reelbox.llm import Asker, LLMError, Transcriber, ask_cached, transcribe_cached

ANSWER_NAME = "proofread"
SECOND_OPINION_NAME = "second_opinion"
_EDGE = re.compile(r"^(\W*)(.*?)(\W*)$", re.DOTALL)

SYSTEM = """You fix speech-recognition mistakes in a transcript of a short video.
You get the creator's word list (names and terms spelled right), what a second speech
recognizer heard, and the transcript as numbered words.
Fix only words that were clearly misheard or misspelled: names, places, brands, technical
terms, numbers. Never change grammar, style, word order or meaning. Never add, remove,
merge or split words: one word is replaced by one word. If nothing is wrong, fix nothing.
Answer with JSON only: {"fixes": [{"i": <word number>, "text": "<the right word>"}]}"""


@dataclass
class ProofreadResult:
    transcript: Transcript
    warnings: list[str]


def load_word_list(style: ProofreadStyle, base_dir: str) -> list[str]:
    """Names and terms, one per line (# starts a comment); none when there is no file."""
    if not style.word_list:
        return []
    path = Path(base_dir) / style.word_list
    if not path.is_file():
        return []
    terms = []
    for line in path.read_text(encoding="utf-8").splitlines():
        term = line.split("#", 1)[0].strip()
        if term:
            terms.append(term)
    return terms


def prompt(transcript: Transcript, terms: list[str], second: str | None) -> str:
    lines = [f"Language: {transcript.language}",
             "Word list: " + (", ".join(terms) if terms else "(none)")]
    if second:
        lines.append(f"Second recognizer heard: {second.strip()}")
    lines.append("Words: " + " ".join(f"{i}:{w.text}" for i, w in enumerate(transcript.words)))
    return "\n".join(lines)


def _core(text: str) -> tuple[str, str, str]:
    match = _EDGE.match(text)
    assert match is not None
    return match.group(1), match.group(2), match.group(3)


def _key(word: str) -> str:
    return _core(word.replace("’", "'"))[1].casefold()


def heard_words(text: str | None) -> set[str]:
    return {_key(w) for w in (text or "").split()} - {""}


def _sentences(words: list[Word]) -> list[list[int]]:
    """Word indices per sentence: a sentence ends at a word ending in . ! or ?."""
    out: list[list[int]] = [[]]
    for i, word in enumerate(words):
        out[-1].append(i)
        if word.text.rstrip("\"')”").endswith((".", "!", "?")):
            out.append([])
    return [s for s in out if s]


def drop_unheard(words: list[Word], heard: set[str], max_probability: float,
                 max_share: float) -> tuple[list[Word], list[str]]:
    """The words without sentences that look like noise turned into words: Whisper was unsure
    (mean probability under max_probability) and the second opinion heard under max_share of
    them. Also the left-out sentences, as text. max_probability 0 = keep everything."""
    if max_probability <= 0:
        return words, []
    kept: list[Word] = []
    left_out: list[str] = []
    for sentence in _sentences(words):
        part = [words[i] for i in sentence]
        mean = sum(w.probability for w in part) / len(part)
        share = sum(_key(w.text) in heard for w in part) / len(part)
        if mean < max_probability and share < max_share:
            left_out.append(" ".join(w.text for w in part))
        else:
            kept.extend(part)
    return kept, left_out


def accept(old: str, new: str, terms: list[str], heard: set[str],
           min_similarity: float) -> str | None:
    """The word to store (keeping the old word's punctuation), or None to refuse the fix."""
    new = new.strip()
    if not new or any(ch.isspace() for ch in new):
        return None  # one word for one word
    lead, old_core, trail = _core(old)
    _, new_core, new_trail = _core(new)
    if not new_core or new_core == old_core:
        return None
    on_list = new_core.casefold() in {t.casefold() for t in terms}
    alike = difflib.SequenceMatcher(None, old_core.casefold(), new_core.casefold()).ratio()
    if not on_list and (new_core.casefold() not in heard or alike < min_similarity):
        return None
    return lead + new_core + (new_trail or trail)


def proofread(
    folder: Path, transcript: Transcript, style: ProofreadStyle, base_dir: str,
    client: Asker | None, model: str, audio: bytes | None = None,
    transcriber: Transcriber | None = None, refresh: bool = False,
) -> ProofreadResult:
    """The transcript with fixed words (and `fixes` listing them). Any failure keeps the
    transcript as it is, with a warning."""
    if not style.enabled or not transcript.words:
        return ProofreadResult(transcript, [])
    terms = load_word_list(style, base_dir)
    warnings: list[str] = []
    second = None
    if style.second_opinion and audio is not None and transcript.duration_s <= style.max_audio_s:
        try:
            second = transcribe_cached(transcriber, folder, SECOND_OPINION_NAME, audio,
                                       style.transcription_model, refresh)
        except LLMError as err:
            warnings.append(f"No second opinion for the captions: {err}")
    if second is not None:
        kept, unheard = drop_unheard(list(transcript.words), heard_words(second),
                                     style.unheard_max_probability, style.unheard_max_share)
        if unheard:
            transcript = transcript.model_copy(update={"words": kept, "unheard": unheard})
            warnings.append("Left out words only Whisper heard, likely noise: "
                            + " / ".join(f'"{s}"' for s in unheard))
            if not kept:
                return ProofreadResult(transcript, warnings)
    try:
        answer = ask_cached(client, folder, ANSWER_NAME, SYSTEM,
                            prompt(transcript, terms, second), model, refresh=refresh)
    except LLMError as err:
        return ProofreadResult(transcript, [*warnings, f"Captions not proofread: {err}"])
    if answer is None:
        return ProofreadResult(transcript, warnings)
    fixes = answer.get("fixes")
    if not isinstance(fixes, list):
        return ProofreadResult(transcript, [*warnings, "The proofreading answer had no fixes."])
    words = list(transcript.words)
    heard = heard_words(second)
    done: list[str] = []
    for fix in fixes:
        if not isinstance(fix, dict):
            continue
        i, text = fix.get("i"), fix.get("text")
        if not isinstance(i, int) or not isinstance(text, str) or not 0 <= i < len(words):
            continue
        new = accept(words[i].text, text, terms, heard, style.min_similarity)
        if new is None:
            continue
        done.append(f"{words[i].text} -> {new}")
        words[i] = words[i].model_copy(update={"text": new})
    fixed = transcript.model_copy(update={"words": words, "fixes": done})
    return ProofreadResult(fixed, warnings)
