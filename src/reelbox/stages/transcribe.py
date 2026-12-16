"""Stage 2: speech to words with start and end times (jobs/<id>/transcript.json)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from reelbox import media
from reelbox.contracts import StageError, Transcript, TranscriptionStyle, Word
from reelbox.store import save_artifact

AUDIO_FILE = "audio.wav"
TRANSCRIPT_FILE = "transcript.json"


@dataclass
class BackendOutput:
    language: str
    language_probability: float
    words: list[Word]


class Transcriber(Protocol):
    name: str
    model: str

    def transcribe(self, samples: NDArray[np.float32], sample_rate: int) -> BackendOutput: ...


@dataclass
class TranscribeResult:
    transcript: Transcript
    warnings: list[str] = field(default_factory=list)


def clean_words(raw: list[tuple[str, float, float, float]]) -> list[Word]:
    """Strip text, drop empty words, keep times in order and inside each word's bounds."""
    words: list[Word] = []
    for text, start, end, prob in raw:
        text = text.strip()
        if not text:
            continue
        start = max(start, words[-1].start if words else 0.0, 0.0)
        end = max(end, start)
        words.append(Word(text=text, start=start, end=end, probability=min(max(prob, 0.0), 1.0)))
    return words


def _letters(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _trailing_punctuation(text: str) -> str:
    return text[len(text.rstrip(".,!?;:…")):]


def merge_echoes(words: list[Word], style: TranscriptionStyle) -> list[Word]:
    """Merge Whisper echoes into the word they repeat.

    Whisper sometimes ends a word early and adds its tail again as a separate,
    low-confidence word ("textbook." 54.54-54.92 then "book." 54.92-55.20). Cutting
    the echo would cut the real word short, so it joins the word before it. A whole
    word said twice ("fine fine") is real speech and stays.
    """
    out: list[Word] = []
    for word in words:
        prev = out[-1] if out else None
        tail, whole = _letters(word.text), _letters(prev.text) if prev else ""
        if (
            prev is not None
            and len(tail) >= 2
            and len(whole) > len(tail)
            and whole.endswith(tail)
            and word.probability <= style.echo_max_probability
            and word.start - prev.end <= style.echo_max_gap_ms / 1000
        ):
            text = prev.text
            if not _trailing_punctuation(text):
                text += _trailing_punctuation(word.text)
            out[-1] = prev.model_copy(update={"text": text, "end": max(prev.end, word.end)})
            continue
        out.append(word)
    return out


FRAME_S = 0.01  # loudness frames for tighten_words


def tighten_words(
    words: list[Word], samples: NDArray[np.float32], rate: int, style: TranscriptionStyle
) -> list[Word]:
    """Trim silence off word edges. Whisper (medium most) lets words run on into the pause
    after them, which hides the pause from the cutter. A 10 ms frame is silence when it is
    less than `trim_floor_margin_db` above the room's noise floor (10th percentile frame),
    and in any case at least `trim_below_db` under the speech level (95th percentile).
    Words only shrink, never below `trim_min_word_ms`."""
    if style.trim_below_db <= 0 or not words or len(samples) == 0:
        return words
    hop = max(1, int(rate * FRAME_S))
    frames = len(samples) // hop
    if frames == 0:
        return words
    power = (samples[: frames * hop].reshape(frames, hop).astype(np.float64) ** 2).mean(axis=1)
    level = 10 * np.log10(power + 1e-12)
    speech, floor = np.percentile(level, 95), np.percentile(level, 10)
    loud = level >= min(floor + style.trim_floor_margin_db, speech - style.trim_below_db)
    keep = max(1, round(style.trim_min_word_ms / 1000 / FRAME_S))  # frames
    out = []
    for w in words:
        a, b = int(w.start / FRAME_S), min(frames, int(np.ceil(w.end / FRAME_S)))
        if b - a <= keep or not loud[a:b].any():  # short, or no sound to snap to: as is
            out.append(w)
            continue
        while not loud[a] and b - a > keep:
            a += 1
        while not loud[b - 1] and b - a > keep:
            b -= 1
        start, end = max(w.start, a * FRAME_S), min(w.end, b * FRAME_S)
        out.append(w.model_copy(update={"start": start, "end": end}))
    return out


def transcribe(
    job_dir: Path, source: Path | list[tuple[Path, float, bool]], style: TranscriptionStyle,
    backend: Transcriber,
) -> TranscribeResult:
    """Transcribe one recording, or clips joined as (path, length, has audio): word times are
    then on the joined timeline. No speech is not an error: scenery clips have none."""
    clips = source if isinstance(source, list) else None
    if clips is None:
        assert isinstance(source, Path)
        wav = media.extract_audio(source, job_dir / AUDIO_FILE)
    else:
        wav = media.extract_joined_audio(clips, job_dir / AUDIO_FILE)
    samples, rate = media.load_pcm16(wav)
    out = backend.transcribe(samples, rate)
    transcript = Transcript(
        language=out.language,
        language_probability=out.language_probability,
        duration_s=len(samples) / rate,
        backend=backend.name,
        model=backend.model,
        words=tighten_words(merge_echoes(out.words, style), samples, rate, style),
    )
    warnings = []
    fell_back = getattr(backend, "fell_back", None)
    if isinstance(fell_back, str):
        warnings.append(fell_back)
    if not transcript.words:
        warnings.append("No speech found, so the Reel is made from the picture only.")
    elif transcript.language not in style.languages:
        allowed = ", ".join(style.languages)
        warnings.append(
            f"Detected language '{transcript.language}', not one of yours ({allowed}). "
            "Captions may be wrong; check the transcript."
        )
    save_artifact(job_dir, TRANSCRIPT_FILE, transcript)
    return TranscribeResult(transcript=transcript, warnings=warnings)


def resolve_device(device: str) -> str:
    """"auto": CUDA when CTranslate2 sees an NVIDIA GPU, else the CPU."""
    if device != "auto":
        return device
    try:
        import ctranslate2  # type: ignore[import-untyped]

        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:  # no CUDA runtime at all
        return "cpu"


class FasterWhisperBackend:
    """Local Whisper via faster-whisper. The model downloads once, on first use."""

    name = "faster-whisper"

    def __init__(self, style: TranscriptionStyle) -> None:
        self.model = style.model
        self._style = style
        self._model: Any = None
        self.device = resolve_device(style.device)
        self.fell_back: str | None = None  # why the GPU wasn't used, after a fallback

    def _load(self) -> Any:
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as err:
                raise StageError(
                    "faster-whisper isn't installed.", 'Run: pip install -e ".[dev]"'
                ) from err
            try:
                compute = (self._style.gpu_compute_type if self.device == "cuda"
                           else self._style.compute_type)
                self._model = WhisperModel(self.model, device=self.device, compute_type=compute)
            except Exception as err:  # download or model errors come in many types
                if self.device == "cuda":
                    return self._to_cpu(err)
                raise StageError(
                    f"Couldn't load the Whisper model '{self.model}' ({err}).",
                    "Check your internet connection for the first download, "
                    "or pick another model in config/style.yaml.",
                ) from err
        return self._model

    def _to_cpu(self, err: Exception) -> Any:
        """The GPU failed (often missing CUDA/cuDNN libraries): carry on on the CPU."""
        self.fell_back = f"Whisper couldn't use the GPU ({str(err)[:120]}), so it ran on the CPU."
        self.device, self._model = "cpu", None
        return self._load()

    def transcribe(self, samples: NDArray[np.float32], sample_rate: int) -> BackendOutput:
        if sample_rate != media.SPEECH_SAMPLE_RATE:
            raise StageError(f"Audio is {sample_rate} Hz; Whisper needs 16000 Hz.")
        try:
            return self._transcribe(samples)
        except StageError:
            raise
        except Exception as err:  # CUDA errors show up while the segments are read
            if self.device != "cuda":
                raise
            self._to_cpu(err)
            return self._transcribe(samples)

    def _transcribe(self, samples: NDArray[np.float32]) -> BackendOutput:
        language = self._style.languages[0] if len(self._style.languages) == 1 else None
        segments, info = self._load().transcribe(
            samples,
            language=language,
            beam_size=self._style.beam_size,
            word_timestamps=True,
            condition_on_previous_text=False,
            vad_filter=self._style.vad,
            vad_parameters={"min_silence_duration_ms": self._style.vad_min_silence_ms},
        )
        raw = [
            (w.word, float(w.start), float(w.end), float(w.probability))
            for seg in segments
            for w in (seg.words or [])
        ]
        return BackendOutput(
            language=info.language,
            language_probability=float(info.language_probability),
            words=clean_words(raw),
        )
