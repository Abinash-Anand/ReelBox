"""Stage 4: choose the 9:16 crop of the source (framing.json).

M3: a fixed centre crop. M4 replaces it with face-aware framing and zooms.
"""

from __future__ import annotations

from reelbox.contracts import CropBox, Framing, MediaInfo, StageError

FRAMING_FILE = "framing.json"
TARGET_W, TARGET_H = 9, 16


def _even(n: float) -> int:
    return max(2, int(n) // 2 * 2)


def upright_size(media: MediaInfo) -> tuple[int, int]:
    """Frame size as the viewer sees it; ffmpeg applies phone rotation when decoding."""
    if media.rotation in (90, 270):
        return media.height, media.width
    return media.width, media.height


def center_crop(width: int, height: int) -> CropBox:
    if width * TARGET_H > height * TARGET_W:  # wider than 9:16: use full height
        h = _even(height)
        w = _even(h * TARGET_W / TARGET_H)
    else:  # narrower or equal: use full width
        w = _even(width)
        h = _even(min(height, w * TARGET_H / TARGET_W))
        w = _even(min(width, h * TARGET_W / TARGET_H))
    return CropBox(x=_even((width - w) / 2) if width > w else 0,
                   y=_even((height - h) / 2) if height > h else 0, width=w, height=h)


def plan_framing(media: MediaInfo) -> Framing:
    width, height = upright_size(media)
    if width < 16 or height < 16:
        raise StageError(f"The video is only {width}x{height} pixels.", "Use a real recording.")
    return Framing(
        source_width=width, source_height=height, crop=center_crop(width, height), method="center"
    )
