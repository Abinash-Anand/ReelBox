"""B-roll from `--broll <folder>`: GWDG describes each clip or photo, the story model matches
them to the Reel's sentences, and each match is placed inside the speech it illustrates.
Design: docs/features/b-roll.md."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from reelbox import media
from reelbox.contracts import BrollShot, EditPlan, Style, Transcript
from reelbox.llm import ANSWERS_DIR, Asker, Attachment, LLMError, ask_cached
from reelbox.stages.ingest import VIDEO_SUFFIXES
from reelbox.stages.plan import split_sentences
from reelbox.timeline import output_duration, to_output

EPS = 1e-6  # float slack on lengths
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}

DESCRIBE_SYSTEM = """You describe b-roll for a short video edit. You get stills from ONE clip
(or one photo). Answer with JSON only: {"description": "<one short sentence: what it shows>"}"""

MATCH_SYSTEM = """You place b-roll in an Instagram Reel of someone talking.
You get the Reel's sentences, numbered in the order they play, and b-roll clips, numbered,
each with what it shows. Pick a clip for a sentence only when it clearly shows what that
sentence talks about. Never use sentence 0 (the viewer must see the speaker first). Use each
clip at most once and give each sentence at most one clip. No match is a fine answer.
"word" is the word of that sentence the clip illustrates, copied exactly (the clip starts there).
Answer with JSON only: {"broll": [{"sentence": <number>, "clip": <number>, "word": "<word>"}]}"""


def broll_files(folder: Path) -> list[Path]:
    """The videos and photos directly inside `folder`, in name order (hidden files left out)."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and not p.name.startswith(".")
                  and p.suffix.lower() in VIDEO_SUFFIXES | PHOTO_SUFFIXES)


def is_photo(path: Path) -> bool:
    return path.suffix.lower() in PHOTO_SUFFIXES


def describe(
    folder: Path, files: list[Path], style: Style, client: Asker | None, refresh: bool = False,
) -> tuple[list[str], list[float]]:
    """GWDG's one-line description of each file ("" when not known) and each video's length
    (photos: 0). Answers are saved as llm/broll_<n>.json. Raises LLMError."""
    descriptions, lengths = [], []
    for n, path in enumerate(files):
        length = 0.0 if is_photo(path) else media.probe(path).duration_s
        count = 1 if is_photo(path) else style.broll.stills
        times = [(i + 0.5) * length / count for i in range(count)]
        saved = (folder / ANSWERS_DIR / f"broll_{n}.json").is_file()
        answer: dict[str, Any] | None = None
        if client is not None or saved:
            stills = [Attachment("image", media.proxy_still(path, t, style.llm.frame_height,
                                                          style.color))
                      for t in times]
            user = f"{'Photo' if is_photo(path) else 'Clip'}: {path.name}"
            answer = ask_cached(client, folder, f"broll_{n}", DESCRIBE_SYSTEM, user,
                                style.llm.vision_model, stills, refresh)
        text = answer.get("description") if answer else None
        descriptions.append(text.strip()[:200] if isinstance(text, str) else "")
        lengths.append(length)
    return descriptions, lengths


def kept_sentences(plan: EditPlan, transcript: Transcript) -> list[list[int]]:
    """The plan's sentences (their kept words), in the order they play."""
    words = transcript.words
    speech = [s for s in plan.segments if s.kind == "speech"]
    out = []
    for sent in split_sentences(words):
        kept = [i for i in sent if any(s.start <= words[i].start < s.end for s in speech)]
        if kept:
            out.append(kept)
    return sorted(out, key=lambda k: to_output(plan.segments, words[k[0]].start))


def match_prompt(texts: list[str], descriptions: list[str]) -> tuple[str, str]:
    lines = ["Sentences:"] + [f"[{n}] {t}" for n, t in enumerate(texts)]
    lines += ["B-roll clips:"] + [f"[{m}] {d}" for m, d in enumerate(descriptions) if d]
    return MATCH_SYSTEM, "\n".join(lines)


Match = tuple[int, int, str]  # sentence, clip, the word it illustrates ("" = from the start)


def read_matches(answer: dict[str, Any] | None, sentences: int, clips: int) -> list[Match]:
    """Valid (sentence, clip, word) matches from the model's answer: never sentence 0, each
    sentence and each clip once."""
    pairs: list[Match] = []
    items = answer.get("broll") if answer else None
    if not isinstance(items, list):
        return pairs
    for item in items:
        if not isinstance(item, dict):
            continue
        n, m = item.get("sentence"), item.get("clip")
        if not (isinstance(n, int) and isinstance(m, int)) or isinstance(n, bool):
            continue
        word = item.get("word")
        if 0 < n < sentences and 0 <= m < clips and all(n != a and m != b for a, b, _ in pairs):
            pairs.append((n, m, word.strip() if isinstance(word, str) else ""))
    return pairs


def place(
    plan: EditPlan, transcript: Transcript, sentences: list[list[int]],
    pairs: list[Match], files: list[Path], lengths: list[float],
    descriptions: list[str], style: Style,
) -> list[BrollShot]:
    """A shot per match: from the word it illustrates (moved earlier, not before the
    sentence, when the piece ends too soon), else the sentence's first word (+ lead_s), for up
    to max_s, inside
    that word's speech segment, no longer than the clip; shorter room than min_s: none.
    Shots never overlap; at most `per_min` per minute of Reel, in the order they play."""
    words = transcript.words
    b = style.broll
    shots: list[BrollShot] = []
    for n, m, word in sorted(pairs, key=lambda p: to_output(plan.segments,
                                                             words[sentences[p[0]][0]].start)):
        first = next((words[i] for i in sentences[n] if _same(words[i].text, word)),
                     words[sentences[n][0]])
        seg = next((s for s in plan.segments
                    if s.kind == "speech" and s.start <= first.start < s.end), None)
        if seg is None:
            continue
        opening = words[sentences[n][0]]  # no earlier than the sentence, if it's in this piece
        earliest = max(seg.start, opening.start + b.lead_s if seg.start <= opening.start
                       else seg.start)
        # at the word; near a piece's end, early enough to stay min_s long
        start = max(earliest, min(first.start + b.lead_s, seg.end - b.min_s))
        end = min(start + b.max_s, seg.end)
        photo = is_photo(files[m])
        if not photo:
            end = min(end, start + lengths[m])
        if end - start < b.min_s - EPS or any(start < s.end and s.start < end for s in shots):
            continue
        clip_start = 0.0 if photo else max(0.0, (lengths[m] - (end - start)) / 2)
        shots.append(BrollShot(path=str(files[m].resolve()), start=round(start, 3),
                               end=round(end, 3), clip_start=round(clip_start, 3),
                               photo=photo, description=descriptions[m]))
    cap = max(1, int(b.per_min * output_duration(plan.segments) / 60))
    return shots[:cap]


def _same(text: str, word: str) -> bool:
    def bare(w: str) -> str:
        return "".join(c for c in w.lower() if c.isalnum())
    return bool(word) and bare(text) == bare(word)


def plan_broll(
    folder: Path, plan: EditPlan, transcript: Transcript, broll_dir: Path, style: Style,
    describer: Asker | None, matcher: Asker | None, refresh: bool = False,
) -> tuple[list[BrollShot], list[str]]:
    """B-roll shots for the plan, and warnings. Any GWDG failure: no b-roll, one warning."""
    files = broll_files(broll_dir)
    if not files:
        return [], [f"No videos or photos in the b-roll folder {broll_dir}."]
    if not plan.captions:
        return [], []
    try:
        descriptions, lengths = describe(folder, files, style, describer, refresh)
        if not any(descriptions):
            return [], ["The b-roll couldn't be described (no API key?), so none is used."]
        sentences = kept_sentences(plan, transcript)
        texts = [" ".join(transcript.words[i].text for i in s) for s in sentences]
        system, user = match_prompt(texts, descriptions)
        answer = ask_cached(matcher, folder, "broll_match", system, user, style.llm.plan_model,
                            refresh=refresh)
    except LLMError as err:
        return [], [f"Matching the b-roll failed: {err} No b-roll is used."]
    pairs = read_matches(answer, len(sentences), len(files))
    return place(plan, transcript, sentences, pairs, files, lengths, descriptions, style), []
