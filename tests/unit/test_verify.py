import copy

import pytest

from kikit_packer.verify import VerificationError, _verify_tab_connectivity


INSTANCE_IDS = ["a", "b", "c"]
VALID_TABS = {
    "connections": [
        {"instances": ["a", "b"], "start_iu": [0, 0], "end_iu": [1, 0]},
        {"instances": ["b", "c"], "start_iu": [2, 0], "end_iu": [3, 0]},
    ],
    "graph_edges": [["a", "b"], ["b", "c"]],
    "connected_components": [["a", "b", "c"]],
}


def test_parent_recomputes_tab_connectivity_from_connection_records():
    assert _verify_tab_connectivity(VALID_TABS, INSTANCE_IDS) == [["a", "b", "c"]]


@pytest.mark.parametrize(
    "mutation",
    [
        lambda tabs: tabs["graph_edges"].pop(),
        lambda tabs: (tabs["connections"].pop(), tabs["graph_edges"].pop()),
        lambda tabs: tabs["connections"][0].update(instances=["a", "a"]),
        lambda tabs: tabs["connections"][0].update(end_iu=[0, 0]),
        lambda tabs: tabs["connections"][0].update(instances=["a", "unknown"]),
    ],
)
def test_parent_rejects_self_reported_or_invalid_tab_connectivity(mutation):
    tabs = copy.deepcopy(VALID_TABS)
    mutation(tabs)
    with pytest.raises(VerificationError):
        _verify_tab_connectivity(tabs, INSTANCE_IDS)


def test_same_holes_matches_one_to_one_within_tolerance():
    from kikit_packer.verify import _same_holes

    expected = [(0, 0), (800_000, 0), (1_600_000, 0)]
    assert _same_holes([(1, 0), (800_000, -1), (1_600_000, 0)], expected, 3)
    assert not _same_holes([(5, 0), (800_000, 0), (1_600_000, 0)], expected, 3)
    assert not _same_holes([(0, 0), (0, 0), (1_600_000, 0)], expected, 3)  # one hole twice
    assert not _same_holes(expected[:2], expected, 3)


def test_zone_outlines_allow_crop_noise_but_not_a_moved_zone():
    from kikit_packer.verify import _verify_zone_outlines

    def zone(dx=0, outline=None, net="GND"):
        square = outline or [(dx, 0), (dx + 1_000_000, 0), (dx + 1_000_000, 1_000_000), (dx, 1_000_000)]
        return {"class": "ZONE", "net": net, "outline_geometry": [{"outline": square, "holes": []}]}

    _verify_zone_outlines([zone()], [zone(dx=1)], 5)
    noisy = [(0, 0), (500_000, 1), (1_000_000, 0), (1_000_000, 1_000_000), (0, 1_000_000)]
    _verify_zone_outlines([zone()], [zone(outline=noisy)], 5)
    with pytest.raises(VerificationError, match="outline differs"):
        _verify_zone_outlines([zone()], [zone(dx=10_000)], 5)
    with pytest.raises(VerificationError, match="outline differs"):
        _verify_zone_outlines([zone()], [zone(dx=10_000_000)], 5)
    with pytest.raises(VerificationError, match="differ from the planned zones"):
        _verify_zone_outlines([zone()], [zone(net="VCC")], 5)
    with pytest.raises(VerificationError, match="differ from the planned zones"):
        _verify_zone_outlines([zone()], [], 5)


def test_zone_outlines_are_matched_one_to_one():
    from kikit_packer.verify import _verify_zone_outlines

    mm = 1_000_000

    def rect(left, top, right, bottom, holes=()):
        ring = [(left, top), (right, top), (right, bottom), (left, bottom)]
        return {"class": "ZONE", "layer": 31, "outline_geometry": [{"outline": ring, "holes": list(holes)}]}

    # split plane: the shared edge of two zones with the same fields moves; the union is unchanged
    with pytest.raises(VerificationError, match="outline differs"):
        _verify_zone_outlines([rect(0, 0, 10 * mm, 10 * mm), rect(10 * mm, 0, 20 * mm, 10 * mm)],
                              [rect(0, 0, 18 * mm, 10 * mm), rect(18 * mm, 0, 20 * mm, 10 * mm)], 5)
    # a small zone moves inside a larger one with the same fields
    with pytest.raises(VerificationError, match="outline differs"):
        _verify_zone_outlines([rect(0, 0, 20 * mm, 20 * mm), rect(1 * mm, 1 * mm, 2 * mm, 2 * mm)],
                              [rect(0, 0, 20 * mm, 20 * mm), rect(11 * mm, 1 * mm, 12 * mm, 2 * mm)], 5)
    # a zone loses its hole where another zone with the same fields fills it
    hole = [(4 * mm, 4 * mm), (6 * mm, 4 * mm), (6 * mm, 6 * mm), (4 * mm, 6 * mm)]
    with pytest.raises(VerificationError, match="outline differs"):
        _verify_zone_outlines([rect(0, 0, 10 * mm, 10 * mm, [hole]), rect(4 * mm, 4 * mm, 6 * mm, 6 * mm)],
                              [rect(0, 0, 10 * mm, 10 * mm), rect(4 * mm, 4 * mm, 6 * mm, 6 * mm)], 5)
    # the same zones in another order, each off by 1 nm, pass
    _verify_zone_outlines([rect(0, 0, 10 * mm, 10 * mm), rect(10 * mm, 0, 20 * mm, 10 * mm)],
                          [rect(10 * mm + 1, 0, 20 * mm, 10 * mm), rect(0, 1, 10 * mm, 10 * mm)], 5)
    # an outline shapely cannot read is a verification failure, not a crash
    broken = {"class": "ZONE", "layer": 31, "outline_geometry": [{"outline": [(0, 0), (1, 1)], "holes": []}]}
    with pytest.raises(VerificationError, match="cannot be evaluated"):
        _verify_zone_outlines([rect(0, 0, mm, mm)], [broken], 5)
    # zero-area outlines at different places are not "the same empty zone"
    flat = {"class": "ZONE", "layer": 31, "outline_geometry": [{"outline": [(0, 0), (mm, 0), (2 * mm, 0)], "holes": []}]}
    elsewhere = {"class": "ZONE", "layer": 31, "outline_geometry": [{"outline": [(9 * mm, 0), (10 * mm, 0), (11 * mm, 0)], "holes": []}]}
    with pytest.raises(VerificationError, match="cannot be evaluated"):
        _verify_zone_outlines([flat], [elsewhere], 5)
