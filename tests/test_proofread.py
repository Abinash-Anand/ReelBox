from pathlib import Path
from typing import Any

from reelbox.contracts import ProofreadStyle, Transcript, Word
from reelbox.llm import LLMError
from reelbox.proofread import accept, load_word_list, proofread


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


def test_failure_keeps_the_transcript(tmp_path: Path) -> None:
    t = _t("Hello", "there.")
    model = FakeModel(LLMError("The model API did not answer."))
    out = proofread(tmp_path, t, STYLE, str(tmp_path), model, "m", None, None)
    assert out.transcript == t and "not proofread" in out.warnings[0]
    off = proofread(tmp_path, t, STYLE.model_copy(update={"enabled": False}), "", model, "m")
    assert off.transcript == t and off.warnings == []
