from pathlib import Path

import pytest

from reelbox import media
from reelbox.contracts import StageError


def test_probe_reads_video_and_audio(clips: dict[str, Path]) -> None:
    info = media.probe(clips["ok"])
    assert (info.width, info.height) == (320, 180)
    assert info.fps == pytest.approx(30.0)
    assert info.duration_s == pytest.approx(6.0, abs=0.2)
    assert info.has_audio and info.audio_codec == "aac"


def test_probe_reports_missing_audio(clips: dict[str, Path]) -> None:
    assert media.probe(clips["silent"]).has_audio is False


def test_probe_rejects_non_video(clips: dict[str, Path]) -> None:
    with pytest.raises(StageError, match="isn't a video file"):
        media.probe(clips["not_video"])


def test_fps_parses_fractions() -> None:
    assert media._fps("30000/1001") == pytest.approx(29.97, abs=0.01)
    assert media._fps("0/0") == 0.0
    assert media._fps(None) == 0.0


def test_extract_audio_makes_16k_mono_samples(clips: dict[str, Path], tmp_path: Path) -> None:
    wav = media.extract_audio(clips["ok"], tmp_path / "a" / "audio.wav")
    samples, rate = media.load_pcm16(wav)
    assert rate == 16_000
    assert len(samples) / rate == pytest.approx(6.0, abs=0.1)
    assert samples.dtype.name == "float32" and float(abs(samples).max()) <= 1.0


def test_extract_audio_reports_failure(clips: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(StageError, match="Couldn't extract audio"):
        media.extract_audio(clips["silent"], tmp_path / "audio.wav")
