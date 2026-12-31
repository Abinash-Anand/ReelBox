"""The only module that runs ffmpeg or ffprobe."""

from __future__ import annotations

import functools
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

from reelbox.contracts import (
    ColorStyle,
    CropBox,
    EncodeStyle,
    GradeStyle,
    MediaInfo,
    RenderStyle,
    StabilizeStyle,
    StageError,
    VoiceStyle,
)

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
        pix_fmt=_tag(video, "pix_fmt"),
        color_range=_tag(video, "color_range"),
        color_space=_tag(video, "color_space"),
        color_transfer=_tag(video, "color_transfer"),
        color_primaries=_tag(video, "color_primaries"),
        bit_depth=_bit_depth(video),
    )


def tonemap_filter(hdr: str, color: ColorStyle | None) -> str:
    """Filters taking an HDR (PQ/HLG) picture to bt709 SDR in limited range, yuv420p; "" for
    SDR clips or tonemap none. Linear light, primaries to bt709, the curve, then bt709 again."""
    if hdr == "none" or color is None or color.tonemap == "none":
        return ""
    return (f"zscale=t=linear:npl={color.npl:g},format=gbrpf32le,zscale=p=bt709,"
            f"tonemap=tonemap={color.tonemap}:desat={color.desat:g},"
            f"zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def source_tonemap(path: Path, color: ColorStyle | None) -> str:
    """tonemap_filter for a file, probing its transfer once (cached by path and mtime)."""
    if color is None or color.tonemap == "none":
        return ""
    return tonemap_filter(_hdr_of(str(path), path.stat().st_mtime), color)


@functools.lru_cache(maxsize=64)
def _hdr_of(path: str, mtime: float) -> str:
    return probe(Path(path)).hdr


def _tag(stream: dict[str, Any], key: str) -> str | None:
    value = stream.get(key)
    return str(value) if value not in (None, "", "unknown") else None


def _bit_depth(stream: dict[str, Any]) -> int | None:
    """Bits per sample: the stream's own figure, else read from the pixel format (p10le: 10)."""
    raw = stream.get("bits_per_raw_sample")
    if isinstance(raw, (int, str)) and str(raw).isdigit():
        return int(raw)
    match = re.search(r"p(\d{2})(le|be)$", str(stream.get("pix_fmt", "")))
    if match:
        return int(match.group(1))
    return 8 if stream.get("pix_fmt") else None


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


def extract_joined_audio(
    clips: list[tuple[Path, float, bool]], target: Path, sample_rate: int = SPEECH_SAMPLE_RATE
) -> Path:
    """Mono 16-bit WAV of the clips one after another: (path, length in s, has audio).
    Each clip fills exactly its length; a clip without sound adds silence."""
    if len(clips) == 1 and clips[0][2]:
        return extract_audio(clips[0][0], target, sample_rate)
    target.parent.mkdir(parents=True, exist_ok=True)
    inputs: list[str] = []
    parts = []
    for k, (path, length, has_audio) in enumerate(clips):
        inputs += ["-i", str(path)]
        src = f"[{k}:a]" if has_audio else f"anullsrc=r={sample_rate}:cl=mono,"
        parts.append(
            f"{src}aresample={sample_rate},aformat=sample_fmts=s16:channel_layouts=mono,"
            f"apad=whole_dur={length:.6f},atrim=end={length:.6f},asetpts=PTS-STARTPTS[j{k}]"
        )
    graph = ";".join(parts) + ";" + "".join(f"[j{k}]" for k in range(len(clips))) \
        + f"concat=n={len(clips)}:v=0:a=1[out]"
    script = target.with_suffix(".filter")
    script.write_text(graph, encoding="utf-8")
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *inputs,
         *_graph_args(script), "-map", "[out]", "-ac", "1", "-ar", str(sample_rate),
         "-c:a", "pcm_s16le", str(target)],
        "Joining the clips' audio",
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


# EBU R128's absolute gate: integrated loudness of pure silence reads as this.
ABSOLUTE_GATE_LUFS = -70.0


def is_silent(stats: LoudnessStats) -> bool:
    return not stats.integrated > ABSOLUTE_GATE_LUFS + 0.5  # also catches -inf and nan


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


@dataclass(frozen=True)
class Cut:
    """A piece of audio in output order: `path` from `start` to `end` (seconds in that file).
    `path` None is silence of the same length (a clip without sound)."""

    path: Path | None
    start: float
    end: float
    overlap: float = 0.0  # seconds this cut crossfades with the one before it
    gain_db: float = 0.0  # level matching between pieces, before the Reel is levelled
    speed: float = 1.0  # below 1: slowed with the picture (atempo keeps the pitch)


def _audio_inputs(cuts: list[Cut], first_index: int) -> tuple[list[str], list[int | None]]:
    """ffmpeg input arguments for the files the cuts read, and each cut's input index."""
    order: list[Path] = []
    for cut in cuts:
        if cut.path is not None and cut.path not in order:
            order.append(cut.path)
    args: list[str] = []
    for path in order:  # stop decoding soon after the last moment each file needs
        last = max(c.end for c in cuts if c.path == path)
        args += ["-t", f"{last + 1.0:.3f}", "-i", str(path.resolve())]
    index = [None if c.path is None else first_index + order.index(c.path) for c in cuts]
    return args, index


def voice_filter(voice: VoiceStyle | None) -> str:
    """The voice cleanup chain ("" when off): rumble out, noise down, sibilance tamed,
    dynamics evened, presence lifted. Runs on the joined audio, before levelling."""
    if voice is None or not voice.enabled:
        return ""
    steps = []
    if voice.highpass_hz > 0:
        steps.append(f"highpass=f={voice.highpass_hz:g}:poles=2")
    if voice.denoise_db > 0:
        steps.append(f"afftdn=nr={voice.denoise_db:g}:nf={voice.denoise_floor_db:g}:tn=1")
    if voice.deess > 0:
        steps.append(f"deesser=i={voice.deess:g}")
    if voice.compress_ratio > 1:
        threshold = 10 ** (voice.compress_threshold_db / 20)
        steps.append(f"acompressor=threshold={threshold:.5f}:ratio={voice.compress_ratio:g}"
                     ":attack=10:release=150")
    if voice.presence_db != 0:
        steps.append(f"equalizer=f=3000:t=o:w=1.2:g={voice.presence_db:g}")
    return ",".join(steps)


NEUTRAL_KELVIN = 6500  # colortemperature leaves the picture as shot here


def filter_path(path: Path) -> str:
    """A file path as a filter option value: quoted, drive colon escaped (C\\:/...)."""
    return "'" + path.as_posix().replace("'", "'\\''").replace(":", "\\:") + "'"


def grade_filter(grade: GradeStyle | None) -> str:
    """The colour grade chain ("" when off): a LUT (mixed by lut_strength) or tone, colour and
    warmth; then sharpness, vignette and grain. A LUT file that is missing falls back to eq
    (the render stage warns). Uses labels gr_*: one grade per filter graph."""
    if grade is None or not grade.enabled:
        return ""
    steps = []
    lut = Path(grade.lut) if grade.lut else None
    if lut is not None and lut.is_file():
        if grade.lut_strength > 0:
            look = f"lut3d=file={filter_path(lut)}:interp=tetrahedral"
            steps.append(look if grade.lut_strength >= 1 else (
                f"split[gr_a][gr_b];[gr_b]{look}[gr_l];"
                f"[gr_l][gr_a]blend=all_mode=normal:all_opacity={grade.lut_strength:g}"))
    else:
        steps += tone_steps(grade)
    if grade.sharpen > 0:
        steps.append(f"unsharp=5:5:{grade.sharpen:g}:5:5:0")
    if grade.vignette > 0:
        steps.append(f"vignette=angle={grade.vignette:g}")
    if grade.grain > 0:
        steps.append(f"noise=c0s={grade.grain:g}:c0f=t")  # luma only, new every frame
    return ",".join(steps)


def tone_steps(grade: GradeStyle) -> list[str]:
    """The part of the grade a LUT replaces: eq (contrast, brightness, saturation, gamma) and
    colour temperature."""
    steps = []
    if (grade.contrast, grade.saturation, grade.brightness, grade.gamma) != (1, 1, 0, 1):
        steps.append(f"eq=contrast={grade.contrast:g}:brightness={grade.brightness:g}"
                     f":saturation={grade.saturation:g}:gamma={grade.gamma:g}")
    if grade.temperature != NEUTRAL_KELVIN:
        steps.append(f"colortemperature=temperature={grade.temperature:g}:pl=1")
    return steps


def bake_grade_lut(grade: GradeStyle, target: Path, size: int) -> None:
    """Write a size^3 .cube that does what tone_steps(grade) does to a bt709 picture: every
    lattice colour goes through the same bt709 limited-range conversion as a Reel's pixels."""
    levels = np.linspace(0, 65535, size).round().astype(np.uint16)
    b, g, r = np.meshgrid(levels, levels, levels, indexing="ij")  # red changes fastest
    lattice = np.stack([r, g, b], axis=-1).reshape(size, size * size, 3)
    tone = ",".join(tone_steps(grade)) or "null"
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", f"{size * size}x{size}", "-i", "-",
        "-vf", f"scale=out_color_matrix=bt709:out_range=tv,format=yuv444p,{tone},"
               "scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=rgb48le",
        "-f", "rawvideo", "-",
    ]
    proc = subprocess.run(cmd, input=lattice.astype("<u2").tobytes(), capture_output=True,
                          check=False)
    want = size ** 3 * 6
    if proc.returncode != 0 or len(proc.stdout) < want:
        raise StageError(f"Couldn't bake the LUT: {proc.stderr.decode(errors='replace')[-200:]}")
    rgb = np.frombuffer(proc.stdout[:want], dtype="<u2").reshape(-1, 3) / 65535
    lines = [f"TITLE \"{target.stem}\"", f"LUT_3D_SIZE {size}"]
    lines += [f"{x:.4f} {y:.4f} {z:.4f}" for x, y, z in rgb]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _audio_chain(cuts: list[Cut], index: list[int | None], fade_s: float,
                 voice: VoiceStyle | None = None) -> str:
    """Cut, fade, join and (with `voice`) clean the audio pieces (48 kHz stereo): label [ac]."""
    clean = voice_filter(voice)
    return _join_audio(cuts, index, fade_s, "[acr]" if clean else "[ac]") + (
        f";\n[acr]{clean}[ac]" if clean else ""
    )


def _join_audio(cuts: list[Cut], index: list[int | None], fade_s: float, end: str) -> str:
    """Cut, fade and join the audio pieces (48 kHz stereo): label `end`."""
    parts: list[str] = []
    uses: dict[int, int] = {}
    for i in index:
        if i is not None:
            uses[i] = uses.get(i, 0) + 1
    taken: dict[int, int] = {}
    for i, n in uses.items():
        outs = "".join(f"[in{i}_{j}]" for j in range(n))
        parts.append(f"[{i}:a]asplit={n}{outs}" if n > 1 else f"[{i}:a]anull{outs}")
    for j, (cut, i) in enumerate(zip(cuts, index, strict=True)):
        length = (cut.end - cut.start) / cut.speed  # as played
        fade = min(fade_s, length / 4)
        # afade reads d=0 as "unset" and fades over 44100 samples instead: leave it out.
        fades = (
            f",afade=t=in:st=0:d={fade:.4f},"
            f"afade=t=out:st={max(length - fade, 0):.6f}:d={fade:.4f}"
            if fade >= 0.0001 else ""
        )
        if i is None:
            src = f"anullsrc=r=48000:cl=stereo,atrim=duration={length:.6f}"
        else:
            n = taken.get(i, 0)
            taken[i] = n + 1
            src = f"[in{i}_{n}]atrim=start={cut.start:.6f}:end={cut.end:.6f}" + (
                f",asetpts=PTS-STARTPTS,atempo={cut.speed:.4f}" if cut.speed < 1 else "")
        gain = f",volume={cut.gain_db:.2f}dB" if abs(cut.gain_db) >= 0.01 else ""
        parts.append(
            f"{src},asetpts=PTS-STARTPTS,aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo{gain}{fades}[a{j}]"
        )
    runs: list[list[int]] = []  # cuts joined end to end; runs meet in crossfades
    for j, cut in enumerate(cuts):
        if j == 0 or cut.overlap > 0:
            runs.append([j])
        else:
            runs[-1].append(j)
    for r, run in enumerate(runs):
        label = end if len(runs) == 1 else f"[r{r}]"
        ins = "".join(f"[a{j}]" for j in run)
        parts.append(f"{ins}concat=n={len(run)}:v=0:a=1{label}" if len(run) > 1
                     else f"{ins}anull{label}")
    last = "[r0]"
    for r in range(1, len(runs)):
        out = end if r == len(runs) - 1 else f"[x{r}]"
        d = cuts[runs[r][0]].overlap
        parts.append(f"{last}[r{r}]acrossfade=d={d:.6f}:c1=tri:c2=tri{out}")
        last = out
    return ";\n".join(parts)


def _loudnorm_args(target_i: float, target_tp: float, target_lra: float) -> str:
    return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json"


def measure_loudness(
    source: Path, workdir: Path,
    target_i: float = -14.0, target_tp: float = -1.0, target_lra: float = 11.0,
) -> LoudnessStats:
    """Loudness of a whole file's audio."""
    graph = f"[0:a]{_loudnorm_args(target_i, target_tp, target_lra)}[out]"
    return _measure(["-i", str(source)], graph, workdir)


def measure_cuts(
    cuts: list[Cut], workdir: Path, fade_s: float,
    target_i: float = -14.0, target_tp: float = -1.0, target_lra: float = 11.0,
    voice: VoiceStyle | None = None,
) -> LoudnessStats:
    """Loudness of the cut and joined audio. Pass the render's `fade_s` so the measured
    audio is exactly the audio that gets levelled."""
    args, index = _audio_inputs(cuts, 0)
    graph = (_audio_chain(cuts, index, fade_s, voice) + ";\n[ac]"
             + _loudnorm_args(target_i, target_tp, target_lra) + "[out]")
    return _measure(args, graph, workdir)


def _measure(inputs: list[str], graph: str, workdir: Path) -> LoudnessStats:
    script = workdir / "loudness.filter"
    script.write_text(graph, encoding="utf-8")
    stderr = _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", *inputs, *_graph_args(script),
         "-map", "[out]", "-f", "null", "-"],
        "Measuring loudness",
    )
    return _parse_loudnorm(stderr)


def _loudnorm(
    cuts: list[Cut], workdir: Path, render: RenderStyle, true_peak_db: float, two_pass: bool,
    voice: VoiceStyle | None = None,
) -> str:
    """The loudnorm filter for the cut audio; two passes measure first, for an exact level."""
    norm = f"loudnorm=I={render.loudness_lufs}:TP={true_peak_db}:LRA={render.loudness_range}"
    if all(cut.path is None for cut in cuts):
        return "anull"  # only silence: nothing to level
    if two_pass:
        stats = measure_cuts(
            cuts, workdir, render.fade_ms / 1000,
            render.loudness_lufs, true_peak_db, render.loudness_range, voice,
        )
        if is_silent(stats):
            return "anull"  # levelling silence gives NaN samples
        norm += (
            f":measured_I={stats.integrated}:measured_TP={stats.true_peak}"
            f":measured_LRA={stats.lra}:measured_thresh={stats.threshold}"
            f":offset={stats.offset}:linear=true"
        )
    return norm


def replace_audio(
    *,
    cuts: list[Cut],
    reel: Path,
    workdir: Path,
    render: RenderStyle,
    true_peak_db: float,
    audio_bitrate: str,
    voice: VoiceStyle | None = None,
) -> Path:
    """Re-level and re-encode only the Reel's audio (from the clips), copying its video."""
    norm = _loudnorm(cuts, workdir, render, true_peak_db, two_pass=True, voice=voice)
    args, index = _audio_inputs(cuts, 0)
    reel_input = len(args) // 4  # each audio input is: -t <s> -i <path>
    graph = (_audio_chain(cuts, index, render.fade_ms / 1000, voice)
             + f";\n[ac]{norm},aresample=48000[aout]")
    script = workdir / "audio.filter"
    script.write_text(graph, encoding="utf-8")
    partial = reel.with_name(reel.stem + ".partial" + reel.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", *args, "-i", str(reel),
         *_graph_args(script.resolve()), "-map", f"{reel_input}:v", "-map", "[aout]",
         "-c:v", "copy", "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000",
         "-movflags", "+faststart", "-shortest", str(partial.resolve())],
        "Re-levelling the audio",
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


@dataclass(frozen=True)
class Piece:
    """Frames of one clip that play one after another: segments in clip seconds, in order.
    Each piece is cropped (and zoomed) on its own, then scaled to the output size."""

    path: Path
    has_audio: bool
    segments: list[tuple[float, float]]
    crop: tuple[int, int, int, int]  # x, y, width, height in upright clip pixels
    crop_name: str = "crop@fr"  # filter name the crop commands address
    crop_commands_file: str | None = None
    zoom_expr: str | None = None
    zoom_anchor_y: float = 0.5
    overlap: float = 0.0  # seconds this piece overlaps the one before it (a transition)
    transition: str = "fade"  # ffmpeg xfade name for that overlap: fade, or fadeblack (a dip)
    gain_db: float = 0.0  # level matching: this piece's audio is raised or lowered by this
    speed: float = 1.0  # below 1: slow motion (frames taken at rate / speed, played at rate)
    tonemap: str = ""  # tonemap_filter for an HDR clip: run at output size, after scaling
    stabilize: str = ""  # stabilize_filter for a shaky clip: first, on the clip's frames


@dataclass(frozen=True)
class Overlay:
    """A b-roll file shown over the Reel from `start` to `end` (output seconds)."""

    path: Path
    start: float
    end: float
    clip_start: float = 0.0  # seconds into the file
    photo: bool = False
    fade_s: float = 0.0


def _overlay_inputs(overlays: list[Overlay]) -> list[str]:
    args: list[str] = []
    for o in overlays:
        length = f"{o.end - o.start + 0.5:.3f}"
        if o.photo:
            args += ["-loop", "1", "-t", length, "-i", str(o.path.resolve())]
        else:
            args += ["-ss", f"{o.clip_start:.3f}", "-t", length, "-i", str(o.path.resolve())]
    return args


def _overlay_chain(overlays: list[Overlay], first_index: int, rate: str, encode: EncodeStyle,
                   base: str) -> tuple[str, str]:
    """Filters laying the overlays over `base`, filled to the Reel's size: (graph, label)."""
    parts = []
    last = base
    w, h = encode.width, encode.height
    for n, o in enumerate(overlays):
        length = o.end - o.start
        fade = min(o.fade_s, length / 3)
        fades = (f",fade=t=in:st=0:d={fade:.3f}:alpha=1"
                 f",fade=t=out:st={length - fade:.3f}:d={fade:.3f}:alpha=1" if fade > 0 else "")
        parts.append(
            f"[{first_index + n}:v]fps={rate},scale={w}:{h}:force_original_aspect_ratio=increase"
            f":flags={encode.scale_flags}:{TO_BT709_LIMITED},crop={w}:{h},setsar=1,format=yuva420p,"
            f"trim=duration={length:.6f}{fades},setpts=PTS-STARTPTS+{o.start:.6f}/TB[o{n}]")
        out = f"[ov{n}]"
        parts.append(f"{last}[o{n}]overlay=eof_action=pass"
                     f":enable='between(t,{o.start:.6f},{o.end:.6f})'{out}")
        last = out
    return "".join(f"{p};\n" for p in parts), last


def piece_cuts(pieces: list[Piece]) -> list[Cut]:
    """The audio of the pieces, in output order."""
    return [Cut(p.path if p.has_audio else None, s, e, p.overlap if j == 0 else 0.0, p.gain_db,
                p.speed)
            for p in pieces for j, (s, e) in enumerate(p.segments)]


def _join_video(chains: list[str], pieces: list[Piece], rate: str) -> str:
    """Join the pieces' video into [vj]: concat, or xfade where a piece overlaps."""
    if not any(p.overlap > 0 for p in pieces):
        return "".join(f"{c}[v{k}];\n" for k, c in enumerate(chains)) + "".join(
            f"[v{k}]" for k in range(len(chains))
        ) + f"concat=n={len(chains)}:v=1:a=0[vj];\n"
    # xfade needs one frame rate and time base on both sides
    parts = [f"{c},fps={rate}[v{k}]" for k, c in enumerate(chains)]
    length = sum(e - s for s, e in pieces[0].segments) / pieces[0].speed
    last = "[v0]"
    for k in range(1, len(pieces)):
        out = "[vj]" if k == len(pieces) - 1 else f"[j{k}]"
        piece = pieces[k]
        here = sum(e - s for s, e in piece.segments) / piece.speed
        if piece.overlap > 0:
            parts.append(f"{last}[v{k}]xfade=transition={piece.transition}"
                         f":duration={piece.overlap:.6f}:offset={length - piece.overlap:.6f}{out}")
            length += here - piece.overlap
        else:
            parts.append(f"{last}[v{k}]concat=n=2:v=1:a=0{out}")
            length += here
        last = out
    return ";\n".join(parts) + ";\n"


_NVENC: dict[str, bool] = {}  # one test encode per run


def nvenc_works() -> bool:
    """Whether ffmpeg can encode with NVIDIA NVENC here (built in, and a GPU with a driver)."""
    if "ok" not in _NVENC:
        cmd = [_require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
               "-i", "color=c=black:s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"]
        try:
            ok = subprocess.run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_S,
                                check=False).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        _NVENC["ok"] = ok
    return _NVENC["ok"]


def video_encoder(choice: str) -> str:
    """The ffmpeg encoder for render.encoder: cpu, nvenc, or auto (NVENC when it works)."""
    if choice == "nvenc" or (choice == "auto" and nvenc_works()):
        return "h264_nvenc"
    return "libx264"


# Every Reel is delivered as SDR bt709 in limited range, tagged so players and Instagram read
# it right: full-range phone video (yuvj420p, "pc") passed through looked crushed or washed.
TO_BT709_LIMITED = "out_color_matrix=bt709:out_range=tv"
# scale sets matrix and range on the frames; primaries and transfer are tagged here (frame
# tags win over the encoder's -color_* options).
BT709_PARAMS = "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"
BT709_TAGS = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
              "-color_trc", "bt709"]


def _video_codec_args(encoder: str, encode: EncodeStyle, render: RenderStyle) -> list[str]:
    if encoder == "h264_nvenc":  # constant quality like x264's crf
        return ["-c:v", "h264_nvenc", "-preset", render.nvenc_preset, "-tune", "hq",
                "-rc", "vbr", "-cq", str(encode.crf), "-b:v", "0", "-profile:v", "high",
                "-pix_fmt", "yuv420p", *BT709_TAGS]
    return ["-c:v", "libx264", "-preset", encode.preset, "-crf", str(encode.crf),
            "-profile:v", "high", "-pix_fmt", "yuv420p", *BT709_TAGS]


def render_reel(
    *,
    pieces: list[Piece],
    target: Path,
    workdir: Path,
    captions_file: str,
    fonts_dir: str,
    encode: EncodeStyle,
    fps: float,
    render: RenderStyle,
    two_pass_loudness: bool,
    voice: VoiceStyle | None = None,
    grade: GradeStyle | None = None,
    overlays: list[Overlay] | None = None,
    encoder: str = "libx264",
) -> Path:
    """Cut, crop, scale, grade, caption and loudness-level the clips into a vertical H.264/AAC file.

    Runs ffmpeg in `workdir`, so `captions_file`, `fonts_dir` and crop command files are
    relative to it. `select` keeps frames in source order, so each piece reads its own copy
    of its clip; the pieces are joined in order.
    """
    rate = frame_rate(fps)
    inputs: list[str] = []
    chains = []
    for k, piece in enumerate(pieces):
        last = max(e for _, e in piece.segments)
        inputs += ["-t", f"{last + 1.0:.3f}", "-i", str(piece.path.resolve())]
        half = 0.5 * piece.speed / fps  # half a frame of what is taken
        select = "+".join(f"between(t,{s - half:.6f},{e - half:.6f})" for s, e in piece.segments)
        take = rate if piece.speed >= 1 else f"{fps / piece.speed:.6f}"
        x, y, w, h = piece.crop
        chains.append(
            f"[{k}:v]" + (f"{piece.stabilize}," if piece.stabilize else "")
            + f"fps={take},select='{select}',setpts=N/(({rate})*TB),"
            + (f"sendcmd=f={piece.crop_commands_file}," if piece.crop_commands_file else "")
            + f"{piece.crop_name}=w={w}:h={h}:x={x}:y={y},"
            + (
                f"zoompan=z='{piece.zoom_expr}':x='(iw-iw/zoom)/2'"
                f":y='{piece.zoom_anchor_y:.4f}*(ih-ih/zoom)':d=1:s={w}x{h}:fps={rate},"
                if piece.zoom_expr else ""
            )
            + f"scale={encode.width}:{encode.height}:flags={encode.scale_flags}"
            # HDR: scale keeps the clip's colours and the tone map converts (float maths at
            # output size, not 4K); SDR: scale converts to bt709 limited range itself
            + (f",{piece.tonemap}" if piece.tonemap else f":{TO_BT709_LIMITED}")
            + ",setsar=1,format=yuv420p"
        )
    look = grade_filter(grade)
    finish = (f"{look}," if look else "") + (
        f"ass=filename={captions_file}:fontsdir={fonts_dir},format=yuv420p,{BT709_PARAMS}[vout]")
    base = chains[0] + "[vj];\n" if len(chains) == 1 else _join_video(chains, pieces, rate)
    cuts = piece_cuts(pieces)
    audio_args, index = _audio_inputs(cuts, len(pieces))
    shown = overlays or []
    over, top = _overlay_chain(shown, len(pieces) + audio_args.count("-i"), rate, encode,
                               "[vj]")
    video = base + over + top + finish
    norm = _loudnorm(cuts, workdir, render, render.true_peak_db, two_pass_loudness, voice)
    graph = ";\n".join([
        video,
        _audio_chain(cuts, index, render.fade_ms / 1000, voice),
        f"[ac]{norm},aresample=48000[aout]",
    ])
    script = workdir / "render.filter"
    script.write_text(graph, encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.stem + ".partial" + target.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", *inputs, *audio_args,
         *_overlay_inputs(shown), *_graph_args(script.resolve()),
         "-map", "[vout]", "-map", "[aout]",
         *_video_codec_args(encoder, encode, render), "-r", rate,
         "-c:a", "aac", "-b:a", render.audio_bitrate, "-ar", "48000",
         "-movflags", "+faststart", "-shortest", str(partial.resolve())],
        "Rendering the video",
        cwd=workdir,
    )
    os.replace(partial, target)
    return target


@dataclass(frozen=True)
class Ramp:
    """Slow motion that eases in: the slowness (output seconds per source second) goes from
    1 to `slowness` over the first `ramp_s` source seconds and stays there."""

    ramp_s: float
    slowness: float


def ramp_for(duration_s: float, speed: float, ramp_s: float) -> Ramp | None:
    """The ramp that keeps a slow piece's planned length (duration_s / speed): the slowness
    after the ramp is a little more than 1 / speed. None when there is nothing to ease."""
    if speed >= 1 or ramp_s <= 0:
        return None
    r = min(ramp_s, duration_s / 2)
    planned = duration_s / speed
    # r * (1 + k) / 2 + (D - r) * k = planned
    k = (planned - r / 2) / (duration_s - r / 2)
    return Ramp(r, k) if r > 0 and k > 1 else None


def ramp_seconds(ramp: Ramp, u: float) -> float:
    """Output seconds at u source seconds into the piece (the formula the plate's setpts
    uses)."""
    if u < ramp.ramp_s:
        return u + (ramp.slowness - 1) * u * u / (2 * ramp.ramp_s)
    return ramp.ramp_s * (1 + ramp.slowness) / 2 + (u - ramp.ramp_s) * ramp.slowness


def _ramp_pts(ramp: Ramp, take: float) -> str:
    u = f"(N/{take:.6f})"
    r, k = ramp.ramp_s, ramp.slowness
    return (f"if(lt({u}\\,{r:.6f})\\,{u}+{(k - 1) / (2 * r):.8f}*{u}*{u}"
            f"\\,{r * (1 + k) / 2:.8f}+({u}-{r:.6f})*{k:.8f})/TB")


def render_plate(
    *,
    piece: Piece,
    area: tuple[int, int, int, int],
    size: tuple[int, int],
    target: Path,
    fps: float,
    grade: GradeStyle | None,
    crf: int,
    render: RenderStyle,
    ramp: Ramp | None = None,
    encoder: str = "libx264",
) -> Path:
    """One piece as a graded plate for the compositor: its frames in order (stabilised,
    slowed), cropped to `area` (x, y, w, h: the part the camera visits), scaled to `size`,
    tone mapped or made bt709 limited, graded (no vignette: the compositor draws it; no
    grain: finish_reel adds it at output size, where the encoder can't smooth it away).
    No audio."""
    rate = frame_rate(fps)
    last = max(e for _, e in piece.segments)
    half = 0.5 * piece.speed / fps
    select = "+".join(f"between(t,{a - half:.6f},{b - half:.6f})" for a, b in piece.segments)
    if ramp is not None:
        take = fps * ramp.slowness
        timing = f"fps={take:.6f},select='{select}',setpts='{_ramp_pts(ramp, take)}',fps={rate}"
    else:
        take_rate = rate if piece.speed >= 1 else f"{fps / piece.speed:.6f}"
        timing = f"fps={take_rate},select='{select}',setpts=N/(({rate})*TB)"
    x, y, w, h = area
    look = grade_filter(grade.model_copy(update={"vignette": 0.0, "grain": 0.0})
                        if grade else None)
    chain = (
        "[0:v]" + (f"{piece.stabilize}," if piece.stabilize else "") + timing
        + f",crop={w}:{h}:{x}:{y},scale={size[0]}:{size[1]}:flags=lanczos"
        + (f",{piece.tonemap}" if piece.tonemap else f":{TO_BT709_LIMITED}")
        + ",setsar=1" + (f",{look}" if look else "") + f",format=yuv420p,{BT709_PARAMS}[vout]"
    )
    script = target.with_suffix(".filter")
    script.write_text(chain, encoding="utf-8")
    encode = EncodeStyle(width=size[0], height=size[1], crf=crf, preset="fast",
                         scale_flags="lanczos")
    codec = _video_codec_args(encoder, encode, render)
    partial = target.with_name(target.stem + ".partial" + target.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", "-t", f"{last + 1.0:.3f}",
         "-i", str(piece.path.resolve()), *_graph_args(script.resolve()), "-map", "[vout]",
         *codec, "-g", str(max(1, round(fps))), "-r", rate, "-an", str(partial.resolve())],
        "Making a plate for the compositor",
        cwd=target.parent,
    )
    os.replace(partial, target)
    return target


def render_broll_plate(overlay: Overlay, target: Path, size: tuple[int, int], fps: float,
                       grade: GradeStyle | None, crf: int) -> Path:
    """A b-roll file filled to `size` and graded like the Reel: an .mp4 for a video, a .jpg
    for a photo (`target`'s suffix is set here). Returns the file made."""
    w, h = size
    look = grade_filter(grade.model_copy(update={"vignette": 0.0, "grain": 0.0})
                        if grade else None)
    fill = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos"
            f":{TO_BT709_LIMITED},crop={w}:{h},setsar=1" + (f",{look}" if look else ""))
    if overlay.photo:
        out = target.with_suffix(".jpg")
        _run_ffmpeg([_require("ffmpeg"), "-hide_banner", "-nostats", "-y",
                     "-i", str(overlay.path.resolve()), "-vf", fill, "-frames:v", "1",
                     "-q:v", "2", str(out.resolve())], "Making a b-roll photo plate")
        return out
    out = target.with_suffix(".mp4")
    length = overlay.end - overlay.start + 0.5
    _run_ffmpeg([_require("ffmpeg"), "-hide_banner", "-nostats", "-y",
                 "-ss", f"{overlay.clip_start:.3f}", "-t", f"{length:.3f}",
                 "-i", str(overlay.path.resolve()),
                 "-vf", f"fps={frame_rate(fps)},{fill},format=yuv420p,{BT709_PARAMS}",
                 "-c:v", "libx264", "-preset", "fast", "-crf", str(crf), "-pix_fmt", "yuv420p",
                 *BT709_TAGS, "-an", str(out.resolve())], "Making a b-roll plate")
    return out


def finish_reel(
    *,
    video: Path,
    cuts: list[Cut],
    target: Path,
    workdir: Path,
    encode: EncodeStyle,
    fps: float,
    render: RenderStyle,
    two_pass_loudness: bool,
    voice: VoiceStyle | None = None,
    encoder: str = "libx264",
    grain: float = 0.0,
) -> Path:
    """The compositor's video encoded as the Reel (the project's encoder and quality, bt709
    limited, tagged, with the grade's grain) with the clips' audio, levelled like
    render_reel's."""
    rate = frame_rate(fps)
    audio_args, index = _audio_inputs(cuts, 1)
    norm = _loudnorm(cuts, workdir, render, render.true_peak_db, two_pass_loudness, voice)
    graph = ";\n".join([
        f"[0:v]fps={rate},scale={encode.width}:{encode.height}:flags={encode.scale_flags}"
        f":{TO_BT709_LIMITED},setsar=1"
        + (f",noise=c0s={grain:g}:c0f=t" if grain > 0 else "")
        + f",format=yuv420p,{BT709_PARAMS}[vout]",
        _audio_chain(cuts, index, render.fade_ms / 1000, voice),
        f"[ac]{norm},aresample=48000[aout]",
    ])
    script = workdir / "finish.filter"
    script.write_text(graph, encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.stem + ".partial" + target.suffix)
    _run_ffmpeg(
        [_require("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", str(video.resolve()),
         *audio_args, *_graph_args(script.resolve()), "-map", "[vout]", "-map", "[aout]",
         *_video_codec_args(encoder, encode, render), "-r", rate,
         "-c:a", "aac", "-b:a", render.audio_bitrate, "-ar", "48000",
         "-movflags", "+faststart", "-shortest", str(partial.resolve())],
        "Encoding the compositor's Reel",
        cwd=workdir,
    )
    os.replace(partial, target)
    return target


def sample_frames(
    source: Path, fps: float, width: int, height: int, color: ColorStyle | None = None
) -> Iterator[tuple[float, NDArray[np.uint8]]]:
    """Yield (source seconds, BGR frame of width x height) at `fps`, rotation applied; with
    `color`, HDR clips tone mapped as in the Reel."""
    tone = source_tonemap(source, color)
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-vf", f"fps={fps},scale={width}:{height}" + (f",{tone}" if tone else ""), "-an",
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


_EBUR128 = re.compile(
    r"\bt:\s*([0-9.]+)\s+TARGET:.*?\bM:\s*(-?[0-9.]+|-?inf)\s+S:\s*(-?[0-9.]+|-?inf)"
)
SHORT_TERM_S = 3.0  # EBU R128 short-term loudness window


def loudness_timeline(path: Path) -> list[tuple[float, float, float]]:
    """(seconds, momentary, short-term loudness in LUFS) every 100 ms: momentary over the
    400 ms before that moment, short-term over the 3 s before it."""
    cmd = [_require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path),
           "-vn", "-af", "ebur128", "-f", "null", "-"]
    stderr = _run_ffmpeg(cmd, "Loudness timeline")
    points = []
    for match in _EBUR128.finditer(stderr):
        m, st = (float(match.group(k)) for k in (2, 3))
        points.append((float(match.group(1)), max(m, -200.0), max(st, -200.0)))
    return points


def momentary_loudness(path: Path) -> list[tuple[float, float]]:
    """(seconds, momentary loudness in LUFS over the 400 ms before it), every 100 ms."""
    return [(t, m) for t, m, _ in loudness_timeline(path)]


def grab_frame(path: Path, t: float, width: int, height: int, *, crop: CropBox | None = None,
               grade: GradeStyle | None = None, color: ColorStyle | None = None
               ) -> NDArray[np.uint8]:
    """One RGB frame of the video at `t` seconds, scaled to width x height; with `crop`
    (pixels of the upright frame), `color` (HDR tone mapped) and `grade`, as render would
    show it without captions."""
    steps = [f"crop={crop.width}:{crop.height}:{crop.x}:{crop.y}"] if crop else []
    steps.append(f"scale={width}:{height}")
    steps += [step for step in [source_tonemap(path, color), grade_filter(grade)] if step]
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
        "-i", str(path), "-frames:v", "1", "-vf", ",".join(steps),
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


def stab_detect(path: Path, target: Path, settings: StabilizeStyle) -> None:
    """vid.stab's first pass over the whole upright clip: the camera's motion per frame, saved
    to `target` (.trf). Whole clip, because render's transform counts frames from its start."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    cmd = [_require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
           f"vidstabdetect=shakiness={settings.shakiness}:accuracy={settings.accuracy}"
           f":result={filter_path(part)}", "-f", "null", "-"]
    _run_ffmpeg(cmd, f"Measuring the camera motion of {path.name}")
    part.replace(target)


def stabilize_filter(trf: Path, settings: StabilizeStyle) -> str:
    """vid.stab's second pass: steadies frames counted from the clip's start (put it before
    anything that drops or renumbers frames)."""
    return (f"vidstabtransform=input={filter_path(trf)}:smoothing={settings.smoothing}"
            f":optzoom={settings.optzoom}:interpol={settings.interpol}")


def gray_frames(path: Path, start: float, duration: float, fps: float, size: int
                ) -> NDArray[np.uint8]:
    """Grey frames of part of the video, `fps` per second, squeezed to size x size: for
    measuring camera shake. Shape (frames, size, size)."""
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}",
        "-t", f"{duration:.3f}", "-i", str(path),
        "-vf", f"fps={fps:g},scale={size}:{size},format=gray", "-f", "rawvideo", "-",
    ]
    data = _media_bytes(cmd, f"frames of {path.name}")
    count = len(data) // (size * size)
    return np.frombuffer(data[:count * size * size], dtype=np.uint8).reshape(count, size, size)


def proxy_still(path: Path, t: float, height: int, color: ColorStyle | None = None) -> bytes:
    """A JPEG of the video at `t` seconds, `height` pixels high, for a vision model; with
    `color`, an HDR clip is tone mapped so the model sees what the Reel shows."""
    tone = source_tonemap(path, color)
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
        "-i", str(path), "-frames:v", "1",
        "-vf", f"scale=-2:{height}" + (f",{tone}" if tone else ""), "-q:v", "4",
        "-f", "image2", "-c:v", "mjpeg", "-",
    ]
    return _media_bytes(cmd, f"a still of {path.name}")


def proxy_clip(path: Path, start: float, duration: float, height: int, fps: float) -> bytes:
    """A small silent MP4 of part of the video, for a video model."""
    cmd = [
        _require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}",
        "-t", f"{duration:.3f}", "-i", str(path), "-vf", f"scale=-2:{height},fps={fps:g}",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
        "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "-",
    ]
    return _media_bytes(cmd, f"a clip of {path.name}")


def _media_bytes(cmd: list[str], what: str) -> bytes:
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_S * 4,
                                check=False)
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"Making {what} timed out.") from exc
    if result.returncode != 0 or not result.stdout:
        tail = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["no output"]
        raise StageError(f"Making {what} failed: {tail[0]}")
    return result.stdout
