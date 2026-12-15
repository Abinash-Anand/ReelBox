import pytest

from reelbox.contracts import CropBox, FacePoint, Framing, Segment, Zoom
from reelbox.geometry import crop_at, face_at, zoom_at
from reelbox.timeline import to_output, to_source

BASE = CropBox(x=656, y=0, width=606, height=1080)


def framing(**kw: object) -> Framing:
    return Framing(source_width=1920, source_height=1080, crop=BASE, **kw)  # type: ignore[arg-type]


def test_zoom_ramps_in_and_out() -> None:
    z = [Zoom(start=1, end=3, scale=1.1, ramp_s=0.5)]
    assert zoom_at(z, 0.5) == 1.0
    assert zoom_at(z, 1.25) == pytest.approx(1.05)
    assert zoom_at(z, 2.0) == pytest.approx(1.1)
    assert zoom_at(z, 2.9) == pytest.approx(1.02)


def test_face_path_interpolates_and_holds_ends() -> None:
    path = [FacePoint(t=1, x=100, y=200), FacePoint(t=2, x=300, y=200)]
    assert face_at(path, 0) == (100, 200)
    assert face_at(path, 1.5) == (200, 200)
    assert face_at(path, 9) == (300, 200)


def test_crop_follows_face_and_stays_in_frame() -> None:
    f = framing(method="face", face_target_y=0.38,
                path=[FacePoint(t=0, x=400, y=500), FacePoint(t=4, x=1900, y=500)])
    left, right = crop_at(f, 0), crop_at(f, 4)
    assert left.x == 96 and left.width == 606  # face centred: 400 - 303 -> 97 -> even
    assert right.x + right.width <= 1920 and right.x == 1920 - 606
    for t in (0, 1, 2, 3, 4):
        c = crop_at(f, t)
        assert c.x >= 0 and c.y >= 0 and c.x + c.width <= 1920 and c.y + c.height <= 1080


def test_zoom_shrinks_box_and_keeps_face_at_target_height() -> None:
    f = framing(method="face", face_target_y=0.38, base_scale=1.2,
                path=[FacePoint(t=0, x=960, y=400)])
    c = crop_at(f, 0)
    assert c.height == 900 and c.width == 504
    assert (400 - c.y) / c.height == pytest.approx(0.38, abs=0.01)
    # a low face can only go as high as the frame allows (box clamped to the bottom)
    low = crop_at(f.model_copy(update={"path": [FacePoint(t=0, x=960, y=1000)]}), 0)
    assert low.y + low.height == 1080


def test_centre_method_without_path_is_the_m3_crop() -> None:
    assert crop_at(framing(), 3) == BASE


def test_to_source_inverts_to_output() -> None:
    segs = [Segment(start=1, end=2), Segment(start=5, end=7)]
    for t in (1.0, 1.5, 5.0, 6.5):
        assert to_source(segs, to_output(segs, t)) == pytest.approx(t)
