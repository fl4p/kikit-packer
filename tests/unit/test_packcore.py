"""Packing and V-cut prediction shared by the KiKit plugin (kikit-packer.py) and the app.

Expected values were recorded from kikit-packer.py before the code moved to
kikit_packer.packcore, so these tests also pin that the move changed nothing.
"""

import pytest

from kikit_packer import packcore as P

MM = 1_000_000
SIZES = [(10, 40), (20, 10), (30, 25)]


def r(*values):
    return tuple(v * MM for v in values)


def test_rotation_subsets_count_turned_copies_per_group():
    subsets = sorted(sorted(s) for s in P.rotation_subsets([[0, 1], [2]]))
    # 3 choices for the pair (0, 1 or 2 copies turned) x 2 for the single board
    assert subsets == [[], [0], [0, 1], [0, 1, 2], [0, 2], [2]]


@pytest.mark.parametrize(
    ("axis", "center", "expected"),
    [
        (0, False, [(0, 0), (10, 0), (30, 0)]),
        (0, True, [(0, 0), (10, 15), (30, 7)]),
        (1, False, [(0, 0), (0, 40), (0, 50)]),
        (1, True, [(10, 0), (5, 40), (0, 50)]),
    ],
)
def test_strip_pack(axis, center, expected):
    assert P.strip_pack(SIZES, axis, center=center) == expected


def test_strip_pack_refuses_strip_beyond_limits():
    with pytest.raises(P.PackingImpossibleError):
        P.strip_pack(SIZES, 0, max_width=59)
    assert P.strip_pack(SIZES, 0, max_width=60)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, ([True, True, False], [(0, 25), (30, 0), (0, 0)])),
        ({"max_width": 45}, ([True, True, False], [(0, 25), (30, 0), (0, 0)])),
        ({"mode": "row"}, ([False, True, True], [(0, 0), (10, 0), (20, 0)])),
        ({"mode": "row", "center": True}, ([False, True, True], [(0, 0), (10, 10), (20, 5)])),
        ({"mode": "column"}, ([True, False, False], [(0, 0), (0, 10), (0, 20)])),
        ({"mode": "vcut"}, ([True, True, False], [(0, 25), (30, 0), (0, 0)])),
        ({"turned_sizes": [None, None, None], "groups": []}, ([False, False, False], [(0, 0), (10, 25), (10, 0)])),
        ({"max_width": 5}, ((), ())),
    ],
    ids=["free", "max-width", "row", "row-center", "column", "vcut", "no-rotation", "too-small"],
)
def test_optimal_pack(kwargs, expected):
    assert P.optimal_pack(SIZES, **kwargs) == expected


def test_optimal_pack_groups_copies_and_reports_candidates():
    stats = {"candidates": []}
    result = P.optimal_pack([(10, 20), (10, 20)], groups=[[0, 1]], stats=stats)
    assert result == ([False, False], [(0, 0), (10, 0)])
    # two identical copies: 0, 1 or 2 turned, not 2^2 = 4 candidates
    assert (stats["fits"], stats["rank"], len(stats["candidates"])) == (3, 0, 3)


def test_optimal_pack_takes_first_check_that_passes():
    stats = {}
    result = P.optimal_pack(SIZES, accept=[lambda t, p: False, lambda t, p: True], stats=stats)
    assert result == ([True, True, False], [(0, 25), (30, 0), (0, 0)])
    assert stats == {"fits": 8, "rank": 1}


def test_optimal_pack_returns_nothing_if_no_check_passes():
    stats = {}
    assert P.optimal_pack(SIZES, accept=[lambda t, p: False], stats=stats) == ((), ())
    assert stats == {"fits": 8, "rank": None}


ROW = [r(0, 0, 10, 10), r(10, 0, 20, 10)]
TALL = [r(0, 0, 10, 10), r(10, 0, 20, 20)]
L_SHAPE = [r(0, 0, 10, 10), r(0, 10, 10, 20), r(12, 5, 22, 15)]


@pytest.mark.parametrize(
    ("rects", "kwargs", "expected"),
    [
        (ROW, {}, []),
        ([r(0, 0, 10, 10), r(10, 5, 20, 15)], {}, []),
        ([r(0, 0, 10, 10), r(10, 5, 20, 15)], {"offset": MM}, []),
        (TALL, {}, []),
        (TALL, {"framed_sides": (True, True)}, [("y", 10 * MM, 1, 10 * MM)]),
        (TALL, {"framed_sides": (True, True), "strict": False}, []),
        (TALL, {"framed_sides": (True, False)}, []),
        (L_SHAPE, {}, [("y", 10 * MM, 2, 5 * MM)]),
    ],
    ids=["row", "staggered", "staggered-offset", "tall", "tall-frame", "tall-frame-loose", "tall-railslr", "l-shape"],
)
def test_vcut_conflicts(rects, kwargs, expected):
    assert P.vcut_conflicts(rects, **kwargs) == expected


def test_vcut_under_protruding_part_of_another_board():
    rects = [r(0, 0, 10, 10), r(0, 10, 10, 20), r(12, 12, 22, 20)]
    assert P.vcut_conflicts(rects) == []
    extents = [r(0, 0, 10, 10), r(0, 10, 10, 20), r(12, 8, 22, 20)]
    # the cut at y=10 misses board 2's outline but runs under its protrusion: depth 0
    assert P.vcut_conflicts(rects, extents=extents) == [("y", 10 * MM, 2, 0)]


def test_own_cut_under_own_protrusion_is_fine():
    rects = [r(0, 0, 10, 10), r(0, 10, 10, 20)]
    assert P.vcut_conflicts(rects, extents=[r(0, 0, 10, 12), r(0, 10, 10, 20)]) == []


def test_frame_corner_cuts():
    rects = [r(0, 0, 10, 10), r(0, 10, 20, 20)]
    extents = [r(0, 0, 25, 10), r(0, 10, 20, 20)]
    assert P.vcut_conflicts(rects, extents=extents) == []
    # the frame's own cut along the rightmost edge (x=20) runs under board 0's protrusion
    assert P.vcut_conflicts(rects, extents=extents, frame_cuts=(True, False)) == [("x", 20 * MM, 0, 0)]


def test_vcut_tolerance_is_one_micrometre():
    base = [(0, 0, 10 * MM, 10 * MM), (10 * MM, 0, 20 * MM, 10 * MM)]
    assert P.vcut_conflicts(base + [(0, 10 * MM, 10 * MM + 999, 20 * MM)]) == []
    assert P.vcut_conflicts(base + [(0, 10 * MM, 10 * MM + 1001, 20 * MM)]) == [("x", 10 * MM, 2, 1001)]


def test_vcuts_clear():
    assert P.vcuts_clear(ROW)
    assert not P.vcuts_clear(L_SHAPE)


def test_constants():
    assert P.VCUT_TOLERANCE == 1000
    assert P.KIKIT_VCUT_TOLERANCE == 1_000_000
    assert P.PACK_MODES == ("free", "row", "column", "vcut")
    assert P.FRAMED_SIDES == {
        "none": (False, False),
        "railstb": (False, True),
        "railslr": (True, False),
        "frame": (True, True),
        "tightframe": (True, True),
    }


def test_optimal_pack_can_be_cancelled():
    calls = []

    def cancelled():
        calls.append(1)
        return len(calls) > 2

    with pytest.raises(P.PackingCancelled):
        P.optimal_pack(SIZES, cancelled=cancelled)
    assert len(calls) == 3
