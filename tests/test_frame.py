import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from reelbox.config import load_style
from reelbox.contracts import (
    CaptionChunk,
    ClipShots,
    EditPlan,
    Framing,
    JobFraming,
    MediaInfo,
    Segment,
    Shots,
    ShotSample,
    SourceClip,
    StageError,
    Zoom,
)
from reelbox.cues import plan_zooms
from reelbox.geometry import crop_at
from reelbox.stages.frame import (
    Face,
    center_crop,
    plan_framing,
    plan_job_framing,
    smooth_path,
    stabilize_clips,
    steady_pairs,
    used_shake,
)

STYLE = load_style(Path("config/style.yaml"))
FR, ZONE, MO = STYLE.framing, STYLE.safe_zone, STYLE.motion
PLAN = EditPlan(segments=[Segment(start=0, end=8)], captions=[])


def media(w: int, h: int, rotation: int = 0, duration: float = 8) -> MediaInfo:
    return MediaInfo(duration_s=duration, width=w, height=h, fps=30, rotation=rotation,
                     video_codec="h264", has_audio=True)


@pytest.fixture(scope="module")
def landscape(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("frame") / "wide.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=30:duration=8", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


class ScriptedDetector:
    """Returns faces from a function of the frame number (frames come at FR.sample_fps)."""

    def __init__(self, where) -> None:  # type: ignore[no-untyped-def]
        self.where, self.n = where, 0

    def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
        h, w = frame.shape[:2]
        spot = self.where(self.n / FR.sample_fps)
        self.n += 1
        if spot is None:
            return []
        fx, fy = spot  # fractions of the frame
        return [Face(x=fx * w, y=fy * h, w=0.1 * w, h=0.18 * h, score=0.95)]


def output_face_position(framing, t: float, fx: float, fy: float) -> tuple[float, float]:  # type: ignore[no-untyped-def]
    box = crop_at(framing, t, with_zooms=False)
    ox = (fx * framing.source_width - box.x) / box.width
    return ox, (fy * framing.source_height - box.y) / box.height


def test_face_moving_across_is_followed_and_kept_out_of_ui_zones(landscape: Path) -> None:
    def where(t: float) -> tuple[float, float]:
        return 0.25 + 0.5 * t / 8, 0.45  # walks from left to right over 8 s

    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE, ScriptedDetector(where))
    f = result.framing
    assert f.method == "face" and result.warnings == []
    times = [i / 4 for i in range(33)]
    good = 0
    for t in times:
        fx, fy = where(t)
        ox, oy = output_face_position(f, t, fx, fy)
        if 0 <= ox <= 1 - ZONE.right and ZONE.top * 0 <= oy <= 1 - ZONE.bottom:
            good += 1
    assert good / len(times) >= 0.95  # SPEC acceptance 7


def test_no_face_falls_back_to_centre_crop_with_warning(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                          ScriptedDetector(lambda t: None))
    assert result.framing.method == "center" and result.framing.path == []
    assert "centre crop" in result.warnings[0]


def test_short_gaps_in_detection_are_filled(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                          ScriptedDetector(lambda t: None if 3 <= t < 4 else (0.5, 0.4)))
    assert result.framing.method == "face"
    assert all(abs(p.x - 640) < 5 for p in result.framing.path)


def test_low_face_is_lifted_with_a_small_zoom(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                          ScriptedDetector(lambda t: (0.5, 0.72)))
    f = result.framing
    assert 1.0 < f.base_scale <= FR.max_scale
    _, oy = output_face_position(f, 2.0, 0.5, 0.72)
    assert oy <= 1 - ZONE.bottom


def test_small_head_moves_do_not_move_the_frame() -> None:
    times = [i / 5 for i in range(40)]
    xs = [500.0 + (8 if i % 2 else -8) for i in range(40)]  # 16 px jitter, crop 404 wide
    path = smooth_path(times, xs, [300.0] * 40, 404, FR)
    assert max(p.x for p in path) - min(p.x for p in path) < 1


def test_big_move_is_speed_limited() -> None:
    times = [i / 5 for i in range(20)]
    xs = [200.0] * 5 + [900.0] * 15
    path = smooth_path(times, xs, [300.0] * 20, 404, FR)
    steps = [b.x - a.x for a, b in zip(path, path[1:], strict=False)]
    assert max(steps) <= FR.max_speed * 404 * 0.2 + 1e-6
    assert path[-1].x > 800


def test_zooms_at_sentence_starts_are_spaced() -> None:
    chunks = [CaptionChunk(start=i * 2.0, end=i * 2.0 + 1.9, lines=[f"Point {i}."],
                           word_indices=[i]) for i in range(10)]
    plan = EditPlan(segments=[Segment(start=0, end=20)], captions=chunks)
    zooms = plan_zooms(plan, MO)
    assert zooms and zooms[0].start == 0
    gaps = [b.start - a.start for a, b in zip(zooms, zooms[1:], strict=False)]
    assert all(g >= MO.zoom_every_s for g in gaps)
    off = plan_zooms(plan, MO.model_copy(update={"zoom_scale_min": 1.0, "zoom_scale_max": 1.0}))
    assert off == []


@pytest.mark.parametrize(
    ("w", "h"), [(1920, 1080), (1080, 1920), (1280, 720), (720, 1280), (1080, 1080), (1000, 3000)]
)
def test_center_crop_is_9_16_inside_frame_and_centred(w: int, h: int) -> None:
    c = center_crop(w, h)
    assert c.width % 2 == 0 and c.height % 2 == 0
    assert c.width / c.height == pytest.approx(9 / 16, abs=0.01)
    assert c.x + c.width <= w and c.y + c.height <= h


def test_rotated_phone_video_is_treated_as_portrait(landscape: Path) -> None:
    f = plan_framing(media(1920, 1080, rotation=90), landscape, PLAN, FR, ZONE, None).framing
    assert (f.source_width, f.source_height) == (1080, 1920) and f.crop.height == 1920


def test_tiny_video_is_refused(landscape: Path) -> None:
    with pytest.raises(StageError, match="pixels"):
        plan_framing(media(8, 8), landscape, PLAN, FR, ZONE, None)


FACE_PHOTO_URL = "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/lena.jpg"


@pytest.mark.slow
def test_real_yunet_follows_a_moving_face(tmp_path: Path) -> None:
    """A public OpenCV sample photo slides left to right; the crop must follow it."""
    import urllib.request

    from reelbox.stages.frame import YuNetDetector

    photo = tmp_path / "face.jpg"
    try:
        urllib.request.urlretrieve(FACE_PHOTO_URL, photo)
    except OSError as err:
        pytest.skip(f"test photo unavailable: {err}")
    video = tmp_path / "moving.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=gray:size=1280x720:rate=30:duration=8", "-loop", "1", "-i", str(photo),
         "-filter_complex",
         "[1:v]scale=-2:360[f];[0:v][f]overlay=x='-60+100*t':y=120:shortest=1",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )
    detector = YuNetDetector(Path(STYLE.base_dir) / FR.face_model, FR.min_confidence)
    result = plan_framing(media(1280, 720), video, PLAN, FR, ZONE, detector)
    f = result.framing
    assert f.method == "face", result.warnings
    start, end = crop_at(f, 0.5, with_zooms=False), crop_at(f, 7.5, with_zooms=False)
    assert end.x - start.x > 300  # the crop moved right with the face


class TinyFaces:
    """A distant passer-by: a confident face only a few pixels tall, moving around."""

    def __init__(self) -> None:
        self.n = 0

    def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
        h, w = frame.shape[:2]
        self.n += 1
        return [Face(x=(0.2 + 0.05 * (self.n % 10)) * w, y=0.5 * h, w=0.01 * w, h=0.02 * h,
                     score=0.95)]


def test_faces_under_min_face_px_give_the_steady_fallback(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE, TinyFaces())
    assert result.framing.method == "center" and result.framing.path == []
    assert crop_at(result.framing, 1.0) == crop_at(result.framing, 6.0)  # no jitter
    assert "found in only 0%" in result.warnings[0]


def test_each_clip_is_framed_on_its_own(landscape: Path) -> None:
    clips = [
        SourceClip(path=str(landscape), name="a", hash="a" * 64, media=media(1280, 720)),
        SourceClip(path=str(landscape), name="b", hash="b" * 64,
                   media=media(1280, 720, rotation=90)),
        SourceClip(path=str(landscape), name="c", hash="c" * 64, media=media(1280, 720)),
    ]
    bounds = [(0.0, 8.0), (8.0, 16.0), (16.0, 24.0)]
    plan = EditPlan(
        segments=[Segment(start=0.5, end=7.5), Segment(start=9.0, end=15.0, kind="scene")],
        captions=[CaptionChunk(start=1.0, end=3.0, lines=["Hi."], word_indices=[0])],
    )
    calls: list[int] = []

    class Counting(ScriptedDetector):
        def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
            calls.append(1)
            return super().detect(frame)

    framing, warnings = plan_job_framing(clips, bounds, plan, FR, ZONE,
                                         Counting(lambda t: (0.5, 0.4)), MO)
    a, b, c = framing.clips
    assert a.method == "face" and a.path[0].t == pytest.approx(0.0)
    assert b.method == "face" and b.path[0].t == pytest.approx(8.0)  # joined time
    assert (b.source_width, b.source_height) == (720, 1280)  # the phone clip stands upright
    assert c.method == "center" and c.path == []  # not in the plan: no face search
    assert [z.start for z in a.zooms] == [1.0] and b.zooms == [] and c.zooms == []
    assert len(calls) == 2 * 8 * FR.sample_fps


def _drift_plan() -> tuple[EditPlan, list[tuple[float, float]]]:
    bounds = [(0.0, 30.0), (30.0, 60.0)]
    segments = [Segment(start=1.0, end=9.0), Segment(start=9.5, end=20.0),  # one piece
                Segment(start=31.0, end=37.0, kind="scene"), Segment(start=40.0, end=58.0)]
    return EditPlan(segments=segments, captions=[]), bounds


def test_serene_drift_stays_within_its_range() -> None:
    from reelbox.stages.frame import plan_drifts

    serene = load_style(mood="serene").motion
    plan, bounds = _drift_plan()
    drifts = plan_drifts(plan, bounds, 0, False, serene)
    drifts += plan_drifts(plan, bounds, 1, False, serene)
    assert drifts
    for d in drifts:
        for scale in (d.scale_from, d.scale_to):
            assert serene.drift_scale_min - 1e-9 <= scale <= serene.drift_scale_max + 1e-9
        rate = abs(d.scale_to - d.scale_from) / (d.end - d.start)
        assert rate <= serene.drift_speed + 1e-6
    # continuous across the cut inside a piece: the next drift starts where the last ended
    first_piece = [d for d in drifts if d.start < 20.0]
    for a, b in zip(first_piece, first_piece[1:], strict=False):
        assert b.scale_from == pytest.approx(a.scale_to, abs=1e-6)
    # "scenery" moves only scenes and centre-cropped clips
    scenery = serene.model_copy(update={"drift": "scenery"})
    only = plan_drifts(plan, bounds, 1, False, scenery)
    assert only and all(31.0 <= d.start < 37.0 for d in only)
    assert plan_drifts(plan, bounds, 0, False, serene.model_copy(update={"drift": "off"})) == []


def test_crisp_micro_zooms_stay_within_their_range() -> None:
    crisp = load_style(mood="crisp").motion
    texts = ["Here is the plan.", "Why does it work?", "It saves 30 minutes.", "That is all.",
             "We ship it today!", "Then we rest."]
    chunks = [CaptionChunk(start=i * 5.0, end=i * 5.0 + 4.0, lines=[t], word_indices=[i])
              for i, t in enumerate(texts)]
    plan = EditPlan(segments=[Segment(start=0, end=30)], captions=chunks, emphasis=[1, 2, 4])
    zooms = plan_zooms(plan, crisp)
    assert len(zooms) >= 4
    assert all(crisp.zoom_scale_min <= z.scale <= crisp.zoom_scale_max for z in zooms)
    assert all(1.08 <= z.scale <= 1.14 for z in zooms)
    by_start = {z.start: z.scale for z in zooms}
    assert by_start[5.0] == crisp.zoom_scale_max and by_start[0.0] == crisp.zoom_scale_min


def test_a_small_face_gets_a_gentle_base_zoom(landscape: Path) -> None:
    from reelbox.contracts import CropBox
    from reelbox.stages.frame import size_scale

    crop = CropBox(x=0, y=0, width=1080, height=1920)
    assert size_scale([0.03 * 1920] * 9, crop, FR) == FR.max_scale  # tiny: capped
    assert size_scale([0.05 * 1920] * 9, crop, FR) == pytest.approx(FR.min_face_share / 0.05)
    assert size_scale([0.2 * 1920] * 9, crop, FR) == 1.0  # big enough
    assert size_scale([], crop, FR) == 1.0
    assert size_scale([10.0], crop, FR.model_copy(update={"min_face_share": 0.0})) == 1.0

    class Small(ScriptedDetector):
        def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
            return [f.__class__(x=f.x, y=f.y, w=f.w / 4, h=f.h / 4, score=f.score)
                    for f in super().detect(frame)]

    near = FR.model_copy(update={"min_face_px": 10})  # 32 px faces aren't passers-by here
    result = plan_framing(media(1280, 720), landscape, PLAN, near, ZONE,
                          Small(lambda t: (0.5, 0.35)))
    assert result.framing.base_scale > 1.0  # 4.5% of the height -> zoomed in


def _steady_job(clip: Path, method: str = "center") -> tuple[JobFraming, list[SourceClip]]:
    from reelbox import media as av

    info = av.probe(clip)
    framing = JobFraming(clips=[Framing(source_width=640, source_height=360,
                                        crop=center_crop(640, 360), method=method)])
    return framing, [SourceClip(path=str(clip), name="s", hash="s" * 64, media=info)]


def test_shaky_centre_crop_clip_is_steadied(shaky_clip: Path, tmp_path: Path) -> None:
    framing, clips = _steady_job(shaky_clip)
    plan = EditPlan(segments=[Segment(start=0.5, end=3.5, kind="scene")], captions=[])
    stabilize_clips(framing, clips, [(0.0, 4.0)], plan, None, STYLE.shots, STYLE.stabilize,
                    tmp_path)
    steadied = framing.clips[0]
    assert steadied.shake is not None and steadied.shake > STYLE.stabilize.shake_threshold
    assert steadied.stabilize.startswith("stab/") and (tmp_path / steadied.stabilize).is_file()
    made = (tmp_path / steadied.stabilize).stat().st_mtime_ns
    stabilize_clips(framing, clips, [(0.0, 4.0)], plan, None, STYLE.shots, STYLE.stabilize,
                    tmp_path)
    assert (tmp_path / steadied.stabilize).stat().st_mtime_ns == made  # kept, not redone


def test_face_tracked_unused_and_steady_clips_are_left_as_shot(
    shaky_clip: Path, landscape: Path, tmp_path: Path
) -> None:
    plan = EditPlan(segments=[Segment(start=0.5, end=3.5, kind="scene")], captions=[])
    face, clips = _steady_job(shaky_clip, method="face")
    stabilize_clips(face, clips, [(0.0, 4.0)], plan, None, STYLE.shots, STYLE.stabilize,
                    tmp_path)
    assert (face.clips[0].shake, face.clips[0].stabilize) == (None, "")
    unused, clips = _steady_job(shaky_clip)
    later = EditPlan(segments=[Segment(start=5.0, end=6.0, kind="scene")], captions=[])
    stabilize_clips(unused, clips, [(0.0, 4.0)], later, None, STYLE.shots, STYLE.stabilize,
                    tmp_path)
    assert unused.clips[0].stabilize == ""
    steady, clips = _steady_job(shaky_clip)
    calm = Shots(clips=[ClipShots(clip=0, samples=[ShotSample(t=t / 10, shake=0.05)
                                                   for t in range(40)])])
    stabilize_clips(steady, clips, [(0.0, 4.0)], plan, calm, STYLE.shots, STYLE.stabilize,
                    tmp_path)
    assert (steady.clips[0].shake, steady.clips[0].stabilize) == (0.05, "")
    assert not (tmp_path / "stab").exists()


def test_used_shake_counts_only_planned_seconds() -> None:
    plan = EditPlan(segments=[Segment(start=1.0, end=2.0, kind="scene")], captions=[])
    samples = [ShotSample(t=t / 10, shake=5.0 if t < 10 else 1.0) for t in range(30)]
    assert used_shake(samples, plan, 0.0, 3.0) == pytest.approx(1.0)
    assert used_shake(samples, plan, 3.0, 6.0) is None


class PeopleDetector:
    """Faces at fixed x fractions (y 0.4); `sizes` are face widths as a share of the frame
    width; `two_until` (share of the clip) limits the second face to the start."""

    def __init__(self, xs: list[float], sizes: list[float], two_until: float = 1.0) -> None:
        self.xs, self.sizes, self.two_until, self.n = xs, sizes, two_until, 0

    def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
        h, w = frame.shape[:2]
        t = self.n / FR.sample_fps / 8.0
        self.n += 1
        faces = [Face(x=x * w, y=0.4 * h, w=s * w, h=s * w, score=0.95)
                 for x, s in zip(self.xs, self.sizes, strict=True)]
        return faces if t < self.two_until else faces[:1]


def _box_x(framing: Framing, t: float) -> tuple[float, float]:
    box = crop_at(framing, t)
    return box.x / framing.source_width, (box.x + box.width) / framing.source_width


def test_two_people_are_framed_together(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                          PeopleDetector([0.42, 0.58], [0.1, 0.09]))
    framing = result.framing
    assert framing.method == "group" and framing.base_scale == 1.0 and not result.warnings
    for t in (0.5, 4.0, 7.5):
        left, right = _box_x(framing, t)
        assert left <= 0.42 - 0.05 and right >= 0.58 + 0.045  # both whole faces inside
        assert abs((left + right) / 2 - 0.5) < 0.01


def test_passer_by_and_brief_second_faces_keep_the_speaker_framing(landscape: Path) -> None:
    small = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                         PeopleDetector([0.3, 0.7], [0.1, 0.05]))  # a quarter of the area
    assert small.framing.method == "face"
    brief = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                         PeopleDetector([0.3, 0.7], [0.1, 0.1], two_until=0.2))
    assert brief.framing.method == "face"
    off = FR.model_copy(update={"two_face_ratio": 0.0})
    assert plan_framing(media(1280, 720), landscape, PLAN, off, ZONE,
                        PeopleDetector([0.42, 0.58], [0.1, 0.09])).framing.method == "face"


def test_people_too_far_apart_get_the_middle_and_a_warning(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                          PeopleDetector([0.2, 0.8], [0.1, 0.1]))
    assert result.framing.method == "group" and "too far apart" in result.warnings[0]
    left, right = _box_x(result.framing, 4.0)
    assert abs((left + right) / 2 - 0.5) < 0.01


def test_punch_ins_on_two_people_are_capped_to_keep_both(landscape: Path) -> None:
    zooms = [Zoom(start=1.0, end=3.0, scale=1.2, ramp_s=0.3)]
    tight = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                         PeopleDetector([0.42, 0.58], [0.1, 0.09]), zooms=zooms).framing
    room = (720 * 9 / 16) / ((0.63 - 0.37) * 1280 + 2 * FR.group_margin * 720 * 9 / 16)
    assert len(tight.zooms) == 1 and tight.zooms[0].scale == pytest.approx(room, abs=0.02)
    wide = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE,
                        PeopleDetector([0.2, 0.8], [0.1, 0.1]), zooms=zooms).framing
    assert wide.zooms == []


class CrowdDetector:
    """The speaker at x 0.5, plus a different passer-by every sample, as big as them."""

    def __init__(self) -> None:
        self.n = 0

    def detect(self, frame: NDArray[np.uint8]) -> list[Face]:
        h, w = frame.shape[:2]
        other = [0.15, 0.85, 0.3, 0.7, 0.2][self.n % 5]
        self.n += 1
        return [Face(x=0.5 * w, y=0.4 * h, w=0.1 * w, h=0.1 * w, score=0.95),
                Face(x=other * w, y=0.4 * h, w=0.1 * w, h=0.1 * w, score=0.9)]


def test_crowd_faces_passing_by_are_not_a_second_person(landscape: Path) -> None:
    result = plan_framing(media(1280, 720), landscape, PLAN, FR, ZONE, CrowdDetector())
    assert result.framing.method == "face"


def test_steady_pairs_keep_only_long_steady_runs() -> None:
    steady = (100.0, 400.0, 50.0, 60.0)
    jump = (100.0, 700.0, 50.0, 60.0)  # the gap grew by 5 face widths
    need = round(FR.group_min_run_s * FR.sample_fps)
    pairs = [steady] * need + [jump] + [steady] * (need - 1) + [None, steady]
    kept = steady_pairs(pairs, FR)
    assert kept[:need] == [steady] * need
    assert all(p is None for p in kept[need:])
