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
