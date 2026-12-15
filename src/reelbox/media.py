"""The only module that runs ffmpeg or ffprobe."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import wave
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from reelbox.contracts import EncodeStyle, MediaInfo, RenderStyle, StageError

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
        video_duration_s=_seconds(video.get("duration")),
        audio_duration_s=_seconds(audio.get("duration")) if audio else None,
    )


def _seconds(value: object) -> float | None:
    try:
        return float(value) if value is not None else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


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


FFMPEG_RENDER_TIMEOUT_S = 3 * 3600


@dataclass(frozen=True)
class LoudnessStats:
    integrated: float
    true_peak: float
    lra: float
    threshold: float
    offset: float


def _ffmpeg_major() -> int:
    out = subprocess.run(
        [_require("ffmpeg"), "-hide_banner", "-version"],
        capture_output=True, text=True, check=False,
    ).stdout
    match = re.search(r"ffmpeg version n?(\d+)", out)
    return int(match.group(1)) if match else 6


def _graph_args(script: Path) -> list[str]:
    """Pass a filter graph from a file (no command-line length limit)."""
    return ["-/filter_complex", str(script)] if _ffmpeg_major() >= 7 else [
        "-filter_complex_script", str(script)
    ]


def _run_ffmpeg(cmd: list[str], what: str, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=FFMPEG_RENDER_TIMEOUT_S,
            check=False, cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"{what} took longer than 3 hours and was stopped.") from exc
    if result.returncode != 0:
        tail = " | ".join(result.stderr.strip().splitlines()[-3:]) or "no details"
        raise StageError(f"{what} failed: {tail}", "See the job folder; retry with rerun.")
    return result.stderr


def _parse_loudnorm(stderr: str) -> LoudnessStats:
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr)
    if not blocks:
        raise StageError("Couldn't measure loudness.", "The audio may be silent or damaged.")
    data = json.loads(blocks[-1])

    def num(key: str) -> float:
        value = float(data[key])
        return value if value == value and abs(value) != float("inf") else -70.0

    return LoudnessStats(
        integrated=num("input_i"), true_peak=num("input_tp"), lra=max(num("input_lra"), 0.0),
        threshold=num("input_thresh"), offset=num("target_offset"),
    )


def _audio_chain(segments: list[tuple[float, float]], fade_s: float) -> str:
    """Cut the audio into segments with tiny fades and join them: label [ac]."""
    n = len(segments)
    if n > 1:
        parts = [f"[0:a]asplit={n}" + "".join(f"[as{i}]" for i in range(n))]
    else:
        parts = ["[0:a]anull[as0]"]
    for i, (start, end) in enumerate(segments):
        fade = min(fade_s, (end - start) / 4)
        out_start = max(end - start - fade, 0)
        # afade reads d=0 as "unset" and fades over 44100 samples instead: leave it out.
        fades = (
            f",afade=t=in:st=0:d={fade:.4f},afade=t=out:st={out_start:.6f}:d={fade:.4f}"
            if fade >= 0.0001 else ""
        )
        parts.append(
            f"[as{i}]atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo{fades}[a{i}]"
        )
    parts.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[ac]")
    return ";\n".join(parts)


def measure_loudness(
    source: Path, workdir: Path, segments: list[tuple[float, float]] | None = None,
    target_i: float = -14.0, target_tp: float = -1.0, target_lra: float = 11.0,
    fade_s: float = 0.0,
) -> LoudnessStats:
    """Loudness of the cut audio (or the whole file when segments is None). Pass the render's
    `fade_s` so the measured audio is exactly the audio that gets levelled."""
    if segments:
        chain = _audio_chain(segments, fade_s) + ";\n[ac]"
    else:
        chain = "[0:a]"
    graph = chain + f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json[out]"
    script = workdir / "loudness.filter"
    script.write_text(graph, encoding="utf-8")
    stderr = _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(source), *_graph_args(script),
         "-map", "[out]", "-f", "null", "-"],
        "Measuring loudness",
    )
    return _parse_loudnorm(stderr)


def _loudnorm(
    source: Path, workdir: Path, segments: list[tuple[float, float]], render: RenderStyle,
    true_peak_db: float, two_pass: bool,
) -> str:
    """The loudnorm filter for the cut audio; two passes measure first, for an exact level."""
    norm = f"loudnorm=I={render.loudness_lufs}:TP={true_peak_db}:LRA={render.loudness_range}"
    if two_pass:
        stats = measure_loudness(
            source, workdir, segments, render.loudness_lufs, true_peak_db, render.loudness_range,
            fade_s=render.fade_ms / 1000,
        )
        norm += (
            f":measured_I={stats.integrated}:measured_TP={stats.true_peak}"
            f":measured_LRA={stats.lra}:measured_thresh={stats.threshold}"
            f":offset={stats.offset}:linear=true"
        )
    return norm


def replace_audio(
    *,
    source: Path,
    reel: Path,
    workdir: Path,
    segments: list[tuple[float, float]],
    render: RenderStyle,
    true_peak_db: float,
    audio_bitrate: str,
) -> Path:
    """Re-level and re-encode only the Reel's audio (from the source), copying its video."""
    norm = _loudnorm(source, workdir, segments, render, true_peak_db, two_pass=True)
    graph = _audio_chain(segments, render.fade_ms / 1000) + f";\n[ac]{norm},aresample=48000[aout]"
    script = workdir / "audio.filter"
    script.write_text(graph, encoding="utf-8")
    partial = reel.with_name(reel.stem + ".partial" + reel.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", str(source.resolve()),
         "-i", str(reel.resolve()), *_graph_args(script.resolve()),
         "-map", "1:v", "-map", "[aout]", "-c:v", "copy",
         "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000",
         "-movflags", "+faststart", "-shortest", str(partial.resolve())],
        "Re-encoding the audio",
    )
    os.replace(partial, reel)
    return reel


def frame_rate(fps: float) -> str:
    """ffmpeg's spelling of a frame rate: 30, 60000/1001 for 59.94, else 3 decimals."""
    if abs(fps - round(fps)) < 0.001:
        return str(round(fps))
    ntsc = fps * 1.001
    if abs(ntsc - round(ntsc)) < 0.01:
        return f"{round(ntsc) * 1000}/1001"
    return f"{fps:.3f}"


def _in_order_runs(segments: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """Split segments (in output order) into runs that go forward in the source."""
    runs: list[list[tuple[float, float]]] = []
    for seg in segments:
        if runs and seg[0] >= runs[-1][-1][1] - 1e-6:
            runs[-1].append(seg)
        else:
            runs.append([seg])
    return runs


def render_reel(
    *,
    source: Path,
    target: Path,
    workdir: Path,
    segments: list[tuple[float, float]],
    crop: tuple[int, int, int, int],
    captions_file: str,
    fonts_dir: str,
    crop_commands_file: str | None = None,
    zoom_expr: str | None = None,
    zoom_anchor_y: float = 0.5,
    encode: EncodeStyle,
    fps: float,
    render: RenderStyle,
    two_pass_loudness: bool,
) -> Path:
    """Cut, crop, scale, caption and loudness-level `source` into a vertical H.264/AAC file.

    Runs ffmpeg in `workdir`, so `captions_file` and `fonts_dir` are relative to it.
    Segments are in output order. `select` keeps frames in source order, so each run that
    goes forward in the source reads its own copy of the input, and the runs are joined.
    """
    rate = frame_rate(fps)
    half = 0.5 / fps
    runs = _in_order_runs(segments)
    cuts = []
    for r, run in enumerate(runs):
        select = "+".join(f"between(t,{s - half:.6f},{e - half:.6f})" for s, e in run)
        cuts.append(f"[{r}:v]fps={rate},select='{select}',setpts=N/(({rate})*TB)")
    if len(runs) == 1:
        video_in = cuts[0] + ","
    else:
        video_in = "".join(f"{c}[vr{r}];\n" for r, c in enumerate(cuts)) + "".join(
            f"[vr{r}]" for r in range(len(runs))
        ) + f"concat=n={len(runs)}:v=1:a=0,"
    inputs: list[str] = []
    for r, run in enumerate(runs):  # stop decoding soon after the last frame each input needs
        last = max(e for _, e in (segments if r == 0 else run))
        inputs += ["-t", f"{last + 1.0:.3f}", "-i", str(source.resolve())]
    x, y, w, h = crop
    norm = _loudnorm(source, workdir, segments, render, render.true_peak_db, two_pass_loudness)
    graph = ";\n".join([
        video_in
        + (f"sendcmd=f={crop_commands_file}," if crop_commands_file else "")
        + f"crop@fr=w={w}:h={h}:x={x}:y={y},"
        + (
            f"zoompan=z='{zoom_expr}':x='(iw-iw/zoom)/2':y='{zoom_anchor_y:.4f}*(ih-ih/zoom)'"
            f":d=1:s={w}x{h}:fps={rate},"
            if zoom_expr else ""
        )
        + f"scale={encode.width}:{encode.height}:flags={encode.scale_flags},setsar=1,"
        f"ass=filename={captions_file}:fontsdir={fonts_dir},format=yuv420p[vout]",
        _audio_chain(segments, render.fade_ms / 1000),
        f"[ac]{norm},aresample=48000[aout]",
    ])
    script = workdir / "render.filter"
    script.write_text(graph, encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.stem + ".partial" + target.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", *inputs,
         *_graph_args(script.resolve()), "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", encode.preset, "-crf", str(encode.crf),
         "-profile:v", "high", "-r", rate,
         "-c:a", "aac", "-b:a", render.audio_bitrate, "-ar", "48000",
         "-movflags", "+faststart", "-shortest", str(partial.resolve())],
        "Rendering the video",
        cwd=workdir,
    )
    os.replace(partial, target)
    return target


def sample_frames(
    source: Path, fps: float, width: int, height: int
) -> Iterator[tuple[float, NDArray[np.uint8]]]:
    """Yield (source seconds, BGR frame of width x height) at `fps`, rotation applied."""
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-vf", f"fps={fps},scale={width}:{height}", "-an",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    size = width * height * 3
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        index = 0
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 3)
            yield index / fps, frame
            index += 1
        proc.stdout.close()
        stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        if proc.wait() != 0 and index == 0:
            raise StageError(f"Couldn't read frames from {source.name}: {stderr.strip()[-200:]}")


_MOMENTARY = re.compile(r"\bt:\s*([0-9.]+)\s+TARGET:.*?\bM:\s*(-?[0-9.]+|-?inf)")


def momentary_loudness(path: Path) -> list[tuple[float, float]]:
    """(seconds, momentary loudness in LUFS over the 400 ms before it), every 100 ms."""
    cmd = [_require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path),
           "-vn", "-af", "ebur128", "-f", "null", "-"]
    stderr = _run_ffmpeg(cmd, "Loudness timeline")
    points = []
    for match in _MOMENTARY.finditer(stderr):
        value = float(match.group(2))
        points.append((float(match.group(1)), value if value > -200 else -200.0))
    return points


def grab_frame(path: Path, t: float, width: int, height: int) -> NDArray[np.uint8]:
    """One RGB frame of the video at `t` seconds, scaled to width x height."""
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
        "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:{height}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"Reading a frame of {path.name} timed out.") from exc
    size = width * height * 3
    if result.returncode != 0 or len(result.stdout) < size:
        detail = result.stderr.decode(errors="replace").strip()[-200:] or "no frame there"
        raise StageError(f"Couldn't read the frame at {t:.2f} s of {path.name}: {detail}")
    return np.frombuffer(result.stdout[:size], dtype=np.uint8).reshape(height, width, 3)
