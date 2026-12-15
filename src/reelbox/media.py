"""The only module that runs ffmpeg or ffprobe."""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from reelbox.contracts import MediaInfo, StageError

FFPROBE_TIMEOUT_S = 60


def _require(tool: str) -> str:
    path = shutil.which(tool)
    if path is None:
        raise StageError(
            f"{tool} was not found.",
            "Install ffmpeg (it includes ffprobe) and make sure it is on your PATH.",
        )
    return path


def _fps(rate: str | None) -> float:
    if not rate or rate in {"0/0", "0"}:
        return 0.0
    num, _, den = rate.partition("/")
    try:
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _rotation(stream: dict[str, Any]) -> int:
    for side in stream.get("side_data_list", []):
        if "rotation" in side:
            return int(side["rotation"]) % 360
    tag = stream.get("tags", {}).get("rotate")
    return int(tag) % 360 if tag else 0


def probe(path: Path) -> MediaInfo:
    """Describe a media file. Raises StageError if it has no readable video stream."""
    cmd = [
        _require("ffprobe"), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=FFPROBE_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise StageError(
            f"Reading {path.name} took too long.", "Check the file isn't damaged."
        ) from exc
    if result.returncode != 0:
        raise StageError(
            f"{path.name} isn't a video file ffmpeg can read.",
            "Export it again as MP4 or MOV and retry.",
        )
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise StageError(f"{path.name} has no video track.", "Use the original camera recording.")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0.0)
    return MediaInfo(
        duration_s=duration,
        width=int(video.get("width", 0)),
        height=int(video.get("height", 0)),
        fps=_fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        rotation=_rotation(video),
        video_codec=str(video.get("codec_name", "unknown")),
        has_audio=audio is not None,
        audio_codec=audio.get("codec_name") if audio else None,
        audio_sample_rate=int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
    )


SPEECH_SAMPLE_RATE = 16_000
FFMPEG_AUDIO_TIMEOUT_S = 600


def extract_audio(source: Path, target: Path, sample_rate: int = SPEECH_SAMPLE_RATE) -> Path:
    """Write the source's audio as mono 16-bit PCM WAV at `sample_rate` (what Whisper expects)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-vn", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", str(target),
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=FFMPEG_AUDIO_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"Extracting audio from {source.name} took too long.") from exc
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1:] or ["no details"]
        raise StageError(
            f"Couldn't extract audio from {source.name} ({detail[0]}).",
            "Check the file plays and has a sound track.",
        )
    return target


def load_pcm16(path: Path) -> tuple[NDArray[np.float32], int]:
    """Read a mono 16-bit WAV into float32 samples in [-1, 1] and its sample rate."""
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
            raise StageError(
                f"{path.name} isn't mono 16-bit audio.", "Re-run the transcribe stage."
            )
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, rate
