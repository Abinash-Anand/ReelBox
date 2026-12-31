import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from reelbox import media
from reelbox.config import load_style
from reelbox.contracts import (
    Accent,
    CaptionChunk,
    CropBox,
    EditPlan,
    FacePoint,
    Framing,
    MediaInfo,
    PeakRetry,
    Segment,
    SourceClip,
    StageError,
    Style,
    Transition,
    Zoom,
)
from reelbox.stages.frame import plan_job_framing
from reelbox.stages.render import (
    _wrap_title,
    audio_style,
    callout_box,
    crop_commands,
    inside,
    layout_captions,
    layout_title,
    output_format,
    render,
    safe_box,
    settle_loudness,
    snap_segments,
    write_ass,
)
from reelbox.timeline import clip_bounds

STYLE = load_style(Path("config/style.yaml"))


def chunk(start: float, end: float, *lines: str) -> CaptionChunk:
    return CaptionChunk(start=start, end=end, lines=list(lines), word_indices=[0])


def test_every_caption_box_is_inside_the_safe_zone() -> None:
    zone = safe_box(STYLE.safe_zone)
    chunks = [
        chunk(0, 1, "Most people spend", "hours editing"),
        chunk(1, 2, "Geschwindigkeitsbegrenzung"),  # one very long German word
        chunk(2, 3, "Hi"),
    ]
    layouts, warnings = layout_captions(chunks, [Segment(start=0, end=3)], STYLE)
    assert warnings == []
    for lay in layouts:
        b = lay.box
        assert zone.left <= b.left and b.right <= zone.right, lay
        assert zone.top <= b.top and b.bottom <= zone.bottom + 1e-6, lay
    assert layouts[0].font_size == STYLE.captions.font_size
    assert layouts[1].font_size < STYLE.captions.font_size  # long word was shrunk


def test_caption_times_follow_the_cuts() -> None:
    segments = [Segment(start=0, end=1), Segment(start=3, end=4)]
    layouts, _ = layout_captions([chunk(3.2, 3.8, "later")], segments, STYLE)
    assert layouts[0].start == pytest.approx(1.2) and layouts[0].end == pytest.approx(1.8)


def test_ass_file_has_one_dialogue_per_caption(tmp_path: Path) -> None:
    layouts, _ = layout_captions(
        [chunk(0, 1.5, "Hello {there}", "line two"), chunk(1.5, 2.5, "bye")],
        [Segment(start=0, end=3)], STYLE,
    )
    text = write_ass(layouts, STYLE, tmp_path / "c.ass").read_text()
    dialogues = [line for line in text.splitlines() if line.startswith("Dialogue:")]
    assert len(dialogues) == 2
    assert "0:00:00.00,0:00:01.50" in dialogues[0] and r"Hello (there)\Nline two" in dialogues[0]
    assert "PlayResX: 1080" in text and "Montserrat" in text


def test_snap_segments_lands_on_frames() -> None:
    [s] = snap_segments([Segment(start=0.51, end=1.234)], 30)
    assert s.start * 30 == pytest.approx(round(s.start * 30))
    assert s.end * 30 == pytest.approx(round(s.end * 30))


def _plan() -> tuple[EditPlan, Framing]:
    plan = EditPlan(
        segments=[Segment(start=0.0, end=2.5), Segment(start=4.0, end=7.0)],
        captions=[chunk(0.2, 2.4, "Here is", "the thing."), chunk(4.0, 6.9, "Most people")],
    )
    framing = Framing(
        source_width=1280, source_height=720, crop=CropBox(x=438, y=0, width=404, height=720)
    )
    return plan, framing


def test_final_render_is_vertical_level_and_cut(speech_clip: Path, tmp_path: Path) -> None:
    plan, framing = _plan()
    out = tmp_path / "out" / "reel.mp4"
    result = render(tmp_path / "job", speech_clip, plan, framing, STYLE, out, preview=False)
    info = media.probe(out)
    assert (info.width, info.height) == (1080, 1920)
    assert info.video_codec == "h264" and info.audio_codec == "aac"
    assert info.duration_s == pytest.approx(5.5, abs=0.15)
    assert result.output.kind == "final" and result.warnings == []
    level = media.measure_loudness(out, tmp_path)
    assert level.integrated == pytest.approx(STYLE.render.loudness_lufs, abs=1.0)
    assert level.true_peak <= STYLE.render.true_peak_db
    assert not list((tmp_path / "out").glob("*.partial*"))


def test_reel_without_speech_keeps_its_background_sound_soft(
    speech_clip: Path, tmp_path: Path
) -> None:
    """Wind and steps are levelled to ambient_lufs, not to speech loudness."""
    plan = EditPlan(segments=[Segment(start=0.0, end=4.0)], captions=[])
    _, framing = _plan()
    out = tmp_path / "reel.mp4"
    render(tmp_path / "job", speech_clip, plan, framing, STYLE, out, preview=False)
    assert STYLE.render.ambient_lufs is not None
    level = media.measure_loudness(out, tmp_path)
    assert level.integrated == pytest.approx(STYLE.render.ambient_lufs, abs=1.0)


def test_audio_style_levels_speech_and_scenery_differently() -> None:
    speech, _ = _plan()
    scenery = EditPlan(segments=[Segment(start=0.0, end=4.0)], captions=[])
    assert audio_style(speech, STYLE.render).loudness_lufs == STYLE.render.loudness_lufs
    assert audio_style(scenery, STYLE.render).loudness_lufs == STYLE.render.ambient_lufs
    off = STYLE.render.model_copy(update={"ambient_lufs": None})
    assert audio_style(scenery, off).loudness_lufs == off.loudness_lufs


def test_preview_is_small_and_in_the_job_folder(speech_clip: Path, tmp_path: Path) -> None:
    plan, framing = _plan()
    out = tmp_path / "out" / "reel.mp4"
    result = render(tmp_path / "job", speech_clip, plan, framing, STYLE, out, preview=True)
    assert not out.exists()
    info = media.probe(Path(result.output.path))
    assert (info.width, info.height) == (540, 960) and result.output.kind == "preview"


def test_moving_crop_and_zoom_render_at_constant_size(speech_clip: Path, tmp_path: Path) -> None:
    plan, framing = _plan()
    framing = framing.model_copy(update={
        "method": "face", "face_target_y": 0.38,
        "path": [FacePoint(t=0, x=300, y=360), FacePoint(t=7, x=1000, y=360)],
        "zooms": [Zoom(start=4.0, end=6.0, scale=1.1, ramp_s=0.3)],
    })
    first, commands = crop_commands(framing, snap_segments(plan.segments, 30), 30)
    assert first.x == 98 and commands.count("crop@fr x") > 10
    out = tmp_path / "reel.mp4"
    render(tmp_path / "job", speech_clip, plan, framing, STYLE, out, preview=True)
    info = media.probe(tmp_path / "job" / "preview.mp4")
    assert (info.width, info.height) == (540, 960)
    assert info.duration_s == pytest.approx(5.5, abs=0.15)


def test_hook_first_plan_plays_the_later_part_first(red_then_blue: Path, tmp_path: Path) -> None:
    plan = EditPlan(
        segments=[Segment(start=4.0, end=5.5), Segment(start=0.5, end=2.0)],
        captions=[chunk(4.0, 5.5, "Blue first"), chunk(0.5, 2.0, "then red")],
        hook=Segment(start=4.0, end=5.5),
        source="llm",
    )
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    result = render(tmp_path / "job", red_then_blue, plan, framing, STYLE,
                    tmp_path / "reel.mp4", preview=True)
    info = media.probe(Path(result.output.path))
    assert info.duration_s == pytest.approx(3.0, abs=0.15)
    frames = list(media.sample_frames(Path(result.output.path), 2, 54, 96))
    top = [frame[5, 27] for _, frame in frames]  # BGR pixel above the captions
    blue_first, red_last = top[0], top[-1]
    assert blue_first[0] > 150 and blue_first[2] < 80
    assert red_last[2] > 150 and red_last[0] < 80


def _level(integrated: float, true_peak: float) -> media.LoudnessStats:
    return media.LoudnessStats(integrated, true_peak, 5.0, -24.0, 0.0)


def test_settle_loudness_stops_at_the_first_setting_that_passes() -> None:
    levels = iter([_level(-14.0, 0.9), _level(-14.0, -0.4), _level(-14.1, -1.3)])
    tried: list[PeakRetry] = []
    level, notes = settle_loudness(lambda: next(levels), tried.append, STYLE.render)
    assert level.true_peak == -1.3 and notes == []
    assert tried == STYLE.render.peak_retries[:2]


def test_settle_loudness_leaves_a_passing_file_alone() -> None:
    tried: list[PeakRetry] = []
    _, notes = settle_loudness(lambda: _level(-14.2, -1.2), tried.append, STYLE.render)
    assert tried == [] and notes == []


def test_settle_loudness_retries_a_file_that_is_too_quiet() -> None:
    levels = iter([_level(-15.6, -3.0), _level(-14.3, -1.6)])
    tried: list[PeakRetry] = []
    _, notes = settle_loudness(lambda: next(levels), tried.append, STYLE.render)
    assert len(tried) == 1 and notes == []


def test_settle_loudness_warns_when_every_setting_misses() -> None:
    tried: list[PeakRetry] = []
    _, notes = settle_loudness(lambda: _level(-14.0, 0.4), tried.append, STYLE.render)
    assert tried == STYLE.render.peak_retries
    assert len(notes) == 1 and "+0.4 dBTP" in notes[0]


FAST = STYLE.model_copy(deep=True)
FAST.render.final.preset = "ultrafast"  # same sizes and rates, quicker to encode


def _source(fps: float) -> MediaInfo:
    return MediaInfo(duration_s=10, width=1920, height=1080, fps=fps, video_codec="h264",
                     has_audio=True)


def test_output_format_choices_and_warnings() -> None:
    fmt, notes = output_format(STYLE, _source(30), None, None)
    assert (fmt.resolution, fmt.width, fmt.height, fmt.fps) == ("1080p", 1080, 1920, 30)
    assert notes == []
    fmt, _ = output_format(STYLE, _source(59.94006), "4K", "source")
    assert (fmt.width, fmt.height, fmt.fps) == (2160, 3840, 59.94)
    assert media.frame_rate(fmt.fps) == "60000/1001" and media.frame_rate(30.0) == "30"
    assert output_format(STYLE, _source(120), None, "source")[0].fps == 60
    assert output_format(STYLE, _source(59.8707), None, "source")[0].fps == 59.94  # phone VFR
    assert output_format(STYLE, _source(27.3), None, "source")[0].fps == 27.3  # nothing near
    assert output_format(STYLE, None, None, "source")[0].fps == STYLE.render.fallback_fps
    _, notes = output_format(STYLE, _source(30), "2k", "60")
    assert len(notes) == 1 and "repeats frames" in notes[0]
    with pytest.raises(StageError, match="no output size called '8k'"):
        output_format(STYLE, None, "8k", None)
    with pytest.raises(StageError, match="isn't a frame rate"):
        output_format(STYLE, None, None, "fast")
    with pytest.raises(StageError, match="at most 60"):
        output_format(STYLE, None, None, "120")


def test_2k_at_60_fps_has_its_size_rate_and_audio_in_step(
    speech_clip: Path, tmp_path: Path
) -> None:
    plan, framing = _plan()
    fmt, _ = output_format(FAST, media.probe(speech_clip), "2k", "60")
    out = tmp_path / "reel.mp4"
    result = render(tmp_path / "job", speech_clip, plan, framing, FAST, out, False, fmt=fmt)
    info = media.probe(out)
    assert (info.width, info.height) == (1440, 2560) and info.fps == pytest.approx(60)
    assert info.video_duration_s is not None and info.audio_duration_s is not None
    assert abs(info.video_duration_s - info.audio_duration_s) <= 1 / 60
    assert info.duration_s == pytest.approx(5.5, abs=0.1)
    assert result.output.fps == pytest.approx(60)
    assert any("1080p would look the same" in w for w in result.warnings)


def test_captions_sit_in_the_same_place_at_1080p_and_4k(
    speech_clip: Path, tmp_path: Path
) -> None:
    plan, framing = _plan()
    frames = []
    for name, size in [("1080p", (1080, 1920)), ("4k", (2160, 3840))]:
        fmt, _ = output_format(FAST, None, name, "30")
        out = tmp_path / f"{name}.mp4"
        render(tmp_path / name, speech_clip, plan, framing, FAST, out, False, fmt=fmt)
        info = media.probe(out)
        assert (info.width, info.height) == size and info.fps == pytest.approx(30)
        frames.append(media.grab_frame(out, 1.0, 270, 480).astype(int))
    small, big = frames
    caption_rows = slice(int(480 * 0.5), int(480 * 0.66))  # just above the bottom UI zone
    assert abs(small - big)[caption_rows].mean() < 2  # measured 0.2; other text: 7.3
    assert abs(small - big).mean() < 2


def test_preview_stays_at_most_30_fps(speech_clip: Path, tmp_path: Path) -> None:
    plan, framing = _plan()
    fmt, _ = output_format(FAST, None, "4k", "60")
    render(tmp_path / "job", speech_clip, plan, framing, FAST, tmp_path / "x.mp4", True, fmt=fmt)
    info = media.probe(tmp_path / "job" / "preview.mp4")
    assert (info.width, info.height) == (540, 960) and info.fps == pytest.approx(30)


def _square_clip(path: Path, size: str, box: int, audio: bool, rotate: bool = False) -> Path:
    """3 s of black with a white square in the middle (and a tone if `audio`)."""
    w, h = (int(v) for v in size.split("x"))
    src = path.with_name("plain-" + path.name) if rotate else path
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
           f"color=black:size={size}:rate=30:duration=3,drawbox=x={(w - box) // 2}"
           f":y={(h - box) // 2}:w={box}:h={box}:color=white:t=fill"]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=500:duration=3", "-c:a", "aac", "-shortest"]
    subprocess.run([*cmd, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    str(src)], check=True)
    if rotate:  # a phone held upright: stored landscape, tagged to turn 90 degrees
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-display_rotation", "90", "-i", str(src), "-c", "copy", str(path)],
                       check=True)
    return path


def _square_shape(frame: NDArray[np.uint8]) -> float:
    """Width / height of the white square in a frame."""
    ys, xs = np.nonzero(frame.min(axis=2) > 200)
    return float((xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1))


def test_mixed_sizes_rotation_and_silent_clips_render_without_stretching(
    tmp_path: Path,
) -> None:
    files = [
        _square_clip(tmp_path / "wide.mp4", "640x360", 80, audio=True),
        _square_clip(tmp_path / "phone.mp4", "640x360", 80, audio=True, rotate=True),
        _square_clip(tmp_path / "big.mp4", "1280x720", 160, audio=False),
    ]
    clips = [SourceClip(path=str(f), name=f.stem, hash="0" * 64, media=media.probe(f))
             for f in files]
    assert clips[1].media is not None and clips[1].media.rotation in (90, 270, -90)
    bounds = clip_bounds(clips)
    plan = EditPlan(segments=[Segment(start=0.5, end=2.5),
                              Segment(start=bounds[1][0] + 0.5, end=bounds[1][0] + 2.5),
                              Segment(start=bounds[2][0] + 0.5, end=bounds[2][0] + 2.0,
                                      kind="scene")],
                    captions=[])
    framing, _ = plan_job_framing(clips, bounds, plan, STYLE.framing, STYLE.safe_zone, None)
    result = render(tmp_path / "job", clips, plan, framing, FAST, tmp_path / "x.mp4", True)
    reel = tmp_path / "job" / "preview.mp4"
    info = media.probe(reel)
    assert (info.width, info.height) == (540, 960)
    assert info.duration_s == pytest.approx(5.5, abs=0.1) and result.warnings == []
    assert info.audio_duration_s == pytest.approx(5.5, abs=0.1)  # silence fills clip 3
    for t in (1.0, 3.0, 4.8):  # one frame from each clip
        assert _square_shape(media.grab_frame(reel, t, 540, 960)) == pytest.approx(1.0, abs=0.06)


def test_title_lines_are_balanced() -> None:
    assert _wrap_title("Winter evenings in Stuttgart", 18) == ["Winter evenings", "in Stuttgart"]
    assert _wrap_title("Stuttgart", 18) == ["Stuttgart"]
    assert _wrap_title("Stuttgart in winter", 22) == ["Stuttgart in winter"]
    assert _wrap_title("Geschwindigkeitsbegrenzungsschild am Markt", 18) == [
        "Geschwindigkeitsbegrenzungsschild", "am Markt"]


TITLES = ["Stuttgart", "Stuttgart in winter: a slow walk through the old town",
          "Geschwindigkeitsbegrenzungsschild am Marktplatz"]


@pytest.mark.parametrize("mood", ["serene", "crisp", "calm", "playful"])
def test_title_card_and_markers_stay_inside_the_safe_zone_at_every_resolution(mood: str) -> None:
    style = load_style(mood=mood)
    zone = safe_box(style.safe_zone)
    chunks = [chunk(0, 1, "Most people spend", "hours editing"),
              chunk(1, 2, "Geschwindigkeitsbegrenzung"), chunk(2, 3, "Hi")]
    layouts, _ = layout_captions(chunks, [Segment(start=0, end=3)], style, None, {0, 1, 2})
    boxes = [callout_box(lay, style.graphics) for lay in layouts]
    for text in TITLES:
        title = layout_title(text, style)
        assert title is not None and len(title.lines) <= 2
        boxes.append(title.box)
    for lay in layouts:  # an accent pop grows the caption from its bottom centre
        b, pop = lay.box, lay.pop
        half = (b.right - b.left) * pop / 2
        mid = (b.left + b.right) / 2
        assert mid - half >= zone.left - 0.5 and mid + half <= zone.right + 0.5
        assert b.bottom - (b.bottom - b.top) * pop >= zone.top
    for name, size in style.render.resolutions.items():
        k = size.width / 1080  # the canvas scales with the frame
        scaled_zone = type(zone)(zone.left * k, zone.top * k, zone.right * k, zone.bottom * k)
        for b in boxes:
            scaled = type(b)(b.left * k, b.top * k, b.right * k, b.bottom * k)
            assert inside(scaled, scaled_zone), (name, b)
    assert layout_title("   ", style) is None


def _bright_box(frame: NDArray[np.uint8]) -> tuple[float, float, float, float]:
    ys, xs = np.nonzero(frame.min(axis=2) > 200)
    h, w = frame.shape[:2]
    return xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h


SHORT_TITLE = FAST.model_copy(deep=True)
SHORT_TITLE.graphics.title_hold_ms = 1000  # gone by 1.7 s


def test_rendered_title_is_inside_the_safe_zone(red_then_blue: Path, tmp_path: Path) -> None:
    plan = EditPlan(segments=[Segment(start=0.5, end=3.0)], captions=[])
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    z = STYLE.safe_zone
    for preview in (True, False):
        out = tmp_path / "reel.mp4"
        result = render(tmp_path / "job", red_then_blue, plan, framing, SHORT_TITLE, out,
                        preview, title="Stuttgart in winter")
        frame = media.grab_frame(Path(result.output.path), 1.0, 270, 480)
        left, top, right, bottom = _bright_box(frame)
        assert left >= z.left - 0.01 and right <= 1 - z.right + 0.01
        assert top >= z.top - 0.01 and bottom <= 0.4
        late = media.grab_frame(Path(result.output.path), 2.3, 270, 480)
        assert not (late.min(axis=2) > 200).any()  # the title has faded out


def test_crossfade_shortens_the_render_and_keeps_audio_in_step(
    red_then_blue: Path, tmp_path: Path
) -> None:
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    for kind in ("crossfade", "dip"):
        plan = EditPlan(
            segments=[Segment(start=4.0, end=5.5), Segment(start=0.5, end=2.0)],
            captions=[chunk(4.0, 5.4, "Blue first"), chunk(0.6, 1.9, "then red")],
            hook=Segment(start=4.0, end=5.5),
            transitions=[Transition(after=0, kind=kind, duration_s=0.5)],
        )
        result = render(tmp_path / kind, red_then_blue, plan, framing, FAST,
                        tmp_path / "x.mp4", preview=True)
        reel = Path(result.output.path)
        info = media.probe(reel)
        assert info.duration_s == pytest.approx(2.5, abs=0.1) and result.warnings == []
        assert info.video_duration_s is not None and info.audio_duration_s is not None
        assert abs(info.video_duration_s - info.audio_duration_s) <= 0.05
        mid = media.grab_frame(reel, 1.25, 54, 96)[5, 27].astype(int)  # RGB, middle of the fade
        if kind == "crossfade":  # half blue, half red
            assert 60 < mid[0] < 200 and 60 < mid[2] < 200
        else:  # through black
            assert mid.max() < 110  # ffmpeg fadeblack: 86 of 252 at the middle
        ass = (tmp_path / kind / "captions.ass").read_text(encoding="utf-8")
        assert "Dialogue: 0,0:00:01.10," in ass  # "then red": 1.5 + 0.1 - 0.5 s overlap
        assert "Dialogue: 0,0:00:00.00,0:00:01.10," in ass  # "Blue first" makes way for it


def test_zoom_whip_and_blur_transitions_render(red_then_blue: Path, tmp_path: Path) -> None:
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    for kind in ("zoom", "whip", "blur"):
        plan = EditPlan(
            segments=[Segment(start=4.0, end=5.5), Segment(start=0.5, end=2.0)],
            captions=[chunk(4.0, 5.4, "Blue first"), chunk(0.6, 1.9, "then red")],
            hook=Segment(start=4.0, end=5.5),
            transitions=[Transition(after=0, kind=kind, duration_s=0.5)],
        )
        result = render(tmp_path / kind, red_then_blue, plan, framing, FAST,
                        tmp_path / "x.mp4", preview=True)
        info = media.probe(Path(result.output.path))
        assert info.duration_s == pytest.approx(2.5, abs=0.1)
        early = media.grab_frame(Path(result.output.path), 0.3, 54, 96)[5, 27].astype(int)
        late = media.grab_frame(Path(result.output.path), 2.2, 54, 96)[5, 27].astype(int)
        assert early[2] > 150 and late[0] > 150  # blue before, red after


def _luma_codes(video: Path, t: float) -> NDArray[np.uint8]:
    """The Y plane's raw codes at t (no range conversion): 16-235 in limited range."""
    out = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{t}", "-i", str(video), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], capture_output=True, check=True).stdout
    info = media.probe(video)
    return np.frombuffer(out[: info.width * info.height], dtype=np.uint8)


def test_full_range_phone_video_is_delivered_in_limited_range(
    full_range_clip: Path, tmp_path: Path
) -> None:
    source = media.probe(full_range_clip)
    assert (source.color_range, source.pix_fmt, source.bit_depth) == ("pc", "yuvj420p", 8)
    assert source.hdr == "none"
    assert _luma_codes(full_range_clip, 1.0).min() < 5  # full range: black near 0
    framing = Framing(source_width=640, source_height=360,
                      crop=CropBox(x=218, y=0, width=202, height=360))  # half black, half white
    plan = EditPlan(segments=[Segment(start=0.0, end=2.5)], captions=[])
    out = render(tmp_path / "job", full_range_clip, plan, framing, FAST, tmp_path / "r.mp4",
                 preview=False).output.path
    reel = media.probe(Path(out))
    assert (reel.pix_fmt, reel.color_range, reel.color_space) == ("yuv420p", "tv", "bt709")
    assert (reel.color_transfer, reel.color_primaries) == ("bt709", "bt709")
    codes = _luma_codes(Path(out), 1.0).reshape(1920, 1080)
    black, white = codes[:, :500], codes[:, 580:]  # away from the edge (scaler ringing)
    assert 14 <= int(black.min()) and int(black.max()) <= 18
    assert 233 <= int(white.min()) and int(white.max()) <= 237


def test_hdr_clip_is_tone_mapped_close_to_the_sdr_picture(
    sdr_and_pq: tuple[Path, Path], tmp_path: Path
) -> None:
    sdr, pq = sdr_and_pq
    info = media.probe(pq)
    assert (info.hdr, info.bit_depth) == ("pq", 10)
    framing = Framing(source_width=640, source_height=360,
                      crop=CropBox(x=218, y=0, width=202, height=360))
    plan = EditPlan(segments=[Segment(start=0.0, end=2.5)], captions=[])
    naive = FAST.model_copy(deep=True)
    naive.color.tonemap = "none"

    def picture(clip: Path, style: Style, name: str) -> NDArray[np.int64]:
        out = render(tmp_path / name, clip, plan, framing, style, tmp_path / f"{name}.mp4",
                     preview=True).output.path
        assert media.probe(Path(out)).color_transfer == "bt709"
        return media.grab_frame(Path(out), 1.0, 54, 96).astype(np.int64)

    want = picture(sdr, FAST, "sdr")
    mapped = np.abs(picture(pq, FAST, "mapped") - want).mean()
    washed = np.abs(picture(pq, naive, "naive") - want).mean()
    assert mapped < washed / 2, (mapped, washed)


def test_tone_map_filter_only_for_hdr() -> None:
    color = STYLE.color
    assert media.tonemap_filter("none", color) == ""
    assert "tonemap=tonemap=mobius" in media.tonemap_filter("hlg", color)
    assert media.tonemap_filter("pq", color.model_copy(update={"tonemap": "none"})) == ""
    assert media.tonemap_filter("pq", None) == ""


def test_grade_changes_the_picture(red_then_blue: Path, tmp_path: Path) -> None:
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    plan = EditPlan(segments=[Segment(start=3.5, end=5.0)], captions=[],
                    hook=Segment(start=3.5, end=5.0))
    grey = FAST.model_copy(deep=True)
    grey.grade.enabled, grey.grade.saturation = True, 0.0
    plain = render(tmp_path / "plain", red_then_blue, plan, framing, FAST, tmp_path / "p.mp4",
                   preview=True)
    graded = render(tmp_path / "grey", red_then_blue, plan, framing, grey, tmp_path / "g.mp4",
                    preview=True)
    before = media.grab_frame(Path(plain.output.path), 0.7, 54, 96)[48, 27].astype(int)
    after = media.grab_frame(Path(graded.output.path), 0.7, 54, 96)[48, 27].astype(int)
    assert before[2] - before[0] > 200 and abs(after[2] - after[0]) < 20  # blue turned grey


def test_baked_lut_looks_like_the_grade_it_was_baked_from(
    red_then_blue: Path, tmp_path: Path
) -> None:
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    plan = EditPlan(segments=[Segment(start=0.5, end=2.0)], captions=[],
                    hook=Segment(start=0.5, end=2.0))
    eq = FAST.model_copy(deep=True)
    eq.grade = load_style(mood="serene").grade.model_copy(update={"lut": "", "grain": 0})
    lut = eq.model_copy(deep=True)
    lut.grade.lut = str(tmp_path / "serene.cube")
    media.bake_grade_lut(eq.grade, Path(lut.grade.lut), 17)
    missing = eq.model_copy(deep=True)
    missing.grade.lut = str(tmp_path / "gone.cube")

    def picture(style: Style, name: str) -> tuple[NDArray[np.int64], list[str]]:
        result = render(tmp_path / name, red_then_blue, plan, framing, style,
                        tmp_path / f"{name}.mp4", preview=True)
        return (media.grab_frame(Path(result.output.path), 0.7, 54, 96).astype(np.int64),
                result.warnings)

    (want, _), (got, _), (fallback, notes) = (picture(eq, "eq"), picture(lut, "lut"),
                                               picture(missing, "missing"))
    assert np.abs(got - want).mean() < 3
    assert np.abs(fallback - want).mean() < 1 and any("gone.cube" in n for n in notes)


def test_grain_survives_the_final_encode(red_then_blue: Path, tmp_path: Path) -> None:
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    plan = EditPlan(segments=[Segment(start=3.5, end=5.0)], captions=[],
                    hook=Segment(start=3.5, end=5.0))
    grainy = FAST.model_copy(deep=True)
    grainy.grade.enabled, grainy.grade.grain = True, 4  # the moods' amount

    def frames(style: Style, name: str) -> list[NDArray[np.int64]]:
        out = Path(render(tmp_path / name, red_then_blue, plan, framing, style,
                          tmp_path / f"{name}.mp4", preview=False).output.path)
        return [_luma_codes(out, t).astype(np.int64) for t in (0.5, 0.8)]  # flat blue

    plain, grain = frames(FAST, "plain"), frames(grainy, "grain")
    assert np.abs(plain[0] - plain[1]).mean() < 0.3
    assert np.abs(grain[0] - grain[1]).mean() > 0.4  # a new pattern every frame (0.9 here)


def test_steadied_clip_shakes_less(shaky_clip: Path, tmp_path: Path) -> None:
    from reelbox.shots import camera_shake

    plan = EditPlan(segments=[Segment(start=0.5, end=3.5, kind="scene")], captions=[],
                    hook=Segment(start=0.5, end=3.5))

    def shake(name: str, steady: bool) -> float:
        job = tmp_path / name
        framing = Framing(source_width=640, source_height=360,
                          crop=CropBox(x=218, y=0, width=202, height=360))
        if steady:
            framing.stabilize = "stab/clip_0.trf"
            media.stab_detect(shaky_clip, job / framing.stabilize, STYLE.stabilize)
        out = Path(render(job, shaky_clip, plan, framing, FAST, tmp_path / f"{name}.mp4",
                          preview=True).output.path)
        frames = media.gray_frames(out, 0.3, 2.4, 10, 192)
        return float(np.mean(camera_shake(frames)))

    raw, steadied = shake("raw", False), shake("steady", True)
    assert steadied < raw / 3, (raw, steadied)


def test_missing_motion_file_asks_to_rerun_the_frame_stage(
    shaky_clip: Path, tmp_path: Path
) -> None:
    framing = Framing(source_width=640, source_height=360,
                      crop=CropBox(x=218, y=0, width=202, height=360), stabilize="stab/gone.trf")
    plan = EditPlan(segments=[Segment(start=0.5, end=3.5, kind="scene")], captions=[])
    with pytest.raises(StageError, match="--from frame"):
        render(tmp_path / "j", shaky_clip, plan, framing, FAST, tmp_path / "o.mp4", preview=True)


def test_accents_and_callouts_are_written_to_the_captions(tmp_path: Path) -> None:
    style = load_style(mood="crisp")
    style.graphics.accents_per_min = 4
    chunks = [chunk(0, 1, "Most people spend", "hours editing"), chunk(1, 2, "Was it hard?")]
    layouts, _ = layout_captions(chunks, [Segment(start=0, end=2)], style, None, {0})
    path = write_ass(layouts, style, tmp_path / "c.ass", emphasis={1},
                     accents=[Accent(chunk=0, line=1, word=1)])
    text = path.read_text(encoding="utf-8")
    assert "hours {\\1c&H0000D4FF&}editing{\\1c&H00FFFFFF&}" in text
    assert text.count("\\t(") == 2 and "\\fscx110" not in text
    assert text.count("\\p1") == 1  # one callout, on the question


def test_spoken_word_is_highlighted_one_event_per_word(tmp_path: Path) -> None:
    from reelbox.stages.render import caption_word_times

    style = load_style(mood="crisp")
    assert style.captions.highlight
    c = chunk(0.0, 1.5, "Big news", "today").model_copy(update={"word_starts": [0.1, 0.5, 1.0]})
    segments = [Segment(start=0, end=2)]
    layouts, _ = layout_captions([c], segments, style)
    times = caption_word_times([c], layouts, segments, None)
    assert times == {0: pytest.approx([0.1, 0.5, 1.0])}
    text = write_ass(layouts, style, tmp_path / "c.ass", word_times=times).read_text()
    events = [line for line in text.splitlines() if line.startswith("Dialogue: 0,")]
    lit = "{\\1c&H0000D4FF&}"
    assert len(events) == 3
    assert events[0].startswith("Dialogue: 0,0:00:00.00,0:00:00.50,")
    assert f"{lit}Big" in events[0] and f"{lit}news" in events[1] and f"{lit}today" in events[2]
    assert events[2].split(",")[2] == "0:00:01.50"
    plain = style.model_copy(deep=True)
    plain.captions.highlight = False
    text = write_ass(layouts, plain, tmp_path / "p.ass", word_times=times).read_text()
    assert text.count("Dialogue: 0,") == 1 and lit not in text


def test_word_times_only_when_text_and_words_match() -> None:
    from reelbox.contracts import EditPlan, Transcript, Word
    from reelbox.stages.plan import with_word_times

    words = [Word(text=t, start=s, end=s + 0.2, probability=0.9)
             for t, s in [("um", 0.0), ("Big", 0.3), ("news", 0.6)]]
    t = Transcript(language="en", language_probability=1, duration_s=2, backend="x", model="x",
                   words=words)
    plan = EditPlan(segments=[Segment(start=0, end=1)], captions=[
        chunk(0.3, 0.8, "Big news").model_copy(update={"word_indices": [1, 2]}),
        chunk(0.3, 0.8, "Big news").model_copy(update={"word_indices": [2]}),
    ])
    out = with_word_times(plan, t)
    assert out.captions[0].word_starts == [0.3, 0.6]
    assert out.captions[1].word_starts == []


def test_speech_pieces_are_matched_to_their_median_level(
    speech_clip: Path, tmp_path: Path
) -> None:
    import subprocess

    from reelbox.stages.render import match_levels

    quiet = tmp_path / "quiet.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(speech_clip), "-c:v", "copy",
                    "-af", "volume=-6dB", str(quiet)], check=True)

    def piece(path: Path) -> media.Piece:
        return media.Piece(path=path, has_audio=True, segments=[(0.0, 3.0)], crop=(0, 0, 2, 2))

    pieces = [piece(speech_clip), piece(quiet), piece(speech_clip)]
    gains = match_levels(pieces, [True, True, True], tmp_path, STYLE)
    assert gains[0] == 0.0 and gains[2] == 0.0
    assert gains[1] == pytest.approx(6.0, abs=0.6)
    assert match_levels(pieces, [True, False, True], tmp_path, STYLE) == [0.0, 0.0, 0.0]
    capped = STYLE.model_copy(deep=True)
    capped.render.level_match_max_db = 2
    assert match_levels(pieces, [True, True, True], tmp_path, capped)[1] == 2.0


def test_slow_motion_takes_every_source_frame_and_keeps_audio_in_step(
    fast_clip: Path, tmp_path: Path
) -> None:
    framing = Framing(
        source_width=320, source_height=180, crop=CropBox(x=110, y=0, width=100, height=180)
    )
    plan = EditPlan(segments=[Segment(start=0.5, end=2.0, kind="scene", speed=0.5)],
                    captions=[])
    style = FAST.model_copy(deep=True)
    style.render.preview_max_fps = 30
    result = render(tmp_path / "slow", fast_clip, plan, framing, style, tmp_path / "s.mp4",
                    preview=True)
    reel = Path(result.output.path)
    info = media.probe(reel)
    assert info.duration_s == pytest.approx(3.0, abs=0.07)  # 1.5 s at half speed
    assert info.video_duration_s is not None and info.audio_duration_s is not None
    assert abs(info.video_duration_s - info.audio_duration_s) <= 1 / 30 + 1e-3
    hashes = subprocess.run(["ffmpeg", "-v", "error", "-i", str(reel), "-map", "0:v",
                             "-f", "framemd5", "-"], capture_output=True, text=True, check=True)
    md5 = [line.rsplit(",", 1)[-1].strip() for line in hashes.stdout.splitlines()
           if line and not line.startswith("#")]
    assert len(md5) == pytest.approx(90, abs=2)
    assert all(a != b for a, b in zip(md5, md5[1:], strict=False))  # real frames, no repeats


def test_a_failed_gpu_encode_is_redone_on_the_cpu(red_then_blue: Path, tmp_path: Path) -> None:
    if media.nvenc_works():
        pytest.skip("this machine has a working NVENC: nothing falls back")
    framing = Framing(
        source_width=640, source_height=360, crop=CropBox(x=218, y=0, width=202, height=360)
    )
    plan = EditPlan(segments=[Segment(start=0.5, end=1.5)], captions=[])
    gpu = FAST.model_copy(deep=True)
    gpu.render.encoder = "nvenc"
    result = render(tmp_path / "gpu", red_then_blue, plan, framing, gpu, tmp_path / "g.mp4",
                    preview=True)
    assert any("GPU encoder failed" in w for w in result.warnings)
    assert media.probe(Path(result.output.path)).video_codec == "h264"
