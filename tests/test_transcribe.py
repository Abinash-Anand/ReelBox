import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from conftest import FakeTranscriber
from reelbox.config import load_style
from reelbox.contracts import StageError, Transcript, TranscriptionStyle, Word
from reelbox.stages.transcribe import (
    FasterWhisperBackend,
    clean_words,
    merge_echoes,
    transcribe,
)
from reelbox.store import load_artifact

STYLE = TranscriptionStyle(
    model="tiny", device="cpu", compute_type="int8", languages=["en", "de"], beam_size=1,
    echo_max_probability=0.5, echo_max_gap_ms=50,
)


def test_transcribe_writes_transcript_json(clips: dict[str, Path], tmp_path: Path) -> None:
    backend = FakeTranscriber()
    result = transcribe(tmp_path, clips["ok"], STYLE, backend)
    assert backend.seen_rate == 16_000 and result.warnings == []
    saved = load_artifact(tmp_path, "transcript.json", Transcript)
    assert saved == result.transcript
    assert saved.words[0].text == "Hello" and saved.backend == "fake"
    assert saved.duration_s == pytest.approx(6.0, abs=0.1)
    assert (tmp_path / "audio.wav").is_file()


def test_no_speech_is_a_warning_not_an_error(clips: dict[str, Path], tmp_path: Path) -> None:
    result = transcribe(tmp_path, clips["ok"], STYLE, FakeTranscriber(words=[]))
    assert result.transcript.words == []
    assert result.warnings == ["No speech found, so the Reel is made from the picture only."]


def test_joined_clips_give_one_audio_track_of_their_total_length(
    clips: dict[str, Path], tmp_path: Path
) -> None:
    backend = FakeTranscriber()
    joined = [(clips["ok"], 6.0, True), (clips["silent"], 6.0, False), (clips["short"], 2.0, True)]
    result = transcribe(tmp_path, joined, STYLE, backend)
    assert result.transcript.duration_s == pytest.approx(14.0, abs=0.01)


def test_unexpected_language_warns(clips: dict[str, Path], tmp_path: Path) -> None:
    result = transcribe(tmp_path, clips["ok"], STYLE, FakeTranscriber(language="fr"))
    assert len(result.warnings) == 1 and "'fr'" in result.warnings[0]


def test_clean_words_fixes_whisper_quirks() -> None:
    words = clean_words([
        (" Hi", 0.1, 0.3, 0.9),
        ("  ", 0.3, 0.4, 0.5),  # empty -> dropped
        (" there", 0.05, 0.02, 1.2),  # starts before previous, ends before start, prob > 1
    ])
    assert [w.text for w in words] == ["Hi", "there"]
    assert (words[1].start, words[1].end, words[1].probability) == (0.1, 0.1, 1.0)


def _w(text: str, start: float, end: float, prob: float = 0.9) -> Word:
    return Word(text=text, start=start, end=end, probability=prob)


def test_echo_is_merged_into_the_word_it_repeats() -> None:
    # Seen with Whisper small: "No textbook." then a phantom "book." holding the real "book" audio.
    words = [_w("No", 54.32, 54.54), _w("textbook.", 54.54, 54.92),
             _w("book.", 54.92, 55.2, 0.24), _w("After", 55.66, 55.98)]
    merged = merge_echoes(words, STYLE)
    assert [w.text for w in merged] == ["No", "textbook.", "After"]
    assert (merged[1].start, merged[1].end) == (54.54, 55.2)


def test_echo_takes_its_punctuation_when_the_word_has_none() -> None:
    merged = merge_echoes([_w("Totolisten", 1.0, 1.4), _w("Listen.", 1.4, 1.7, 0.3)], STYLE)
    assert [(w.text, w.end) for w in merged] == [("Totolisten.", 1.7)]


@pytest.mark.parametrize("second", [
    _w("Fine", 1.0, 1.3, 0.2),  # the whole word again is a real repeat
    _w("book", 1.0, 1.3, 0.9),  # confident
    _w("book", 1.2, 1.5, 0.2),  # a pause before it
    _w("k", 1.0, 1.1, 0.2),  # too short to tell
])
def test_real_words_are_not_merged(second: Word) -> None:
    first = _w("fine" if second.text == "Fine" else "textbook", 0.6, 1.0)
    assert len(merge_echoes([first, second], STYLE)) == 2


def test_transcribe_merges_echoes(clips: dict[str, Path], tmp_path: Path) -> None:
    words = [_w("No", 0.1, 0.3), _w("textbook.", 0.3, 0.6), _w("book.", 0.6, 0.8, 0.2)]
    result = transcribe(tmp_path, clips["ok"], STYLE, FakeTranscriber(words=words))
    assert [w.text for w in result.transcript.words] == ["No", "textbook."]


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


def test_backend_passes_voice_detection_to_whisper() -> None:
    """Real wind made Whisper invent words ("Thanks for watching!"); voice detection stops it."""
    seen: dict[str, object] = {}

    class FakeModel:
        def transcribe(self, samples: object, **kwargs: object) -> tuple[list[object], object]:
            seen.update(kwargs)
            info = type("Info", (), {"language": "en", "language_probability": 0.9})()
            return [], info

    style = load_style().transcription
    assert style.vad
    backend = FasterWhisperBackend(style)
    backend._model = FakeModel()
    out = backend.transcribe(np.zeros(16000, dtype=np.float32), 16000)
    assert out.words == []
    assert seen["vad_filter"] is True
    assert seen["vad_parameters"] == {"min_silence_duration_ms": style.vad_min_silence_ms}


def test_word_edges_are_trimmed_to_the_sound_never_grown() -> None:
    from reelbox.config import load_style
    from reelbox.contracts import Word
    from reelbox.stages.transcribe import tighten_words

    style = load_style().transcription
    rate = 16_000
    t = np.arange(3 * rate) / rate
    tone = 0.3 * np.sin(2 * np.pi * 220 * t)
    hiss = 0.0005 * np.random.default_rng(0).standard_normal(len(t))  # room tone, -55 dB
    samples = np.where((t >= 1.0) & (t < 1.5), tone, hiss).astype(np.float32)
    words = [Word(text="long", start=0.8, end=1.9, probability=0.9),  # runs into silence
             Word(text="tiny", start=2.2, end=2.3, probability=0.9)]  # all silence: kept
    out = tighten_words(words, samples, rate, style)
    assert out[0].start == pytest.approx(1.0, abs=0.011)
    assert out[0].end == pytest.approx(1.5, abs=0.011)
    assert (out[1].start, out[1].end) == (2.2, 2.3)  # never below trim_min_word_ms
    off = style.model_copy(update={"trim_below_db": 0})
    assert tighten_words(words, samples, rate, off) == words


def test_whisper_falls_back_to_the_cpu_when_cuda_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    from reelbox.stages import transcribe as tr

    devices: list[str] = []

    class FakeModel:
        def __init__(self, name: str, device: str, compute_type: str) -> None:
            devices.append(f"{device}/{compute_type}")
            self.device = device

        def transcribe(self, samples: object, **kwargs: object) -> tuple[list[object], object]:
            if self.device == "cuda":
                raise RuntimeError("Library cudnn_ops64_9.dll is not found")
            return [], types.SimpleNamespace(language="en", language_probability=0.99)

    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=FakeModel))
    style = load_style().transcription.model_copy(update={"device": "cuda"})
    backend = tr.FasterWhisperBackend(style)
    out = backend.transcribe(np.zeros(16000, dtype=np.float32), 16000)
    assert out.words == [] and backend.device == "cpu"
    assert devices == [f"cuda/{style.gpu_compute_type}", f"cpu/{style.compute_type}"]
    assert backend.fell_back is not None and "cudnn" in backend.fell_back
    assert tr.resolve_device("cpu") == "cpu"
