"""Maps source seconds to output seconds once segments are cut and joined."""

from __future__ import annotations

from collections.abc import Sequence

from reelbox.contracts import Segment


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
