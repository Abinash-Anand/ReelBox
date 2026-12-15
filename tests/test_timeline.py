import pytest

from reelbox.contracts import Segment
from reelbox.timeline import output_duration, to_output, to_source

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
