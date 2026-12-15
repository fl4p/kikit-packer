import pytest

from kikit_packer.packing import (
    PlanningError,
    PlanningImpossible,
    PlanningLimitExceeded,
    legacy_optimal_pack,
    plan_v1,
)


def test_legacy_pack_is_stable():
    rotations, positions = legacy_optimal_pack([(10, 20), (30, 10)])
    assert rotations == [True, False]
    assert positions == [(30, 0), (0, 0)]


def test_version_one_tie_breaks_unrotated():
    result = plan_v1(["i1"], ["s1"], [(10, 10)])
    assert result.placements[0].rotated is False
    assert result.bounds_iu == (0, 0, 10, 10)


def test_empty_and_limit_are_structured():
    with pytest.raises(PlanningImpossible):
        plan_v1([], [], [])
    with pytest.raises(PlanningLimitExceeded):
        plan_v1(["i"] * 3, ["s"] * 3, [(1, 1)] * 3, candidate_limit=4)


def test_copies_of_a_row_share_rotation_candidates():
    # 1 + 4 copies: (1+1) * (4+1) = 10 candidates instead of 2^5 = 32
    sizes = [(30, 20)] + [(10, 40)] * 4
    ids = [f"i{n}" for n in range(5)]
    grouped = plan_v1(ids, ["a"] + ["b"] * 4, sizes, groups=[[0], [1, 2, 3, 4]])
    single = plan_v1(ids, ["a"] + ["b"] * 4, sizes)
    assert (grouped.candidate_count, single.candidate_count) == (10, 32)
    # grouping drops only candidates that differ in which copy turns, not the best area
    area = lambda r: r.bounds_iu[2] * r.bounds_iu[3]  # noqa: E731
    assert area(grouped) == area(single)


def test_grouped_limit_counts_rotation_subsets():
    # 20 copies of one board: 21 candidates, under a limit 2^20 would exceed
    plan_v1(["i"] * 20, ["s"] * 20, [(1, 2)] * 20, candidate_limit=21, groups=[list(range(20))])
    with pytest.raises(PlanningLimitExceeded):
        plan_v1(["i"] * 20, ["s"] * 20, [(1, 2)] * 20, candidate_limit=20, groups=[list(range(20))])


@pytest.mark.parametrize("groups", [[[0]], [[0, 1], [1]], [[0, 2]]], ids=["missing", "twice", "out-of-range"])
def test_groups_must_cover_each_instance_once(groups):
    with pytest.raises(ValueError):
        plan_v1(["a", "b"], ["s", "s"], [(1, 1)] * 2, groups=groups)


def test_cancelled_planning_raises_planning_error():
    with pytest.raises(PlanningError, match="cancelled"):
        plan_v1(["a"], ["s"], [(1, 1)], cancelled=lambda: True)


def test_fixed_instances_keep_their_orientation():
    # a wide board fixed at its configured orientation next to a turnable tall one
    result = plan_v1(["a", "b"], ["s", "t"], [(40, 10), (10, 40)], turned_sizes=[None, (40, 10)], groups=[[1]])
    assert result.candidate_count == 2
    assert [p.rotated for p in result.placements] == [False, True]
    assert result.bounds_iu[2] * result.bounds_iu[3] == 800
    fixed = plan_v1(["a", "b"], ["s", "t"], [(40, 10), (10, 40)], turned_sizes=[None, None], groups=[])
    assert fixed.candidate_count == 1
    assert [p.rotated for p in fixed.placements] == [False, False]


def test_groups_may_not_list_fixed_instances():
    with pytest.raises(ValueError):
        plan_v1(["a", "b"], ["s", "t"], [(1, 1)] * 2, turned_sizes=[None, (1, 1)], groups=[[0], [1]])


def test_turned_size_may_differ_from_the_swapped_size():
    # spacing is added after turning, so a turned board is not just the swapped size
    result = plan_v1(["a"], ["s"], [(30, 10)], turned_sizes=[(12, 28)], max_width=20)
    assert result.placements[0].rotated is True
    assert (result.placements[0].width_iu, result.placements[0].height_iu) == (12, 28)


def test_pack_modes_and_center():
    sizes = [(10, 30), (10, 10)]
    ids, sources = ["a", "b"], ["s", "s"]
    fixed = [None, None]
    row = plan_v1(ids, sources, sizes, turned_sizes=fixed, mode="row", center=True)
    assert [(p.x_iu, p.y_iu) for p in row.placements] == [(0, 0), (10, 10)]
    column = plan_v1(ids, sources, sizes, turned_sizes=fixed, mode="column")
    assert [(p.x_iu, p.y_iu) for p in column.placements] == [(0, 0), (0, 30)]


def test_accept_check_that_no_layout_passes_names_the_v_cuts():
    with pytest.raises(PlanningImpossible, match="V-cuts miss every board"):
        plan_v1(["a", "b"], ["s", "s"], [(10, 10), (10, 10)], accept=[lambda turned, positions: False])
    # nothing fits at all: the plain message
    with pytest.raises(PlanningImpossible, match="do not fit"):
        plan_v1(["a"], ["s"], [(10, 10)], max_width=5, accept=[lambda turned, positions: False])


def test_vcut_check_rejects_a_layout_whose_cut_crosses_a_board():
    from types import SimpleNamespace

    from kikit_packer.runner import _vcut_check

    def board(width, height):
        # copper equal to the outline; the source area is 1 mm around the copper
        return SimpleNamespace(outline_bounds_iu=(0, 0, width, height), copper_bounds_iu=(0, 0, width, height))

    mm = 1_000_000
    tall, small = board(10 * mm, 20 * mm), board(10 * mm, 8 * mm)
    inputs = [("a", "s", tall, 0, 1, 1, 0), ("b", "s", small, 0, 1, 2, 0), ("c", "s", small, 0, 2, 2, 0)]
    check = _vcut_check(inputs, 0)
    # small boards stacked to the right of the tall one: the cut between them crosses it
    assert not check([False] * 3, [(0, 0), (12 * mm, 0), (12 * mm, 10 * mm)])
    # all three in a row: only vertical cuts, between the boards
    assert check([False] * 3, [(0, 0), (12 * mm, 0), (24 * mm, 0)])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_planned_board_boxes_match_the_plan_geometry(rotation):
    """The V-cut check (runner.placed_board_boxes) must place boards where verification expects
    them (geometry.planned_substrate_bounds), or it checks cuts that KiKit never makes."""
    from types import SimpleNamespace

    from kikit_packer.geometry import planned_substrate_bounds
    from kikit_packer.runner import placed_board_boxes

    inspection = SimpleNamespace(
        outline_bounds_iu=(5_000_000, 7_000_000, 40_000_000, 22_000_000),
        copper_bounds_iu=(3_000_000, 6_000_000, 41_000_000, 25_000_000),
    )
    destination = (12_345, 67_890)
    outline, extent = placed_board_boxes(inspection, rotation, destination)
    left, top, right, bottom = inspection.copper_bounds_iu
    area = [left - 1_000_000, top - 1_000_000, right + 1_000_000, bottom + 1_000_000]
    planned = {
        "outline_bounds_iu": list(inspection.outline_bounds_iu),
        "source_area_iu": area,
        "packing_rotation_deg": rotation,
        "append": {"destination_iu": list(destination)},
    }
    assert outline == planned_substrate_bounds(planned)
    assert extent == planned_substrate_bounds({**planned, "outline_bounds_iu": list(inspection.copper_bounds_iu)})
    assert extent[0] <= outline[0] and extent[1] <= outline[1] and extent[2] >= outline[2] and extent[3] >= outline[3]
