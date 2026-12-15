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
