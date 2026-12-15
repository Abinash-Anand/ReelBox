"""Maps source seconds to output seconds once segments are cut and joined."""

from __future__ import annotations

from collections.abc import Sequence

from reelbox.contracts import Segment, SourceClip, Transition


def _offsets(segments: Sequence[Segment], overlaps: Sequence[float] | None) -> list[float]:
    """Output start of each segment. overlaps[i] is how long segment i overlaps the one
    before it (a crossfade), which pulls it and everything after it earlier."""
    offsets: list[float] = []
    total = 0.0
    for i, seg in enumerate(segments):
        total -= overlaps[i] if overlaps else 0.0
        offsets.append(total)
        total += seg.played
    return offsets


def to_output(
    segments: Sequence[Segment],
    t: float,
    not_before: float | None = None,
    overlaps: Sequence[float] | None = None,
) -> float:
    """Output time of source time `t`. Times inside a removed gap map to where the cut is.

    Segments are in output order, which need not be source order (a hook moved to the front).
    A time on a cut shared by two segments maps to the first match at or after `not_before`,
    so an end time can be kept after its start time. `overlaps` (from `overlaps()`) account
    for crossfades.
    """
    offsets = _offsets(segments, overlaps)
    inside = [off + (t - seg.start) / seg.speed for seg, off in zip(segments, offsets, strict=True)
              if seg.start <= t <= seg.end]
    if not_before is not None:
        for value in inside:
            if value >= not_before - 1e-9:
                return value
        # Just past a segment's end (e.g. after cuts are snapped to frames): its end.
        ends = [off + seg.played for seg, off in zip(segments, offsets, strict=True)
                if seg.end <= t and off + seg.played >= not_before - 1e-9]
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
    return offsets[last] + segments[last].played


def output_duration(
    segments: Sequence[Segment], overlaps: Sequence[float] | None = None
) -> float:
    return sum(s.played for s in segments) - (sum(overlaps) if overlaps else 0.0)


def to_source(
    segments: Sequence[Segment], t_out: float, overlaps: Sequence[float] | None = None
) -> float:
    """Source time shown at output time t_out (the inverse of to_output). Inside a crossfade
    the outgoing segment counts."""
    for seg, off in zip(segments, _offsets(segments, overlaps), strict=True):
        if t_out < off + seg.played:  # a cut point shows the next segment
            return seg.start + max(0.0, t_out - off) * seg.speed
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


def piece_starts(segments: Sequence[Segment], bounds: Bounds) -> list[int]:
    """Indices of the segments that start a piece: a run of segments that plays forward in
    one clip. The Reel jumps (another clip, or back/forward in time) only at these."""
    starts: list[int] = []
    for i, seg in enumerate(segments):
        if i == 0:
            starts.append(0)
            continue
        prev = segments[i - 1]
        jump = seg.start < prev.end - _EDGE
        if jump or clip_at(bounds, seg.start) != clip_at(bounds, prev.start):
            starts.append(i)
    return starts


def overlaps(
    segments: Sequence[Segment],
    transitions: Sequence[Transition],
    bounds: Bounds,
    fps: float | None = None,
) -> list[float]:
    """How long each segment overlaps the one before it. A transition only applies where a
    piece starts; it is rounded to whole frames and shortened to half of the shorter piece
    next to it, and one under two frames long is a plain cut."""
    out = [0.0] * len(segments)
    starts = piece_starts(segments, bounds)
    ends = starts[1:] + [len(segments)]
    lengths = {s: sum(seg.played for seg in segments[s:e])
               for s, e in zip(starts, ends, strict=True)}
    frame = 1 / fps if fps else 0.0
    for tr in transitions:
        nxt = tr.after + 1
        if nxt not in lengths or nxt == 0:
            continue
        prev = max(s for s in starts if s < nxt)
        d = min(tr.duration_s, lengths[prev] / 2, lengths[nxt] / 2)
        if fps:
            d = int(d * fps + 1e-9) / fps
        if d <= 0 or d < 2 * frame:
            continue
        out[nxt] = d
    return out
