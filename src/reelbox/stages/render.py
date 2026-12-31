"""Stage 5: lay out captions and render the Reel (or a fast preview).

The only stage that maps source time to output time.
"""

from __future__ import annotations

import shutil
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

from PIL import ImageFont

from reelbox import compositor, media
from reelbox.contracts import (
    Accent,
    BrollProps,
    CameraMove,
    CaptionChunk,
    CaptionProps,
    CaptionStyle,
    CaptionWordProps,
    CompositorProps,
    CropBox,
    Cue,
    EditPlan,
    EncodeStyle,
    Framing,
    GraphicsStyle,
    JobFraming,
    MediaInfo,
    Output,
    OutputFormat,
    OverlayProps,
    PeakRetry,
    PlateProps,
    RenderStyle,
    SafeZone,
    Segment,
    SourceClip,
    StageError,
    Style,
    TitleProps,
)
from reelbox.geometry import crop_at
from reelbox.timeline import (
    Bounds,
    clip_at,
    clip_bounds,
    output_duration,
    overlaps,
    piece_starts,
    to_output,
    to_source,
)

CAPTIONS_FILE = "captions.ass"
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
    chunk: int = 0  # index into EditPlan.captions
    pop: float = 1.0  # largest scale an accent pop gives it (grows from the bottom centre)


@dataclass
class TitleLayout:
    lines: list[str]
    font_size: int
    box: Box  # on the canvas, outline included
    end: float  # output seconds; it starts at 0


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


def snap_segments(
    segments: list[Segment], fps: float, bounds: Bounds | None = None
) -> list[Segment]:
    """Put cut points on each clip's frame grid so audio and video stay in sync across
    many cuts. Times stay joined; a cut never moves past its clip's end."""
    bounds = bounds or [(0.0, float("inf"))]
    snapped = []
    for seg in segments:
        k = clip_at(bounds, seg.start)
        offset, clip_end = bounds[k]
        start = offset + round((seg.start - offset) * fps) / fps
        end = min(offset + round((seg.end - offset) * fps) / fps, clip_end)
        if end <= start:
            end = start + 1 / fps
        snapped.append(seg.model_copy(update={"start": start, "end": end}))
    return snapped


def pieces_of(segments: list[Segment], bounds: Bounds) -> list[tuple[int, list[Segment]]]:
    """Group output-ordered segments into (clip, segments) runs that play forward in one clip."""
    starts = piece_starts(segments, bounds)
    ends = starts[1:] + [len(segments)]
    return [(clip_at(bounds, segments[a].start), list(segments[a:b]))
            for a, b in zip(starts, ends, strict=True)]


def layout_captions(
    chunks: list[CaptionChunk],
    segments: list[Segment],
    style: Style,
    shift: list[float] | None = None,
    popped: set[int] | frozenset[int] = frozenset(),
) -> tuple[list[CaptionLayout], list[str]]:
    """Captions on the canvas, in output time (`shift`: crossfade overlaps). Chunks in
    `popped` get an accent pop, so they must fit at accent_pop times their size."""
    cap: CaptionStyle = style.captions
    zone = safe_box(style.safe_zone)
    font = font_path(style)
    pad = cap.outline_px + cap.shadow_px
    center_x = (zone.left + zone.right) / 2
    layouts: list[CaptionLayout] = []
    warnings: list[str] = []
    for g, chunk in enumerate(chunks):
        for pop in dict.fromkeys([style.graphics.accent_pop if g in popped else 1.0, 1.0]):
            room = (zone.right - zone.left) / pop - 2 * pad  # the pop scales the outline too
            size = cap.font_size
            widest = max(text_width(font, size, line) for line in chunk.lines)
            if widest > room:
                size = max(cap.min_font_size, int(size * room / widest))
                widest = max(text_width(font, size, line) for line in chunk.lines)
            if widest <= room:
                break  # too wide to pop even at the smallest size: no pop
        if widest > room:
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
        start = to_output(segments, chunk.start, overlaps=shift)
        layouts.append(
            CaptionLayout(
                start=start,
                end=to_output(segments, chunk.end, not_before=start, overlaps=shift),
                lines=chunk.lines,
                font_size=size,
                box=box,
                chunk=g,
                pop=pop,
            )
        )
    by_start = sorted(layouts, key=lambda lay: lay.start)
    for a, b in zip(by_start, by_start[1:], strict=False):
        if a.end > b.start:  # in a crossfade the two sides overlap: one caption at a time
            a.end = max(a.start, b.start)
    return layouts, warnings


def _wrap_title(text: str, max_chars: int) -> list[str]:
    """One line if it fits, else two lines as even as possible ("Winter evenings" /
    "in Stuttgart", not "Winter evenings in" / "Stuttgart"). A title too long for two
    lines puts the rest on the second; the size then shrinks to fit."""
    words = text.split()
    if len(words) < 2 or len(text) <= max_chars:
        return [text]
    splits = [(" ".join(words[:k]), " ".join(words[k:])) for k in range(1, len(words))]
    fitting = [s for s in splits if len(s[0]) <= max_chars] or splits[:1]
    first, rest = min(fitting, key=lambda s: (max(len(s[0]), len(s[1])), -len(s[0])))
    return [first, rest]


def layout_title(text: str, style: Style) -> TitleLayout | None:
    """The title card: centred at the top of the safe zone, shrunk to fit its width."""
    text = " ".join(text.split())
    if not text:
        return None
    gfx, cap = style.graphics, style.captions
    zone = safe_box(style.safe_zone)
    font = font_path(style)
    outline = cap.outline_px if gfx.title_outline_px is None else gfx.title_outline_px
    pad = outline + cap.shadow_px + gfx.title_blur
    max_width = (zone.right - zone.left) - 2 * pad
    lines = _wrap_title(_ass_text(text), gfx.title_max_chars)
    size = gfx.title_font_size
    widest = max(text_width(font, size, line) for line in lines)
    if widest > max_width:
        size = max(gfx.title_min_font_size, int(size * max_width / widest))
        widest = max(text_width(font, size, line) for line in lines)
    ascent, descent = _font(str(font), size).getmetrics()
    height = (ascent + descent) * (1 + (len(lines) - 1) * cap.line_spacing)
    top = zone.top + gfx.title_margin_px
    center_x = (zone.left + zone.right) / 2
    box = Box(left=center_x - widest / 2 - pad, top=top,
              right=center_x + widest / 2 + pad, bottom=top + height + 2 * pad)
    end = (gfx.title_in_ms + gfx.title_hold_ms + gfx.title_out_ms) / 1000
    return TitleLayout(lines=lines, font_size=size, box=box, end=end)


def callout_box(layout: CaptionLayout, gfx: GraphicsStyle) -> Box:
    """The callout bar: centred above the caption (above its popped size too)."""
    center_x = (layout.box.left + layout.box.right) / 2
    height = layout.box.bottom - layout.box.top
    bottom = layout.box.bottom - height * layout.pop - gfx.callout_gap_px
    return Box(left=center_x - gfx.callout_width_px / 2, top=bottom - gfx.callout_height_px,
               right=center_x + gfx.callout_width_px / 2, bottom=bottom)


def inside(box: Box, outer: Box) -> bool:
    return (box.left >= outer.left - 0.5 and box.right <= outer.right + 0.5
            and box.top >= outer.top - 0.5 and box.bottom <= outer.bottom + 0.5)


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


def _words_text(lines: list[str], lit: int | None, accent: Accent | None,
                hl: str, accent_color: str, base: str) -> str:
    """Caption text with word `lit` (counted across lines) in the highlight colour and the
    accent word in the accent colour."""
    out, n = [], 0
    for li, line in enumerate(lines):
        words = []
        for wi, word in enumerate(line.split(" ")):
            text = _ass_text(word)
            if n == lit:
                text = f"{{\\1c{hl}&}}{text}{{\\1c{base}&}}"
            elif accent is not None and li == accent.line and wi == accent.word:
                text = f"{{\\1c{accent_color}&}}{text}{{\\1c{base}&}}"
            words.append(text)
            n += 1
        out.append(" ".join(words))
    return r"\N".join(out)


def caption_word_times(
    chunks: list[CaptionChunk], layouts: list[CaptionLayout], segments: list[Segment],
    shift: list[float] | None,
) -> dict[int, list[float]]:
    """Output seconds of each caption's words, for the word highlight."""
    out: dict[int, list[float]] = {}
    for lay in layouts:
        starts = chunks[lay.chunk].word_starts
        if starts:
            out[lay.chunk] = [to_output(segments, t, not_before=lay.start - 0.05, overlaps=shift)
                              for t in starts]
    return out


@dataclass(frozen=True)
class CueEvent:
    """A keyword pop or stat card in output seconds."""

    kind: str
    start: float
    end: float
    text: str


def cue_events_of(cues: list[Cue], segments: list[Segment], shift: list[float] | None,
                  title_end: float = 0.0) -> list[CueEvent]:
    """The plan's pops and cards in output time, none while the title card shows."""
    out = []
    for cue in cues:
        if cue.kind not in ("keyword_pop", "stat_card") or not cue.text:
            continue
        a = to_output(segments, cue.start, overlaps=shift)
        b = to_output(segments, cue.end, not_before=a, overlaps=shift)
        if b > a and a >= title_end:
            out.append(CueEvent(cue.kind, a, b, cue.text))
    return out


def cue_events(overlays: list[CueEvent], style: Style) -> list[str]:
    """ASS events for keyword pops (big word, scale-in) and stat cards (text on a rounded
    dark box near the top), all inside the safe zone."""
    cues, cap = style.cues, style.captions
    zone = safe_box(style.safe_zone)
    x = round((zone.left + zone.right) / 2)
    width = zone.right - zone.left
    accent = _ass_color(style.graphics.accent_color)
    events = []
    for ev in overlays:
        span = f"{_ass_time(ev.start)},{_ass_time(ev.end)}"
        text = _ass_text(ev.text)
        if ev.kind == "keyword_pop":
            y = round(zone.top + (zone.bottom - zone.top) * cues.pop_y)
            # Shrink a long word so it fits the safe zone (about 0.6 em per character).
            size = min(cues.pop_font_size, int(width / max(1, 0.6 * len(text))))
            fade = min(120, round((ev.end - ev.start) * 250))
            events.append(
                f"Dialogue: 3,{span},Caption,,0,0,0,,"
                f"{{\\an5\\pos({x},{y})\\fs{size}\\1c{accent}&\\bord{cap.outline_px}"
                f"\\fscx60\\fscy60\\t(0,140,\\fscx112\\fscy112)\\t(140,240,\\fscx100\\fscy100)"
                f"\\fad({fade},{fade})}}{text}"
            )
        else:
            top = round(zone.top + (zone.bottom - zone.top) * cues.card_y)
            size = min(cues.card_font_size, int(width * 0.9 / max(1, 0.6 * len(text))))
            w = min(width, round(0.6 * size * len(text) + size))
            h = round(size * 1.5)
            alpha = f"&H{round((1 - cues.card_box_opacity) * 255):02X}&"
            left = round(x - w / 2)
            r = round(h / 4)
            box = (f"m {r} 0 l {w - r} 0 b {w} 0 {w} 0 {w} {r} l {w} {h - r} "
                   f"b {w} {h} {w} {h} {w - r} {h} l {r} {h} b 0 {h} 0 {h} 0 {h - r} "
                   f"l 0 {r} b 0 0 0 0 {r} 0")
            events.append(
                f"Dialogue: 3,{span},Caption,,0,0,0,,"
                f"{{\\an7\\pos({left},{top})\\bord0\\shad0\\1c{_ass_color(cues.card_box_color)}&"
                f"\\1a{alpha}\\fad(150,150)\\p1}}{box}{{\\p0}}"
            )
            events.append(
                f"Dialogue: 4,{span},Caption,,0,0,0,,"
                f"{{\\an5\\pos({x},{top + h // 2})\\fs{size}\\bord0\\shad0"
                f"\\fad(150,150)}}{text}"
            )
    return events


def write_ass(
    layouts: list[CaptionLayout],
    style: Style,
    path: Path,
    *,
    title: TitleLayout | None = None,
    emphasis: set[int] | frozenset[int] = frozenset(),
    accents: list[Accent] | None = None,
    word_times: dict[int, list[float]] | None = None,
    overlays: list[CueEvent] | None = None,
) -> Path:
    """The captions (one event per spoken word when `word_times`, output seconds per caption
    word, is given and highlighting is on), callouts, keyword pops and stat cards
    (`overlays`) and the title card as an ASS file."""
    cap, gfx = style.captions, style.graphics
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
    accent_color, base_color = _ass_color(gfx.accent_color), _ass_color(cap.color)
    hl_color = _ass_color(cap.highlight_color)
    by_chunk = {a.chunk: a for a in accents or []}
    for lay in layouts:
        if lay.end - lay.start <= 0:
            continue
        span = f"{_ass_time(lay.start)},{_ass_time(lay.end)}"
        accent = by_chunk.get(lay.chunk)
        pop_tags = ""
        if accent is not None:
            pop, ms = round(lay.pop * 100), gfx.accent_pop_ms
            pop_tags = (f"\\t(0,{ms},\\fscx{pop}\\fscy{pop})"
                        f"\\t({ms},{2 * ms},\\fscx100\\fscy100)")
        times = (word_times or {}).get(lay.chunk, []) if cap.highlight else []
        # One event per word while it is spoken (the first from the caption's start);
        # a word starting at or after the caption's end is never lit.
        starts = [lay.start] + [max(t, lay.start) for t in times[1:]]
        pieces = [(k, a, b) for k, (a, b) in enumerate(zip(starts, [*starts[1:], lay.end],
                                                            strict=True)) if b > a]
        if not times or not pieces:
            pieces = [(-1, lay.start, lay.end)]
        for k, a, b in pieces:
            lit = k if k >= 0 else None
            text = _words_text(lay.lines, lit, accent, hl_color, accent_color, base_color)
            tags = pop_tags if a == lay.start else ""
            events.append(
                f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Caption,,0,0,0,,"
                f"{{\\an2\\pos({x},{y})\\fs{lay.font_size}{tags}}}{text}"
            )
        if gfx.callouts and lay.chunk in emphasis:
            bar = callout_box(lay, gfx)
            w, h = gfx.callout_width_px, gfx.callout_height_px
            events.append(
                f"Dialogue: 1,{span},Caption,,0,0,0,,"
                f"{{\\an7\\pos({bar.left:.0f},{bar.top:.0f})\\bord0\\shad0"
                f"\\1c{accent_color}&\\p1}}m 0 0 l {w} 0 {w} {h} 0 {h}{{\\p0}}"
            )
    events += cue_events(overlays or [], style)
    if title is not None:
        center_x = round((title.box.left + title.box.right) / 2)
        text = r"\N".join(title.lines)
        edge = "" if gfx.title_outline_px is None else f"\\bord{gfx.title_outline_px:g}"
        edge += f"\\blur{gfx.title_blur:g}" if gfx.title_blur > 0 else ""
        events.append(
            f"Dialogue: 2,{_ass_time(0)},{_ass_time(title.end)},Caption,,0,0,0,,"
            f"{{\\an8\\pos({center_x},{round(title.box.top)})\\fs{title.font_size}{edge}"
            f"\\fad({gfx.title_in_ms},{gfx.title_out_ms})}}{text}"
        )
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return path


def crop_commands(
    framing: Framing, segments: list[Segment], fps: float, name: str = "crop@fr"
) -> tuple[CropBox, str]:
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
            lines.append(f"{t_out:.4f} {name} x {box.x}, {name} y {box.y};")
            last = box
    return first, "\n".join(lines) + ("\n" if lines else "")


MIN_OVERLAY_S = 0.07  # a b-roll squeezed shorter than about two frames is left out


def broll_overlays(plan: EditPlan, segments: list[Segment], shift: list[float], style: Style
                   ) -> list[media.Overlay]:
    """The plan's b-roll at Reel time (inside the speech it lies on)."""
    out = []
    for shot in plan.broll:
        a = to_output(segments, shot.start, overlaps=shift)
        b = to_output(segments, shot.end, not_before=a, overlaps=shift)
        if b - a >= MIN_OVERLAY_S:
            out.append(media.Overlay(Path(shot.path), a, b, shot.clip_start, shot.photo,
                                     style.broll.fade_s))
    return out


def zoom_expression(framing: Framing, segments: list[Segment]) -> str | None:
    """ffmpeg zoompan z= expression of output time (`it`), or None without zooms or drifts.
    Punch-ins add up; a drift multiplies the result."""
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
    drifts = []
    for d in framing.drifts:
        a = to_output(segments, d.start)
        b = to_output(segments, d.end, not_before=a)
        if b - a <= 0 or not any(s.start - 1e-6 <= d.start < s.end for s in segments):
            continue
        slope = (d.scale_to - d.scale_from) / (b - a)
        drifts.append(f"gte(it\\,{a:.4f})*lt(it\\,{b:.4f})"
                      f"*({d.scale_from - 1:.5f}+{slope:.6f}*(it-{a:.4f}))")
    if not terms and not drifts:
        return None
    zoom = "1+" + "+".join(terms) if terms else "1"
    return zoom if not drifts else f"({zoom})*(1+{'+'.join(drifts)})"


# ffmpeg xfade transition for each kind of transition in the plan
XFADE = {"crossfade": "fade", "dip": "fadeblack", "zoom": "zoomin", "whip": "smoothleft",
         "blur": "hblur"}
LEVEL_MIN_PIECE_S = 1.5  # shorter pieces give no reliable level
LEVEL_DEADBAND_DB = 0.5  # smaller differences are left alone


def match_levels(pieces: list[media.Piece], speech: list[bool], workdir: Path,
                 style: Style) -> list[float]:
    """Gain per piece (dB) that brings each speech piece to the speech pieces' median level,
    at most `render.level_match_max_db`. Scenery, silent and short pieces get 0."""
    levels: list[float | None] = []
    for piece, spoken in zip(pieces, speech, strict=True):
        length = sum(e - s for s, e in piece.segments) / piece.speed
        if not spoken or not piece.has_audio or length < LEVEL_MIN_PIECE_S:
            levels.append(None)
            continue
        stats = media.measure_cuts(media.piece_cuts([replace(piece, overlap=0.0)]), workdir,
                                   style.render.fade_ms / 1000)
        levels.append(None if media.is_silent(stats) else stats.integrated)
    known = sorted(v for v in levels if v is not None)
    if len(known) < 2:
        return [0.0] * len(pieces)
    median = known[len(known) // 2] if len(known) % 2 else (
        known[len(known) // 2 - 1] + known[len(known) // 2]) / 2
    cap = style.render.level_match_max_db
    gains = []
    for v in levels:
        g = 0.0 if v is None else max(-cap, min(cap, median - v))
        gains.append(round(g, 2) if abs(g) >= LEVEL_DEADBAND_DB else 0.0)
    return gains


def audio_style(plan: EditPlan, render: RenderStyle) -> RenderStyle:
    """Speech is levelled to `loudness_lufs`; a Reel without speech (no captions) keeps its
    background sound at `ambient_lufs`, so it stays soft under a song added in Instagram."""
    if plan.captions or render.ambient_lufs is None:
        return render
    return render.model_copy(update={"loudness_lufs": render.ambient_lufs})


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
    if media.is_silent(level):
        return level, ["The Reel has no sound, so its loudness wasn't levelled."]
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


FPS_CHOICES = ("30", "60", "source")


def snap_fps(fps: float, style: Style) -> float:
    """The nominal rate of a recording: phones average e.g. 59.87 fps for a 59.94 setting."""
    r = style.render
    if not r.standard_fps:
        return fps
    nearest = min(r.standard_fps, key=lambda std: abs(std - fps))
    return nearest if abs(nearest - fps) <= fps * r.standard_fps_within else fps


def output_format(
    style: Style, source: MediaInfo | None, resolution: str | None, fps: str | None
) -> tuple[OutputFormat, list[str]]:
    """Size and frame rate for the final Reel: the choice given, else the style's default.

    `fps` is a number or "source" (the recording's rate, capped at render.max_fps).
    """
    r = style.render
    name = (resolution or r.resolution).lower()
    if name not in r.resolutions:
        raise StageError(
            f"There is no output size called '{resolution}'.",
            f"Sizes you have: {', '.join(r.resolutions)}.",
        )
    choice = fps or str(r.fps)
    source_fps = source.fps if source is not None and source.fps > 0 else 0.0
    if choice == "source":
        rate = min(snap_fps(source_fps, style), r.max_fps) if source_fps else float(r.fallback_fps)
    else:
        try:
            rate = float(choice)
        except ValueError:
            raise StageError(
                f"'{choice}' isn't a frame rate.", "Use 30, 60 or source."
            ) from None
        if not 0 < rate <= r.max_fps:
            raise StageError(f"{choice} fps isn't possible.", f"Use at most {r.max_fps:g} fps.")
    rate = round(rate, 3)
    size = r.resolutions[name]
    warnings = []
    if source_fps and rate > source_fps + 0.5:
        warnings.append(
            f"The recording is {source_fps:.0f} fps, so {rate:g} fps repeats frames: "
            "a bigger file, no smoother motion."
        )
    fmt = OutputFormat(resolution=name, width=size.width, height=size.height, fps=rate)
    return fmt, warnings


def upscale_warning(framing: Framing, fmt: OutputFormat, style: Style) -> str | None:
    """Warn when a smaller size in the table would show the same detail in a smaller file."""
    real = framing.crop.height / framing.base_scale
    if fmt.height <= real * 1.05:
        return None
    smaller = sorted(
        (res.height, name) for name, res in style.render.resolutions.items()
        if res.height < fmt.height
    )
    if not smaller:
        return None  # already the smallest size: nothing to suggest
    fits = [name for height, name in smaller if height <= real * 1.05]
    suggest = fits[-1] if fits else smaller[0][1]
    return (
        f"{fmt.resolution} is upscaled from about {real:.0f} pixels of picture height: "
        f"{suggest} would look the same in a smaller file."
    )


def _clips(
    source: Path | list[SourceClip], framing: Framing | JobFraming
) -> tuple[list[SourceClip], list[Framing]]:
    """Accept one file and one Framing (a one-clip job) or a job's clips and JobFraming."""
    if isinstance(source, Path):
        info = media.probe(source)
        clips = [SourceClip(path=str(source), name=source.stem, hash="0" * 64, media=info)]
    else:
        clips = source
    framings = framing.clips if isinstance(framing, JobFraming) else [framing]
    if len(framings) != len(clips):
        raise StageError(
            f"framing.json has {len(framings)} clip(s), the job has {len(clips)}.",
            "Run: reelbox rerun <job> --from frame",
        )
    for clip in clips:
        if clip.media is None:
            clip.media = media.probe(Path(clip.path))
    return clips, framings


def steady_filter(framing: Framing, job_dir: Path, style: Style) -> str:
    """vid.stab's transform for a clip the frame stage chose to steady ("" otherwise)."""
    if not framing.stabilize:
        return ""
    trf = job_dir / framing.stabilize
    if not trf.is_file():
        raise StageError(f"The camera-motion file {framing.stabilize} is missing.",
                         "Run: reelbox rerun <job> --from frame")
    return media.stabilize_filter(trf, style.stabilize)


def chosen_compositor(style: Style) -> str:
    """render.compositor (the fast tests pin it to ffmpeg: tests/conftest.py)."""
    return style.render.compositor


COMPOSE_DIR = "compositor"  # in the job folder: plates, b-roll plates, font, props.json
PROPS_FILE = "props.json"
COMPOSED_FILE = "video.mp4"


def _even(n: float) -> int:
    return max(2, int(round(n)) // 2 * 2)


@dataclass
class PlateLayout:
    """Where a piece's plate comes from and how the camera moves over it."""

    area: tuple[int, int, int, int]  # x, y, w, h in upright source pixels
    size: tuple[int, int]  # plate pixels
    track: list[tuple[float, float]]  # zoom-1 box top-left per output frame, plate pixels
    box: tuple[float, float]  # zoom-1 box size, plate pixels
    moves: list[CameraMove]


def camera_moves(framing: Framing, segments: list[Segment], fps: float) -> list[CameraMove]:
    """The piece's punch-ins and drifts in frames of the piece (as zoom_expression reads
    them)."""
    moves = []
    for z in framing.zooms:
        a = to_output(segments, z.start)
        b = to_output(segments, z.end, not_before=a)
        if b - a > 0:
            moves.append(CameraMove(kind="punch", start=round(a * fps), end=round(b * fps),
                                    scale_to=z.scale, ramp=round(z.ramp_s * fps)))
    for d in framing.drifts:
        a = to_output(segments, d.start)
        b = to_output(segments, d.end, not_before=a)
        if b - a > 0 and any(sg.start - 1e-6 <= d.start < sg.end for sg in segments):
            moves.append(CameraMove(kind="drift", start=round(a * fps), end=round(b * fps),
                                    scale_from=d.scale_from, scale_to=d.scale_to))
    return [m for m in moves if m.end > m.start]


def plate_layout(framing: Framing, segments: list[Segment], fps: float,
                 out_size: tuple[int, int]) -> PlateLayout:
    """The part of the clip the camera visits in this piece, scaled so the zoom-1 box is
    exactly the output size (times the largest drift, which zooms for a whole scene), and
    the box's path over it in whole pixels. Un-zoomed frames then map plate pixels 1:1 to
    the output: any other scale makes the browser filter (soften) every pixel. Short
    punch-ins upscale a little instead."""
    frames = max(1, round(output_duration(segments) * fps))
    boxes = [crop_at(framing, to_source(segments, k / fps), with_zooms=False)
             for k in range(frames)]
    x0, y0 = min(b.x for b in boxes), min(b.y for b in boxes)
    x1 = max(b.x + b.width for b in boxes)
    y1 = max(b.y + b.height for b in boxes)
    bh = boxes[0].height
    moves = camera_moves(framing, segments, fps)
    drift = max([max(m.scale_from, m.scale_to) for m in moves if m.kind == "drift"],
                default=1.0)
    out_w, out_h = out_size
    f = out_h * drift / bh
    box_w, box_h = out_w * drift, out_h * drift
    pw = max(_even((x1 - x0) * f), _even(box_w + 1))
    ph = max(_even((y1 - y0) * f), _even(box_h + 1))
    track = [(float(min(round((b.x - x0) * f), pw - box_w)),
              float(min(round((b.y - y0) * f), ph - box_h))) for b in boxes]
    if all(t == track[0] for t in track):
        track = track[:1]
    return PlateLayout((x0, y0, x1 - x0, y1 - y0), (pw, ph), track, (box_w, box_h), moves)


def libass_scale(font: Path) -> float:
    """CSS font size per ASS font size for this font. libass (like VSFilter) makes the
    font's winAscent + winDescent equal \\fs, a browser makes the em equal font-size, so
    the compositor scales sizes by unitsPerEm / (winAscent + winDescent) to draw text the
    size the style was tuned at. 1.0 when the tables can't be read."""
    try:
        data = font.read_bytes()
        count = struct.unpack(">H", data[4:6])[0]
        tables = {data[12 + 16 * i:16 + 16 * i]:
                  struct.unpack(">I", data[20 + 16 * i:24 + 16 * i])[0] for i in range(count)}
        upem = struct.unpack(">H", data[tables[b"head"] + 18:tables[b"head"] + 20])[0]
        os2 = tables[b"OS/2"]
        win_ascent, win_descent = struct.unpack(">HH", data[os2 + 74:os2 + 78])
        return upem / (win_ascent + win_descent) if win_ascent + win_descent > 0 else 1.0
    except (OSError, KeyError, struct.error):
        return 1.0


def caption_props(layouts: list[CaptionLayout], word_times: dict[int, list[float]],
                  accents: list[Accent], fps: float, size_scale: float = 1.0
                  ) -> list[CaptionProps]:
    by_chunk = {a.chunk: a for a in accents}
    out = []
    for lay in layouts:
        start, end = round(lay.start * fps), round(lay.end * fps)
        if end <= start:
            continue
        times = word_times.get(lay.chunk, [])
        accent = by_chunk.get(lay.chunk)
        lines, n = [], 0
        for li, line in enumerate(lay.lines):
            words = []
            for wi, word in enumerate(line.split(" ")):
                at = times[n] if 0 < n < len(times) else lay.start
                words.append(CaptionWordProps(
                    text=word, start=min(max(round(at * fps), start), end),
                    accent=accent is not None and accent.line == li and accent.word == wi))
                n += 1
            lines.append(words)
        out.append(CaptionProps(start=start, end=end, lines=lines,
                                font_size=max(1, round(lay.font_size * size_scale)),
                                pop=lay.pop))
    return out


def compositor_props(
    *, plates: list[PlateProps], layouts: list[CaptionLayout],
    word_times: dict[int, list[float]], accents: list[Accent], overlays: list[CueEvent],
    broll: list[BrollProps], title: TitleLayout | None, style: Style, fps: float,
    font_src: str, size_scale: float = 1.0,
) -> CompositorProps:
    """Everything the Remotion composition draws, in frames and canvas pixels. Font sizes
    are the style's (ASS) sizes times `size_scale` (libass_scale)."""
    cap, gfx, cues = style.captions, style.graphics, style.cues
    k = size_scale
    zone = safe_box(style.safe_zone)
    title_props = None
    if title is not None:
        title_props = TitleProps(
            lines=title.lines, font_size=max(1, round(title.font_size * k)), top=title.box.top,
            end=max(1, round(title.end * fps)), fade_in=round(gfx.title_in_ms / 1000 * fps),
            fade_out=round(gfx.title_out_ms / 1000 * fps),
            outline_px=cap.outline_px if gfx.title_outline_px is None else gfx.title_outline_px,
            blur=gfx.title_blur)
    frames = max(p.start + p.frames for p in plates)
    return CompositorProps(
        fps=fps, frames=frames, width=CANVAS_W, height=CANVAS_H, font_src=font_src,
        font_family=cap.font_name, safe_left=zone.left, safe_top=zone.top,
        safe_right=zone.right, safe_bottom=zone.bottom, caption_color=cap.color,
        highlight_color=cap.highlight_color, highlight=cap.highlight,
        accent_color=gfx.accent_color, outline_color=cap.outline_color,
        outline_px=cap.outline_px, shadow_px=cap.shadow_px, line_spacing=cap.line_spacing,
        captions_reserve=cap.max_lines * cap.font_size * k * cap.line_spacing + 40,
        look=style.compositor, pop_font_size=max(1, round(cues.pop_font_size * k)),
        pop_y=zone.top + (zone.bottom - zone.top) * cues.pop_y,
        card_font_size=max(1, round(cues.card_font_size * k)), card_box_color=cues.card_box_color,
        card_box_opacity=cues.card_box_opacity,
        vignette=style.grade.vignette if style.grade.enabled else 0.0,
        plates=plates, captions=caption_props(layouts, word_times, accents, fps, k),
        overlays=[OverlayProps(kind=o.kind, start=round(o.start * fps),  # type: ignore[arg-type]
                               end=max(round(o.end * fps), round(o.start * fps) + 1),
                               text=o.text) for o in overlays],
        broll=broll, title=title_props,
    )


def _compose(
    *, job_dir: Path, pieces: list[media.Piece], piece_parts: list[tuple[int, list[Segment]]],
    framings: list[Framing], plan: EditPlan, segments: list[Segment], shift: list[float],
    kinds: Mapping[int, str], starts: list[int], layouts: list[CaptionLayout],
    word_times: dict[int, list[float]], accents: list[Accent], overlays: list[CueEvent],
    title: TitleLayout | None, style: Style, fps: float, encode: EncodeStyle, encoder: str,
) -> Path:
    """Plates (ffmpeg) -> props.json -> the Remotion render. Returns its video (no audio)."""
    work = job_dir / COMPOSE_DIR
    work.mkdir(parents=True, exist_ok=True)
    for old in work.glob("*.partial.*"):
        old.unlink()
    look = style.compositor
    plates: list[PlateProps] = []
    start = 0
    ramp_s = style.cues.ramp_s if style.cues.enabled else 0.0
    for n, ((_, part), piece) in enumerate(zip(piece_parts, pieces, strict=True)):
        lay = plate_layout(framings[piece_parts[n][0]], part, fps,
                           (encode.width, encode.height))
        ramp = media.ramp_for(sum(e - a for a, e in piece.segments), piece.speed, ramp_s)
        name = f"plate_{n}.mp4"
        media.render_plate(piece=piece, area=lay.area, size=lay.size, target=work / name,
                           fps=fps, grade=style.grade, crf=look.plate_crf,
                           render=style.render, ramp=ramp, encoder=encoder)
        frames = max(1, round(output_duration(part) * fps))
        overlap = round(shift[starts[n]] * fps) if n else 0
        start = 0 if n == 0 else start - overlap
        kind = kinds.get(starts[n], "crossfade") if overlap > 0 else "none"
        framing = framings[piece_parts[n][0]]
        plates.append(PlateProps(
            src=name, start=start, frames=frames, width=lay.size[0], height=lay.size[1],
            box_width=lay.box[0], box_height=lay.box[1], track=lay.track,
            anchor_y=framing.face_target_y if framing.path else 0.5, moves=lay.moves,
            transition=kind, overlap=overlap))  # type: ignore[arg-type]
        start += frames
    broll = []
    for n, o in enumerate(broll_overlays(plan, segments, shift, style)):
        made = media.render_broll_plate(o, work / f"broll_{n}", (encode.width, encode.height),
                                        fps, style.grade, look.plate_crf)
        broll.append(BrollProps(src=made.name, start=round(o.start * fps),
                                end=round(o.end * fps), photo=o.photo,
                                fade=round(o.fade_s * fps)))
    font = font_path(style)
    shutil.copy2(font, work / font.name)
    props = compositor_props(plates=plates, layouts=layouts, word_times=word_times,
                             accents=accents, overlays=overlays, broll=broll, title=title,
                             style=style, fps=fps, font_src=font.name,
                             size_scale=libass_scale(font))
    props_file = work / PROPS_FILE
    props_file.write_text(props.model_dump_json(indent=1), encoding="utf-8")
    return compositor.render_video(
        props=props_file, public_dir=work, target=work / COMPOSED_FILE,
        scale=encode.width / CANVAS_W, crf=look.video_crf, concurrency=look.concurrency,
        timeout_s=look.timeout_s)


def render(
    job_dir: Path,
    source: Path | list[SourceClip],
    plan: EditPlan,
    framing: Framing | JobFraming,
    style: Style,
    out_path: Path,
    preview: bool,
    fmt: OutputFormat | None = None,
    title: str | None = None,
) -> RenderResult:
    """Render the Reel. `fmt` is the final size and frame rate (default: the style's);
    `title` adds a title card."""
    job_dir.mkdir(parents=True, exist_ok=True)
    clips, framings = _clips(source, framing)
    bounds = clip_bounds(clips)
    fmt_notes: list[str] = []
    if fmt is None:
        fmt, fmt_notes = output_format(style, clips[0].media, None, None)
    fps = min(fmt.fps, style.render.preview_max_fps) if preview else fmt.fps
    segments = snap_segments(plan.segments, fps, bounds)
    shift = overlaps(segments, plan.transitions, bounds, fps)
    kinds = {t.after + 1: t.kind for t in plan.transitions}
    accents = [a for a in plan.accents if a.chunk < len(plan.captions)]
    layouts, warnings = layout_captions(
        plan.captions, segments, style, shift, {a.chunk for a in accents}
    )
    lut = style.grade.lut
    if style.grade.enabled and lut and not Path(lut).is_file():
        warnings.append(f"The colour LUT {Path(lut).name} was not found, so the grade's "
                        "contrast, saturation and warmth were used instead.")
    title_card = layout_title(title, style) if title else None
    overlays = cue_events_of(plan.cues or [], segments, shift,
                             title_card.end if title_card else 0.0)
    write_ass(layouts, style, job_dir / CAPTIONS_FILE, title=title_card,
              emphasis=set(plan.emphasis), accents=accents,
              word_times=caption_word_times(plan.captions, layouts, segments, shift),
              overlays=overlays)
    fonts = job_dir / FONTS_DIR
    fonts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(font_path(style), fonts / font_path(style).name)
    for old in job_dir.glob("crop*.cmd"):
        old.unlink()
    pieces = []
    speech_pieces: list[bool] = []
    starts = piece_starts(segments, bounds)
    for n, (k, piece_segments) in enumerate(pieces_of(segments, bounds)):
        clip, clip_framing = clips[k], framings[k]
        name = f"crop@fr{n}"
        first, commands = crop_commands(clip_framing, piece_segments, fps, name)
        commands_file = None
        if commands:
            commands_file = f"crop{n}.cmd"
            (job_dir / commands_file).write_text(commands, encoding="utf-8")
        offset = bounds[k][0]
        assert clip.media is not None
        speeds = {s.speed for s in piece_segments}
        if len(speeds) > 1:  # the plan slows whole speechless clips only
            raise StageError("A piece mixes slow motion and normal speed.",
                             "Run: reelbox rerun <job> --from plan")
        pieces.append(media.Piece(
            path=Path(clip.path),
            has_audio=clip.media.has_audio,
            segments=[(s.start - offset, s.end - offset) for s in piece_segments],
            crop=(first.x, first.y, first.width, first.height),
            crop_name=name,
            crop_commands_file=commands_file,
            zoom_expr=zoom_expression(clip_framing, piece_segments),
            zoom_anchor_y=clip_framing.face_target_y if clip_framing.path else 0.5,
            overlap=shift[starts[n]],
            transition=XFADE[kinds.get(starts[n], "crossfade")],
            speed=speeds.pop(),
            tonemap=media.tonemap_filter(clip.media.hdr, style.color),
            stabilize=steady_filter(clip_framing, job_dir, style),
        ))
        speech_pieces.append(any(s.kind == "speech" for s in piece_segments))
    if preview:
        encode = style.render.preview
    else:
        size = style.render.resolutions[fmt.resolution]
        encode = EncodeStyle(
            width=fmt.width, height=fmt.height, crf=size.crf,
            preset=style.render.final.preset, scale_flags=style.render.final.scale_flags,
        )
        warnings += fmt_notes
        used = sorted({k for k, _ in pieces_of(segments, bounds)})
        upscaled = [w for k in used if (w := upscale_warning(framings[k], fmt, style))]
        warnings += upscaled[:1]
    if plan.captions and style.render.level_match_max_db > 0:
        gains = match_levels(pieces, speech_pieces, job_dir, style)
        pieces = [replace(p, gain_db=g) for p, g in zip(pieces, gains, strict=True)]
    target = job_dir / PREVIEW_FILE if preview else out_path
    audio = audio_style(plan, style.render)
    voice = style.voice if plan.captions else None  # scenery keeps its natural sound
    def encode_with(encoder: str) -> None:
        if composed is not None:
            media.finish_reel(video=composed, cuts=media.piece_cuts(pieces), target=target,
                              workdir=job_dir, encode=encode, fps=fps, render=audio,
                              two_pass_loudness=not preview, voice=voice, encoder=encoder,
                              grain=style.grade.grain if style.grade.enabled else 0.0)
            return
        media.render_reel(
            pieces=pieces,
            target=target,
            workdir=job_dir,
            captions_file=CAPTIONS_FILE,
            fonts_dir=FONTS_DIR,
            encode=encode,
            fps=fps,
            render=audio,
            two_pass_loudness=not preview,
            voice=voice,
            grade=style.grade,
            overlays=broll_overlays(plan, segments, shift, style),
            encoder=encoder,
        )

    encoder = media.video_encoder(style.render.encoder)
    composed: Path | None = None
    if chosen_compositor(style) == "remotion":
        try:
            composed = _compose(
                job_dir=job_dir, pieces=pieces, piece_parts=pieces_of(segments, bounds),
                framings=framings, plan=plan, segments=segments, shift=shift, kinds=kinds,
                starts=starts, layouts=layouts,
                word_times=caption_word_times(plan.captions, layouts, segments, shift),
                accents=accents, overlays=overlays, title=title_card, style=style, fps=fps,
                encode=encode, encoder=encoder)
        except (compositor.CompositorError, StageError) as err:
            warnings.append(f"The Remotion compositor couldn't draw the Reel ({str(err)[:200]}),"
                            " so ffmpeg drew it.")
    try:
        encode_with(encoder)
    except StageError as err:
        if encoder == "libx264":
            raise
        warnings.append(f"The GPU encoder failed ({str(err)[:120]}), so the CPU encoded.")
        encode_with("libx264")
    if not preview:
        cuts = media.piece_cuts(pieces)

        def reencode(step: PeakRetry) -> None:
            media.replace_audio(
                cuts=cuts,
                reel=target,
                workdir=job_dir,
                render=audio,
                true_peak_db=step.true_peak_db,
                audio_bitrate=step.audio_bitrate,
                voice=voice,
            )

        _, notes = settle_loudness(
            lambda: media.measure_loudness(target, job_dir), reencode, audio
        )
        warnings += notes
    info = media.probe(target)
    expected = output_duration(segments, shift)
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
        fps=info.fps,
    )
    return RenderResult(output=output, warnings=warnings)
