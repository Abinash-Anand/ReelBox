"""Where the 9:16 crop box is at any source time. Shared by the frame and render stages."""

from __future__ import annotations

from bisect import bisect_right

from reelbox.contracts import CropBox, FacePoint, Framing, Zoom


def _even(n: float) -> int:
    return max(2, int(round(n)) // 2 * 2)


def zoom_at(zooms: list[Zoom], t: float) -> float:
    """Zoom factor at t, ramping in and out linearly."""
    for z in zooms:
        if z.start <= t <= z.end:
            ramp = min(z.ramp_s, (z.end - z.start) / 2)
            if ramp <= 0:
                return z.scale
            k = min((t - z.start) / ramp, (z.end - t) / ramp, 1.0)
            return 1.0 + (z.scale - 1.0) * k
    return 1.0


def face_at(path: list[FacePoint], t: float) -> tuple[float, float]:
    """Face centre at t, interpolated between path points (held at the ends)."""
    times = [p.t for p in path]
    i = bisect_right(times, t)
    if i == 0:
        return path[0].x, path[0].y
    if i == len(path):
        return path[-1].x, path[-1].y
    a, b = path[i - 1], path[i]
    k = (t - a.t) / (b.t - a.t) if b.t > a.t else 0.0
    return a.x + (b.x - a.x) * k, a.y + (b.y - a.y) * k


def crop_at(framing: Framing, t: float, with_zooms: bool = True) -> CropBox:
    """Crop box at source time t. Render uses with_zooms=False (constant size; zooms are
    applied afterwards around the face's target point, which keeps the face still)."""
    scale = framing.base_scale * (zoom_at(framing.zooms, t) if with_zooms else 1.0)
    base = framing.crop
    w = min(_even(base.width / scale), framing.source_width)
    h = min(_even(base.height / scale), framing.source_height)
    if framing.path:
        fx, fy = face_at(framing.path, t)
        x = fx - w / 2
        y = fy - framing.face_target_y * h
    else:
        x = base.x + (base.width - w) / 2
        y = base.y + (base.height - h) / 2
    x = min(max(x, 0.0), framing.source_width - w)
    y = min(max(y, 0.0), framing.source_height - h)
    # floor to even pixels: never past the frame edge, and yuv420 friendly
    return CropBox(x=int(x) // 2 * 2, y=int(y) // 2 * 2, width=w, height=h)
