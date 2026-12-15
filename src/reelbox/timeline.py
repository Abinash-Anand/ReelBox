"""Maps source seconds to output seconds once segments are cut and joined."""

from __future__ import annotations

from collections.abc import Sequence

from reelbox.contracts import Segment, SourceClip


def to_output(segments: Sequence[Segment], t: float, not_before: float | None = None) -> float:
    """Output time of source time `t`. Times inside a removed gap map to where the cut is.

    Segments are in output order, which need not be source order (a hook moved to the front).
    A time on a cut shared by two segments maps to the first match at or after `not_before`,
    so an end time can be kept after its start time.
    """
    offsets: list[float] = []
    total = 0.0
    for seg in segments:
        offsets.append(total)
        total += seg.duration
    inside = [off + (t - seg.start) for seg, off in zip(segments, offsets, strict=True)
              if seg.start <= t <= seg.end]
    if not_before is not None:
        for value in inside:
            if value >= not_before - 1e-9:
                return value
        # Just past a segment's end (e.g. after cuts are snapped to frames): its end.
        ends = [off + seg.duration for seg, off in zip(segments, offsets, strict=True)
                if seg.end <= t and off + seg.duration >= not_before - 1e-9]
        if ends:
            return min(ends)
    if inside:
        return inside[0]
    later = [(seg.start, off) for seg, off in zip(segments, offsets, strict=True) if seg.start > t]
    if later:  # in a gap: where the next kept source moment plays
        return min(later)[1]
    if not segments:
        return 0.0
    last = max(range(len(segments)), key=lambda i: segments[i].end)
    return offsets[last] + segments[last].duration


def output_duration(segments: Sequence[Segment]) -> float:
    return sum(s.duration for s in segments)


def to_source(segments: Sequence[Segment], t_out: float) -> float:
    """Source time shown at output time t_out (the inverse of to_output)."""
    offset = 0.0
    for seg in segments:
        if t_out < offset + seg.duration:  # a cut point shows the next segment
            return seg.start + max(0.0, t_out - offset)
        offset += seg.duration
    return segments[-1].end if segments else t_out


# Joined source timeline: clip k covers bounds[k] = (start, end); start = the earlier clips' length.
Bounds = Sequence[tuple[float, float]]
_EDGE = 1e-6


def clip_bounds(clips: Sequence[SourceClip]) -> list[tuple[float, float]]:
    """(start, end) of each clip on the joined timeline, from ingest's media lengths."""
    bounds, start = [], 0.0
    for clip in clips:
        length = clip.media.duration_s if clip.media else 0.0
        bounds.append((start, start + length))
        start += length
    return bounds


def clip_at(bounds: Bounds, t: float) -> int:
    """Index of the clip playing at joined time t (a boundary belongs to the later clip)."""
    for k, (_, end) in enumerate(bounds):
        if t < end - _EDGE:
            return k
    return len(bounds) - 1


def to_local(bounds: Bounds, t: float) -> tuple[int, float]:
    """(clip index, seconds into that clip) for joined time t."""
    k = clip_at(bounds, t)
    return k, max(0.0, t - bounds[k][0])


def to_joined(bounds: Bounds, k: int, local: float) -> float:
    return bounds[k][0] + local


def split_at_clips(segments: Sequence[Segment], bounds: Bounds,
                   min_length: float = 0.0) -> list[Segment]:
    """Cut segments that run across a clip boundary into one piece per clip (order kept).
    Pieces shorter than `min_length` are left out."""
    out: list[Segment] = []
    for seg in segments:
        start = seg.start
        for _, end in bounds:
            if start < end - _EDGE < seg.end:
                if end - start >= min_length:
                    out.append(seg.model_copy(update={"start": start, "end": end}))
                start = end
        if seg.end - start >= max(min_length, _EDGE):
            out.append(seg.model_copy(update={"start": start, "end": seg.end}))
    return out
