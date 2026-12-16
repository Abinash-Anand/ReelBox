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


def test_crossfade_shortens_the_reel_by_its_length_and_captions_follow() -> None:
    from reelbox.contracts import Transition
    from reelbox.timeline import overlaps, piece_starts

    bounds = [(0.0, 10.0), (10.0, 20.0)]
    segs = [Segment(start=1, end=4), Segment(start=4.5, end=8), Segment(start=12, end=18)]
    assert piece_starts(segs, bounds) == [0, 2]
    fade = [Transition(after=1, kind="crossfade", duration_s=0.5)]
    shift = overlaps(segs, fade, bounds, fps=30)
    assert shift == [0.0, 0.0, 0.5]
    assert output_duration(segs, shift) == pytest.approx(output_duration(segs) - 0.5)
    # a word at 13.0 s in clip 2 is heard 0.5 s earlier, and its caption moves with it
    assert to_output(segs, 13.0, overlaps=shift) == pytest.approx(to_output(segs, 13.0) - 0.5)
    assert to_output(segs, 2.0, overlaps=shift) == pytest.approx(1.0)  # before the fade: same
    assert to_source(segs, to_output(segs, 15.0, overlaps=shift), shift) == pytest.approx(15.0)


def test_transition_only_at_a_jump_and_never_longer_than_half_a_piece() -> None:
    from reelbox.contracts import Transition
    from reelbox.timeline import overlaps

    bounds = [(0.0, 10.0), (10.0, 20.0)]
    segs = [Segment(start=1, end=4), Segment(start=4.5, end=8), Segment(start=12, end=12.6)]
    inside = [Transition(after=0, kind="crossfade", duration_s=0.5)]  # same piece: a cut
    assert overlaps(segs, inside, bounds, fps=30) == [0.0, 0.0, 0.0]
    long = [Transition(after=1, kind="dip", duration_s=2.0)]
    assert overlaps(segs, long, bounds, fps=30)[2] == pytest.approx(0.3)  # half of 0.6 s
    tiny = [Transition(after=1, kind="crossfade", duration_s=0.04)]  # under two frames
    assert overlaps(segs, tiny, bounds, fps=30) == [0.0, 0.0, 0.0]


def test_slow_motion_stretches_output_time() -> None:
    segs = [Segment(start=0.0, end=2.0), Segment(start=5.0, end=7.0, kind="scene", speed=0.5),
            Segment(start=9.0, end=10.0)]
    assert segs[1].played == pytest.approx(4.0)
    assert output_duration(segs) == pytest.approx(7.0)
    assert to_output(segs, 6.0) == pytest.approx(4.0)  # 1 s into the slowed scene = 2 s
    assert to_output(segs, 9.5) == pytest.approx(6.5)
    assert to_source(segs, 4.0) == pytest.approx(6.0)
    assert to_source(segs, 6.5) == pytest.approx(9.5)
