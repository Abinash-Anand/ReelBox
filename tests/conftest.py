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


@pytest.fixture(autouse=True)
def ffmpeg_compositor(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fast tests render with ffmpeg whatever style.yaml says (no Node, no browser); tests
    marked remotion or compositor use the style's choice."""
    if request.node.get_closest_marker("remotion") or request.node.get_closest_marker(
            "compositor"):
        return
    from reelbox.stages import render

    monkeypatch.setattr(render, "chosen_compositor", lambda style: "ffmpeg")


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


@pytest.fixture(scope="session")
def speech_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """~9 s of English speech (espeak-ng, or a tone if it isn't installed) over 1280x720 video."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    root = tmp_path_factory.mktemp("speech")
    wav = root / "speech.wav"
    if shutil.which("espeak-ng"):
        subprocess.run(
            ["espeak-ng", "-v", "en", "-s", "150", "-a", "60", "-w", str(wav),
             "Here is the thing. Most people edit for hours. You do not have to. "
             "Record, hand it over, and get a clean vertical video back."],
            check=True,
        )
    else:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                        "sine=duration=9", str(wav)], check=True)
    out = root / "speech.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-i", str(wav),
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(out)],
        check=True,
    )
    return out


@pytest.fixture(scope="session")
def full_range_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """3 s full-range clip (yuvj420p, tagged pc) like a Pixel's: black left, white right."""
    path = tmp_path_factory.mktemp("range") / "full_range.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=black:size=320x360:rate=30:duration=3",
         "-f", "lavfi", "-i", "color=c=white:size=320x360:rate=30:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=330:duration=3",
         "-filter_complex", "[0:v][1:v]hstack,scale=out_range=pc,format=yuvj420p[v]",
         "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-color_range", "pc",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def sdr_and_pq(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """The same 6 s test pattern as SDR bt709 and as 10-bit HDR10/PQ (white at 203 nits,
    BT.2408's reference level, as phones record it)."""
    folder = tmp_path_factory.mktemp("hdr")
    clips = []
    for name, vf, tags in [
        ("sdr.mp4", "format=yuv420p", ["-pix_fmt", "yuv420p"]),
        ("pq.mp4", "zscale=tin=bt709:pin=bt709:min=bt709:rin=tv:t=smpte2084:p=bt2020"
                   ":m=bt2020nc:r=tv:npl=203,format=yuv420p10le",
         ["-profile:v", "high10", "-color_trc", "smpte2084", "-color_primaries", "bt2020",
          "-colorspace", "bt2020nc", "-color_range", "tv"]),
    ]:
        path = folder / name
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=6",
             "-f", "lavfi", "-i", "sine=frequency=330:duration=6", "-vf", vf,
             "-c:v", "libx264", *tags, "-c:a", "aac", "-shortest", str(path)],
            check=True,
        )
        clips.append(path)
    return clips[0], clips[1]


@pytest.fixture(scope="session")
def shaky_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """4 s of a still test pattern seen through a wobbling 640x360 window: a shaky hand."""
    path = tmp_path_factory.mktemp("shaky") / "shaky.mp4"
    wobble = ("crop=640:360:x='80+8*sin(n*1.3)+5*sin(n*2.9)'"
              ":y='45+5*sin(n*1.7)+3*cos(n*3.1)'")
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=800x450:rate=30:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=500:duration=4",
         "-vf", f"trim=end_frame=1,loop=loop=-1:size=1,setpts=N/30/TB,{wobble},format=yuv420p",
         "-t", "4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def red_then_blue(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """6 s clip: red for 3 s, then blue for 3 s, with a tone. To check segment order."""
    path = tmp_path_factory.mktemp("order") / "red_blue.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=red:size=640x360:rate=30:duration=3",
         "-f", "lavfi", "-i", "color=c=blue:size=640x360:rate=30:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=330:duration=6",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
         "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def fast_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """4 s at 60 fps (a moving test pattern, new every frame), with a tone: slow motion."""
    path = tmp_path_factory.mktemp("fast") / "fast.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=330:duration=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path
