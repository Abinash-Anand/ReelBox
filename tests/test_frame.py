import pytest

from reelbox.contracts import MediaInfo, StageError
from reelbox.stages.frame import center_crop, plan_framing


def media(w: int, h: int, rotation: int = 0) -> MediaInfo:
    return MediaInfo(duration_s=10, width=w, height=h, fps=30, rotation=rotation,
                     video_codec="h264", has_audio=True)


@pytest.mark.parametrize(
    ("w", "h"), [(1920, 1080), (1080, 1920), (1280, 720), (720, 1280), (1080, 1080), (1000, 3000)]
)
def test_center_crop_is_9_16_inside_frame_and_centred(w: int, h: int) -> None:
    c = center_crop(w, h)
    assert c.width % 2 == 0 and c.height % 2 == 0
    assert c.width / c.height == pytest.approx(9 / 16, abs=0.01)
    assert c.x + c.width <= w and c.y + c.height <= h
    assert abs((c.x + c.width / 2) - w / 2) <= 2 and abs((c.y + c.height / 2) - h / 2) <= 2


def test_landscape_uses_full_height() -> None:
    c = center_crop(1920, 1080)
    assert (c.width, c.height, c.x, c.y) == (606, 1080, 656, 0)


def test_portrait_phone_video_keeps_whole_frame() -> None:
    c = center_crop(1080, 1920)
    assert (c.x, c.y, c.width, c.height) == (0, 0, 1080, 1920)


def test_rotated_phone_video_is_treated_as_portrait() -> None:
    f = plan_framing(media(1920, 1080, rotation=90))
    assert (f.source_width, f.source_height) == (1080, 1920)
    assert f.crop.height == 1920


def test_tiny_video_is_refused() -> None:
    with pytest.raises(StageError, match="pixels"):
        plan_framing(media(8, 8))
