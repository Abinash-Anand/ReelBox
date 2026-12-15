"""Maps source seconds to output seconds once segments are cut and joined."""

from __future__ import annotations

from collections.abc import Sequence

from reelbox.contracts import Segment


def to_output(segments: Sequence[Segment], t: float) -> float:
    """Output time of source time `t`. Times inside a removed gap map to where the cut is."""
    offset = 0.0
    for seg in segments:
        if t < seg.start:
            return offset
        if t <= seg.end:
            return offset + (t - seg.start)
        offset += seg.duration
    return offset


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
