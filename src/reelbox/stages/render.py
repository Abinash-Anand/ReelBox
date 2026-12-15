"""Stage 5: lay out captions and render the Reel (or a fast preview).

The only stage that maps source time to output time.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from PIL import ImageFont

from reelbox import media
from reelbox.contracts import (
    CaptionChunk,
    CaptionStyle,
    CropBox,
    EditPlan,
    Framing,
    Output,
    PeakRetry,
    RenderStyle,
    SafeZone,
    Segment,
    StageError,
    Style,
)
from reelbox.geometry import crop_at
from reelbox.timeline import output_duration, to_output, to_source

CAPTIONS_FILE = "captions.ass"
CROP_COMMANDS_FILE = "crop.cmd"
PREVIEW_FILE = "preview.mp4"
FONTS_DIR = "fonts"
# The 1080x1920 canvas captions are laid out on; ffmpeg scales it for previews.
CANVAS_W, CANVAS_H = 1080, 1920


@dataclass(frozen=True)
class Box:
    left: float
    top: float
    right: float
    bottom: float


@dataclass
class CaptionLayout:
    start: float  # output seconds
    end: float
    lines: list[str]
    font_size: int
    box: Box  # on the 1080x1920 canvas, outline included


@dataclass
class RenderResult:
    output: Output
    warnings: list[str] = field(default_factory=list)


def font_path(style: Style) -> Path:
    return Path(style.base_dir) / style.captions.font_file


@cache
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def text_width(path: Path, size: int, text: str) -> float:
    return float(_font(str(path), size).getlength(text))


def safe_box(zone: SafeZone) -> Box:
    return Box(
        left=CANVAS_W * zone.left,
        top=CANVAS_H * zone.top,
        right=CANVAS_W * (1 - zone.right),
        bottom=CANVAS_H * (1 - zone.bottom),
    )


def snap_segments(segments: list[Segment], fps: int) -> list[Segment]:
    """Put cut points on the frame grid so audio and video stay in sync across many cuts."""
    snapped = []
    for seg in segments:
        start = round(seg.start * fps) / fps
        end = round(seg.end * fps) / fps
        if end <= start:
            end = start + 1 / fps
        snapped.append(Segment(start=start, end=end))
    return snapped


def layout_captions(
    chunks: list[CaptionChunk], segments: list[Segment], style: Style
) -> tuple[list[CaptionLayout], list[str]]:
    cap: CaptionStyle = style.captions
    zone = safe_box(style.safe_zone)
    font = font_path(style)
    pad = cap.outline_px + cap.shadow_px
    max_width = (zone.right - zone.left) - 2 * pad
    center_x = (zone.left + zone.right) / 2
    layouts: list[CaptionLayout] = []
    warnings: list[str] = []
    for chunk in chunks:
        size = cap.font_size
        widest = max(text_width(font, size, line) for line in chunk.lines)
        if widest > max_width:
            size = max(cap.min_font_size, int(size * max_width / widest))
            widest = max(text_width(font, size, line) for line in chunk.lines)
        if widest > max_width:
            warnings.append(
                f"Caption '{' '.join(chunk.lines)}' is too wide even at {size}px; "
                "it may touch the screen edge."
            )
        ascent, descent = _font(str(font), size).getmetrics()
        height = (ascent + descent) * (1 + (len(chunk.lines) - 1) * cap.line_spacing)
        bottom = zone.bottom - pad
        box = Box(
            left=center_x - widest / 2 - pad,
            top=bottom - height - pad,
            right=center_x + widest / 2 + pad,
            bottom=bottom + pad,
        )
        start = to_output(segments, chunk.start)
        layouts.append(
            CaptionLayout(
                start=start,
                end=to_output(segments, chunk.end, not_before=start),
                lines=chunk.lines,
                font_size=size,
                box=box,
            )
        )
    return layouts, warnings


def _ass_color(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        raise StageError(f"Colour {hex_rgb} isn't #RRGGBB.", "Fix it in config/style.yaml.")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def write_ass(layouts: list[CaptionLayout], style: Style, path: Path) -> Path:
    cap = style.captions
    zone = safe_box(style.safe_zone)
    margin_v = round(CANVAS_H - zone.bottom + cap.outline_px + cap.shadow_px)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {CANVAS_W}
PlayResY: {CANVAS_H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, \
Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, \
Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{cap.font_name},{cap.font_size},{_ass_color(cap.color)},&H000000FF,\
{_ass_color(cap.outline_color)},&H80000000,0,0,0,0,100,100,0,0,1,{cap.outline_px},{cap.shadow_px},\
2,0,0,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    x = round((zone.left + zone.right) / 2)
    y = round(zone.bottom - cap.outline_px - cap.shadow_px)
    events = []
    for lay in layouts:
        if lay.end - lay.start <= 0:
            continue
        text = r"\N".join(_ass_text(line) for line in lay.lines)
        events.append(
            f"Dialogue: 0,{_ass_time(lay.start)},{_ass_time(lay.end)},Caption,,0,0,0,,"
            f"{{\\an2\\pos({x},{y})\\fs{lay.font_size}}}{text}"
        )
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return path


def crop_commands(framing: Framing, segments: list[Segment], fps: int) -> tuple[CropBox, str]:
    """First crop box, and ffmpeg sendcmd lines moving it (output time). The box keeps one
    size: ffmpeg 6 hangs when a crop's size changes mid-stream."""
    frames = max(1, round(output_duration(segments) * fps))
    first = crop_at(framing, to_source(segments, 0.0), with_zooms=False)
    lines = []
    last = first
    for k in range(1, frames):
        t_out = k / fps
        box = crop_at(framing, to_source(segments, t_out), with_zooms=False)
        if (box.x, box.y) != (last.x, last.y):
            lines.append(f"{t_out:.4f} crop@fr x {box.x}, crop@fr y {box.y};")
            last = box
    return first, "\n".join(lines) + ("\n" if lines else "")


def zoom_expression(framing: Framing, segments: list[Segment]) -> str | None:
    """ffmpeg zoompan z= expression of output time (`it`), or None without zooms."""
    terms = []
    for z in framing.zooms:
        a = to_output(segments, z.start)
        b = to_output(segments, z.end, not_before=a)
        if b - a <= 0:
            continue
        ramp = max(min(z.ramp_s, (b - a) / 2), 1e-3)
        rise = f"(it-{a:.4f})/{ramp:.4f}"
        fall = f"({b:.4f}-it)/{ramp:.4f}"
        # commas inside a filter-graph expression must be escaped as \\,
        terms.append(f"{z.scale - 1:.4f}*clip(min({rise}\\,{fall})\\,0\\,1)")
    return "1+" + "+".join(terms) if terms else None


def level_ok(level: media.LoudnessStats, render: RenderStyle) -> bool:
    """The finished file meets both loudness checks (SPEC item 5)."""
    return (
        level.true_peak <= render.true_peak_db
        and abs(level.integrated - render.loudness_lufs) <= render.loudness_tolerance
    )


def settle_loudness(
    measure: Callable[[], media.LoudnessStats],
    retry: Callable[[PeakRetry], None],
    render: RenderStyle,
) -> tuple[media.LoudnessStats, list[str]]:
    """Check the encoded file; while it misses, re-encode its audio with the next stricter
    setting. AAC can lift peaks past what loudnorm allowed, by an amount that varies from
    one setting to the next, so the only reliable check is on the encoded file itself."""
    level = measure()
    for step in render.peak_retries:
        if level_ok(level, render):
            break
        retry(step)
        level = measure()
    warnings = []
    if level.true_peak > render.true_peak_db:
        warnings.append(
            f"Audio peaks at {level.true_peak:+.1f} dBTP, above the {render.true_peak_db:.0f} dBTP "
            "limit; loud moments may distort on some phones."
        )
    if abs(level.integrated - render.loudness_lufs) > render.loudness_tolerance:
        warnings.append(
            f"Audio level is {level.integrated:.1f} LUFS, not {render.loudness_lufs:.0f} LUFS."
        )
    return level, warnings


def render(
    job_dir: Path,
    source: Path,
    plan: EditPlan,
    framing: Framing,
    style: Style,
    out_path: Path,
    preview: bool,
) -> RenderResult:
    job_dir.mkdir(parents=True, exist_ok=True)
    segments = snap_segments(plan.segments, style.render.fps)
    layouts, warnings = layout_captions(plan.captions, segments, style)
    write_ass(layouts, style, job_dir / CAPTIONS_FILE)
    fonts = job_dir / FONTS_DIR
    fonts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(font_path(style), fonts / font_path(style).name)
    first, commands = crop_commands(framing, segments, style.render.fps)
    commands_file = None
    if commands:
        (job_dir / CROP_COMMANDS_FILE).write_text(commands, encoding="utf-8")
        commands_file = CROP_COMMANDS_FILE
    encode = style.render.preview if preview else style.render.final
    target = job_dir / PREVIEW_FILE if preview else out_path
    media.render_reel(
        source=source,
        target=target,
        workdir=job_dir,
        segments=[(s.start, s.end) for s in segments],
        crop=(first.x, first.y, first.width, first.height),
        captions_file=CAPTIONS_FILE,
        fonts_dir=FONTS_DIR,
        crop_commands_file=commands_file,
        zoom_expr=zoom_expression(framing, segments),
        zoom_anchor_y=framing.face_target_y if framing.path else 0.5,
        encode=encode,
        render=style.render,
        two_pass_loudness=not preview,
    )
    if not preview:
        cut = [(seg.start, seg.end) for seg in segments]

        def reencode(step: PeakRetry) -> None:
            media.replace_audio(
                source=source,
                reel=target,
                workdir=job_dir,
                segments=cut,
                render=style.render,
                true_peak_db=step.true_peak_db,
                audio_bitrate=step.audio_bitrate,
            )

        _, notes = settle_loudness(
            lambda: media.measure_loudness(target, job_dir), reencode, style.render
        )
        warnings += notes
    info = media.probe(target)
    expected = output_duration(segments)
    if abs(info.duration_s - expected) > 0.5:
        warnings.append(
            f"Rendered length {info.duration_s:.1f} s differs from the plan ({expected:.1f} s)."
        )
    output = Output(
        path=str(target.resolve()),
        kind="preview" if preview else "final",
        width=info.width,
        height=info.height,
        duration_s=info.duration_s,
    )
    return RenderResult(output=output, warnings=warnings)
