import pytest

from reelbox.contracts import Segment
from reelbox.timeline import (
    clip_at,
    output_duration,
    split_at_clips,
    to_joined,
    to_local,
    to_output,
    to_source,
)

IN_ORDER = [Segment(start=1.0, end=3.0), Segment(start=5.0, end=6.0)]
# a hook from 10-12 s moved to the front, then the story from 2-6 s
HOOK_FIRST = [Segment(start=10.0, end=12.0), Segment(start=2.0, end=4.0),
              Segment(start=5.0, end=6.0)]


def test_in_order_segments() -> None:
    assert to_output(IN_ORDER, 0.5) == 0.0
    assert to_output(IN_ORDER, 2.0) == 1.0
    assert to_output(IN_ORDER, 4.0) == 2.0  # in the cut gap: where the cut is
    assert to_output(IN_ORDER, 5.5) == 2.5
    assert to_output(IN_ORDER, 9.0) == output_duration(IN_ORDER) == 3.0
    assert to_source(IN_ORDER, 2.5) == 5.5


def test_hook_first_segments() -> None:
    assert to_output(HOOK_FIRST, 11.0) == 1.0
    assert to_output(HOOK_FIRST, 3.0) == 3.0
    assert to_output(HOOK_FIRST, 4.5) == 4.0  # gap: start of the next story segment
    assert to_output(HOOK_FIRST, 7.0) == 0.0  # gap before the hook: where the hook starts
    assert to_output(HOOK_FIRST, 13.0) == 2.0  # after the hook: where the hook ends
    assert to_source(HOOK_FIRST, 0.5) == 10.5
    assert to_source(HOOK_FIRST, 2.5) == 2.5


def test_shared_cut_respects_not_before() -> None:
    joined = [Segment(start=4.0, end=6.0), Segment(start=1.0, end=4.0)]
    assert to_output(joined, 4.0) == 0.0
    assert to_output(joined, 4.0, not_before=2.0) == 5.0


def test_end_just_past_a_snapped_cut_stays_after_its_start() -> None:
    # the story was snapped to end at 3.97 s; a caption ends at 4.0 s, inside the hook
    joined = [Segment(start=4.0, end=6.0), Segment(start=1.0, end=3.97)]
    assert to_output(joined, 4.0, not_before=2.5) == pytest.approx(4.97)


BOUNDS = [(0.0, 4.0), (4.0, 10.5), (10.5, 13.0)]


def test_joined_time_round_trips_at_every_clip_boundary() -> None:
    for k, (start, end) in enumerate(BOUNDS):
        for local in (0.0, 0.5, end - start - 0.01):
            t = to_joined(BOUNDS, k, local)
            clip, at = to_local(BOUNDS, t)
            assert clip == k and at == pytest.approx(local)
    assert clip_at(BOUNDS, 4.0) == 1 and clip_at(BOUNDS, 3.999) == 0
    assert clip_at(BOUNDS, 13.0) == 2  # the very end belongs to the last clip


def test_split_at_clips_cuts_segments_that_cross_a_boundary() -> None:
    segs = [Segment(start=3.0, end=11.0), Segment(start=12.0, end=12.5, kind="scene")]
    out = split_at_clips(segs, BOUNDS)
    assert [(s.start, s.end) for s in out] == [(3.0, 4.0), (4.0, 10.5), (10.5, 11.0), (12.0, 12.5)]
    assert out[-1].kind == "scene"
    short = split_at_clips([Segment(start=3.98, end=6.0)], BOUNDS, min_length=0.05)
    assert [(s.start, s.end) for s in short] == [(4.0, 6.0)]
