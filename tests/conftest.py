"""Test clips are generated with ffmpeg on first use, so no media is committed."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from reelbox.contracts import Word
from reelbox.stages.transcribe import BackendOutput

requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _make_clip(path: Path, seconds: float, audio: bool, freq: int = 440) -> Path:
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={seconds}",
    ]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-shortest"] if audio else ["-an"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="session")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    root = tmp_path_factory.mktemp("clips")
    not_video = root / "notes.mp4"
    not_video.write_text("this is text, not a video")
    return {
        "ok": _make_clip(root / "talk.mp4", 6, audio=True),
        "other": _make_clip(root / "other.mp4", 6, audio=True, freq=880),
        "silent": _make_clip(root / "silent.mp4", 6, audio=False),
        "short": _make_clip(root / "short.mp4", 2, audio=True),
        "not_video": not_video,
    }


class FakeTranscriber:
    """Stands in for Whisper: returns fixed words without loading a model."""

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
