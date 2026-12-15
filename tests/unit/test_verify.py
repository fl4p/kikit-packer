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


MM = 1_000_000


def _vcut_plan(boxes, offset_mm: float = 0, extents=None):
    """A plan of boards at 0 deg whose outline boxes are `boxes`; `extents` (default: the
    outlines) are their boxes including protruding parts."""
    instances = []
    for index, (left, top, right, bottom) in enumerate(boxes):
        extent = (extents or boxes)[index]
        # outline and copper relative to a source area at the origin, placed at destination 0
        instances.append({
            "instance_id": f"row-0001/instance-{index + 1:04d}",
            "outline_bounds_iu": [left, top, right, bottom],
            "copper_bounds_iu": list(extent),
            "source_area_iu": [0, 0, 1000 * MM, 1000 * MM],
            "packing_rotation_deg": 0,
            "append": {"destination_iu": [0, 0]},
        })
    return {"instances": instances, "resolved_settings": {"project": {"cuts": {"offset_mm": str(offset_mm)}}}}


def _seam(x0, y0, x1, y1):
    from shapely.geometry import LineString

    return LineString([(x0, y0), (x1, y1)])


def _id(index):
    return f"row-0001/instance-{index:04d}"


def _tab(a, seam_a, b, seam_b):
    """A tab joining boards a and b (1-based), with its seam on each."""
    return {"instances": sorted([_id(a), _id(b)]), "seams": [(_id(a), seam_a), (_id(b), seam_b)]}


def test_vcuts_must_separate_every_tab_and_miss_other_boards():
    from kikit_packer.verify import _verify_vcuts

    # two boards side by side, a tab between them (seams at x=10 and x=12 mm)
    two = _vcut_plan([(0, 0, 10 * MM, 10 * MM), (12 * MM, 0, 22 * MM, 10 * MM)])
    tabs = [_tab(1, _seam(10 * MM, 4 * MM, 10 * MM, 6 * MM), 2, _seam(12 * MM, 4 * MM, 12 * MM, 6 * MM))]
    _verify_vcuts(two, tabs, [10 * MM, 12 * MM], [], (0, 0), 5)
    with pytest.raises(VerificationError, match="no V-cut along it"):
        _verify_vcuts(two, tabs, [10 * MM], [], (0, 0), 5)
    with pytest.raises(VerificationError, match="does not separate any tab"):
        _verify_vcuts(two, tabs, [10 * MM, 12 * MM, 30 * MM], [], (0, 0), 5)
    slanted = [_tab(1, _seam(10 * MM, 4 * MM, 11 * MM, 6 * MM), 2, _seam(12 * MM, 4 * MM, 12 * MM, 6 * MM))]
    with pytest.raises(VerificationError, match="neither straight"):
        _verify_vcuts(two, slanted, [10 * MM, 12 * MM], [], (0, 0), 5)
    # a tab whose seam with one board was not found cannot be checked: refused, not passed
    one_sided = [{"instances": [_id(1), _id(2)], "seams": [(_id(1), _seam(10 * MM, 4 * MM, 10 * MM, 6 * MM))]}]
    with pytest.raises(VerificationError, match="cannot be checked"):
        _verify_vcuts(two, one_sided, [10 * MM], [], (0, 0), 5)
    # the page shift applies to the boards, not to the saved cut positions
    shifted = [_tab(1, _seam(15 * MM, 4 * MM, 15 * MM, 6 * MM), 2, _seam(17 * MM, 4 * MM, 17 * MM, 6 * MM))]
    _verify_vcuts(two, shifted, [15 * MM, 17 * MM], [], (5 * MM, 0), 5)


def test_a_short_seam_keeps_its_axis():
    from kikit_packer.verify import _verify_vcuts

    # boards stacked; a horizontal seam only 3 nm long (less than the 5 nm tolerance in x... and
    # in y): its axis cannot be told, so it is refused rather than guessed
    two = _vcut_plan([(0, 0, 10 * MM, 4 * MM), (0, 6 * MM, 10 * MM, 10 * MM)])
    tiny = [_tab(1, _seam(5 * MM, 4 * MM, 5 * MM + 3, 4 * MM), 2, _seam(5 * MM, 6 * MM, 5 * MM + 3, 6 * MM))]
    with pytest.raises(VerificationError, match="neither straight"):
        _verify_vcuts(two, tiny, [], [4 * MM, 6 * MM], (0, 0), 5)
    short = [_tab(1, _seam(5 * MM, 4 * MM, 5 * MM + 50, 4 * MM), 2, _seam(5 * MM, 6 * MM, 5 * MM + 50, 6 * MM))]
    _verify_vcuts(two, short, [], [4 * MM, 6 * MM], (0, 0), 5)


def test_vcut_through_another_board_is_rejected_however_shallow():
    from kikit_packer.verify import _verify_vcuts

    # A board on the left, two boards stacked on the right with a tab between them; the
    # horizontal cuts at y = 4 and 6 mm run across the whole panel.
    upper, lower = (12 * MM, 0, 22 * MM, 4 * MM), (12 * MM, 6 * MM, 22 * MM, 10 * MM)
    tabs = [_tab(2, _seam(15 * MM, 4 * MM, 17 * MM, 4 * MM), 3, _seam(15 * MM, 6 * MM, 17 * MM, 6 * MM))]
    # left board 4.5 mm tall: the cut at 4 mm runs 0.5 mm inside it (KiKit reports only > 1 mm)
    plan = _vcut_plan([(0, 0, 10 * MM, 4_500_000), upper, lower])
    with pytest.raises(VerificationError, match="runs through a board"):
        _verify_vcuts(plan, tabs, [], [4 * MM, 6 * MM], (0, 0), 5)
    # 1 um inside is still a crossing; the outline tolerance (5 nm here) is not
    plan = _vcut_plan([(0, 0, 10 * MM, 4 * MM + 1000), upper, lower])
    with pytest.raises(VerificationError, match="runs through a board"):
        _verify_vcuts(plan, tabs, [], [4 * MM, 6 * MM], (0, 0), 5)
    for clear in ((0, 0, 10 * MM, 4 * MM + 5), (0, 6 * MM, 10 * MM, 10 * MM), (0, 0, 10 * MM, 3 * MM)):
        _verify_vcuts(_vcut_plan([clear, upper, lower]), tabs, [], [4 * MM, 6 * MM], (0, 0), 5)
    # deeper is rejected too, up to a cut through the middle
    for bottom in (5 * MM, 8 * MM, 10 * MM):
        with pytest.raises(VerificationError, match="runs through a board"):
            _verify_vcuts(_vcut_plan([(0, 0, 10 * MM, bottom), upper, lower]), tabs, [], [4 * MM, 6 * MM], (0, 0), 5)


def test_vcut_offset_goes_into_the_board_and_protruding_parts():
    from kikit_packer.verify import _verify_vcuts

    boxes = [(0, 0, 10 * MM, 10 * MM), (14 * MM, 0, 24 * MM, 10 * MM)]
    tabs = [_tab(1, _seam(10 * MM, 4 * MM, 10 * MM, 6 * MM), 2, _seam(14 * MM, 4 * MM, 14 * MM, 6 * MM))]
    # an offset moves each cut into its own board; that is allowed
    plan = _vcut_plan(boxes, offset_mm=0.5)
    _verify_vcuts(plan, tabs, [9_500_000, 14_500_000], [], (0, 0), 5)
    # the same distance on the other side of the seam lies in the tab: wrong
    with pytest.raises(VerificationError, match="no V-cut along it"):
        _verify_vcuts(plan, tabs, [10_500_000, 13_500_000], [], (0, 0), 5)
    # and an extra cut there separates nothing
    with pytest.raises(VerificationError, match="does not separate any tab"):
        _verify_vcuts(plan, tabs, [9_500_000, 10_500_000, 14_500_000], [], (0, 0), 5)
    # the cut moves monotonically away from where it belongs: rejected all the way
    for moved in (9_500_010, 9_600_000, 10 * MM, 10_400_000, 10_500_000, 11 * MM):
        with pytest.raises(VerificationError):
            _verify_vcuts(plan, tabs, [moved, 14_500_000], [], (0, 0), 5)
    # a cut under the board's own connector is fine
    zero = _vcut_plan(boxes, extents=[(0, 0, 11 * MM, 10 * MM), boxes[1]])
    _verify_vcuts(zero, tabs, [10 * MM, 14 * MM], [], (0, 0), 5)
    # but not under another board's connector
    other = _vcut_plan(boxes, extents=[boxes[0], (9 * MM, 0, 24 * MM, 10 * MM)])
    with pytest.raises(VerificationError, match="runs through a board"):
        _verify_vcuts(other, tabs, [10 * MM, 14 * MM], [], (0, 0), 5)
