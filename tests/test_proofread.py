from pathlib import Path
from typing import Any

from reelbox.contracts import ProofreadStyle, Transcript, Word
from reelbox.llm import LLMError
from reelbox.proofread import accept, drop_unheard, heard_words, load_word_list, proofread


def _t(*texts: str) -> Transcript:
    words = [Word(text=t, start=i * 0.5, end=i * 0.5 + 0.3, probability=0.9)
             for i, t in enumerate(texts)]
    return Transcript(language="en", language_probability=1, duration_s=5, backend="x",
                      model="x", words=words)


class FakeModel:
    def __init__(self, answer: dict[str, Any] | Exception, heard: str = "") -> None:
        self.answer, self.heard = answer, heard
        self.users: list[str] = []

    def chat_json(self, system: str, user: str, model: str | None = None,
                  attachments: object = ()) -> dict[str, Any]:
        self.users.append(user)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def transcribe_text(self, audio: bytes, model: str) -> str:
        return self.heard


STYLE = ProofreadStyle(enabled=True, word_list="words.txt")


def test_accept_keeps_punctuation_and_refuses_rewrites() -> None:
    heard = {"stuttgart", "furious"}
    assert accept("codecs,", "Codex", ["Codex"], set(), 0.4) == "Codex,"
    assert accept("Stutgart.", "Stuttgart", [], heard, 0.4) == "Stuttgart."
    assert accept("Stutgart.", "Stuttgart", [], set(), 0.4) is None  # one source only
    assert accept("walker", "smart watch", [], heard, 0.4) is None  # two words for one
    assert accept("happy", "furious", [], heard, 0.4) is None  # heard, but not alike
    assert accept("same", "same", [], heard, 0.4) is None


def test_word_list_reads_terms_and_skips_comments(tmp_path: Path) -> None:
    (tmp_path / "words.txt").write_text("# names\nStuttgart\n\nCodex  # the tool\n")
    assert load_word_list(STYLE, str(tmp_path)) == ["Stuttgart", "Codex"]
    assert load_word_list(STYLE, str(tmp_path / "none")) == []


def test_fixes_keep_times_and_are_listed(tmp_path: Path) -> None:
    (tmp_path / "words.txt").write_text("Codex\n")
    t = _t("We", "used", "codecs", "today.")
    model = FakeModel({"fixes": [{"i": 2, "text": "Codex"}, {"i": 1, "text": "abused"},
                                 {"i": 9, "text": "x"}, {"i": 0, "text": "Two words"}]},
                      heard="We used Codex today.")
    out = proofread(tmp_path, t, STYLE, str(tmp_path), model, "m", b"wav", model)
    assert [w.text for w in out.transcript.words] == ["We", "used", "Codex", "today."]
    assert [w.start for w in out.transcript.words] == [w.start for w in t.words]
    assert out.transcript.fixes == ["codecs -> Codex"]  # "abused": nobody else heard it
    assert "Second recognizer heard: We used Codex today." in model.users[0]
    assert "Word list: Codex" in model.users[0]
    again = proofread(tmp_path, t, STYLE, str(tmp_path), None, "m", b"wav", None)
    assert again.transcript.fixes == out.transcript.fixes  # saved answers reused


def _sure(*pairs: tuple[str, float]) -> list[Word]:
    return [Word(text=t, start=i * 0.5, end=i * 0.5 + 0.3, probability=p)
            for i, (t, p) in enumerate(pairs)]


# Whisper on a crowded Christmas market (real job): no one said this; GWDG heard "Hi. Nice!"
NOISE = (("I", 0.23), ("don't", 0.97), ("want", 0.36), ("to", 0.39), ("live", 0.2),
         ("their", 0.25), ("lives", 0.94), ("but", 0.45), ("I", 0.08), ("stand", 0.4),
         ("here", 0.95), ("for", 0.87), ("them.", 0.58))


def test_noise_sentences_are_left_out_and_speech_kept() -> None:
    words = _sure(("Hello", 0.5), ("everyone!", 0.4), *NOISE, ("Nice", 0.3), ("lights.", 0.5))
    heard = heard_words("Hi. Hi. Hello everyone! Nice lights.")
    kept, out = drop_unheard(words, heard, 0.6, 0.25)
    assert [w.text for w in kept] == ["Hello", "everyone!", "Nice", "lights."]  # unsure, but heard
    assert out == ["I don't want to live their lives but I stand here for them."]
    sure = _sure(("We", 0.9), ("met", 0.95), ("today.", 0.9))  # sure: kept, heard or not
    assert drop_unheard(sure, set(), 0.6, 0.25) == (sure, [])
    assert drop_unheard(words, set(), 0.0, 0.25) == (words, [])  # 0 = off
    assert heard_words("Don’t") == {"don't"}


def test_proofread_leaves_out_noise_before_asking(tmp_path: Path) -> None:
    style = STYLE.model_copy(update={"unheard_max_probability": 0.6})
    t = _t("We", "used", "codecs", "today.")
    noisy = t.model_copy(update={"words": t.words + _sure(*NOISE)[1:]})
    noisy = noisy.model_copy(update={"words": [
        w.model_copy(update={"start": w.start + 3, "end": w.end + 3}) if i >= 4 else w
        for i, w in enumerate(noisy.words)]})
    model = FakeModel({"fixes": []}, heard="We used Codex today. Hi. Nice!")
    out = proofread(tmp_path, noisy, style, str(tmp_path), model, "m", b"wav", model)
    assert [w.text for w in out.transcript.words] == ["We", "used", "codecs", "today."]
    assert out.transcript.unheard == ["don't want to live their lives but I stand here for them."]
    assert "likely noise" in out.warnings[0] and "here for them." not in model.users[0]
    only_noise = _t("x").model_copy(update={"words": _sure(*NOISE)})
    model = FakeModel({"fixes": []}, heard="Hi. Hi. Nice!")
    out = proofread(tmp_path / "b", only_noise, style, str(tmp_path), model, "m", b"wav", model)
    assert out.transcript.words == [] and model.users == []  # nothing left to proofread


def test_failure_keeps_the_transcript(tmp_path: Path) -> None:
    t = _t("Hello", "there.")
    model = FakeModel(LLMError("The model API did not answer."))
    out = proofread(tmp_path, t, STYLE, str(tmp_path), model, "m", None, None)
    assert out.transcript == t and "not proofread" in out.warnings[0]
    off = proofread(tmp_path, t, STYLE.model_copy(update={"enabled": False}), "", model, "m")
    assert off.transcript == t and off.warnings == []
