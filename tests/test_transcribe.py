import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from reelbox.config import load_style
from reelbox.contracts import StageError, Transcript, TranscriptionStyle, Word
from reelbox.stages.transcribe import (
    BackendOutput,
    FasterWhisperBackend,
    clean_words,
    transcribe,
)
from reelbox.store import load_artifact

STYLE = TranscriptionStyle(
    model="tiny", device="cpu", compute_type="int8", languages=["en", "de"], beam_size=1
)


class FakeBackend:
    name = "fake"
    model = "fake-1"

    def __init__(self, language: str = "en", words: list[Word] | None = None) -> None:
        self.language = language
        hello = Word(text="Hello", start=0.2, end=0.6, probability=0.9)
        self.words = [hello] if words is None else words
        self.seen_rate = 0

    def transcribe(self, samples: NDArray[np.float32], sample_rate: int) -> BackendOutput:
        self.seen_rate = sample_rate
        return BackendOutput(self.language, 0.97, self.words)


def test_transcribe_writes_transcript_json(clips: dict[str, Path], tmp_path: Path) -> None:
    backend = FakeBackend()
    result = transcribe(tmp_path, clips["ok"], STYLE, backend)
    assert backend.seen_rate == 16_000 and result.warnings == []
    saved = load_artifact(tmp_path, "transcript.json", Transcript)
    assert saved == result.transcript
    assert saved.words[0].text == "Hello" and saved.backend == "fake"
    assert saved.duration_s == pytest.approx(6.0, abs=0.1)
    assert (tmp_path / "audio.wav").is_file()


def test_no_speech_is_a_plain_error(clips: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(StageError, match="No speech found"):
        transcribe(tmp_path, clips["ok"], STYLE, FakeBackend(words=[]))
    assert not (tmp_path / "transcript.json").exists()


def test_unexpected_language_warns(clips: dict[str, Path], tmp_path: Path) -> None:
    result = transcribe(tmp_path, clips["ok"], STYLE, FakeBackend(language="fr"))
    assert len(result.warnings) == 1 and "'fr'" in result.warnings[0]


def test_clean_words_fixes_whisper_quirks() -> None:
    words = clean_words([
        (" Hi", 0.1, 0.3, 0.9),
        ("  ", 0.3, 0.4, 0.5),  # empty -> dropped
        (" there", 0.05, 0.02, 1.2),  # starts before previous, ends before start, prob > 1
    ])
    assert [w.text for w in words] == ["Hi", "there"]
    assert (words[1].start, words[1].end, words[1].probability) == (0.1, 0.1, 1.0)


def test_backend_rejects_wrong_sample_rate() -> None:
    with pytest.raises(StageError, match="16000"):
        FasterWhisperBackend(STYLE).transcribe(np.zeros(10, dtype=np.float32), 44_100)


def _speech(tmp_path: Path, lang: str, text: str) -> Path:
    if shutil.which("espeak-ng") is None:
        pytest.skip("espeak-ng not installed")
    wav = tmp_path / f"{lang}.wav"
    subprocess.run(["espeak-ng", "-v", lang, "-s", "150", "-w", str(wav), text], check=True)
    return wav


@pytest.mark.slow
@pytest.mark.parametrize(
    ("lang", "text"),
    [
        ("en", "Here is the thing. Most people edit videos for hours. You do not have to."),
        ("de", "Das Wichtigste zuerst. Niemand will stundenlang Videos schneiden."),
    ],
)
def test_real_whisper_gives_word_times(tmp_path: Path, lang: str, text: str) -> None:
    pytest.importorskip("faster_whisper")
    wav = _speech(tmp_path, lang, text)
    style = load_style().transcription.model_copy(update={"model": "tiny", "device": "cpu"})
    try:
        result = transcribe(tmp_path / "job", wav, style, FasterWhisperBackend(style))
    except StageError as err:
        if "Couldn't load the Whisper model" in str(err):
            pytest.skip(f"model download unavailable: {err}")
        raise
    t = result.transcript
    assert t.language == lang and len(t.words) >= 6
    assert all(b.start >= a.start for a, b in zip(t.words, t.words[1:], strict=False))
    assert t.words[-1].end <= t.duration_s + 0.5
