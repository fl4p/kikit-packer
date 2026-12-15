import pytest

from kikit_packer.fingerprint import _transform_polyset, semantic_digest
from kikit_packer.geometry import (
    ORIGIN_FOR_ROTATION,
    canonical_ring_points,
    planned_substrate_bounds,
    rotate_box_in_area,
)


def test_ring_is_start_orientation_and_duplicate_invariant():
    ring = [(0, 0), (4, 0), (4, 3), (0, 3)]
    expected = canonical_ring_points(ring)
    assert canonical_ring_points(ring[2:] + ring[:2]) == expected
    assert canonical_ring_points(list(reversed(ring))) == expected
    assert canonical_ring_points([(0, 0), (0, 0), (4, 0), (4, 3), (0, 3), (0, 0)]) == expected


def test_transformed_multi_polygon_order_is_recanonicalized():
    polygons = [
        {"outline": [[0, 0], [4, 0], [4, 4], [0, 4]], "holes": []},
        {"outline": [[10, 0], [13, 0], [13, 3], [10, 3]], "holes": []},
    ]
    def transform(x, y):
        return y, -x

    transformed = _transform_polyset(polygons, transform)
    reversed_input = _transform_polyset(list(reversed(polygons)), transform)
    assert transformed == sorted(transformed, key=semantic_digest)
    assert transformed == reversed_input


def test_large_ring_does_not_require_quadratic_rotation_materialization():
    points = [(index, index * index % 1009) for index in range(20_000)]
    result = canonical_ring_points(points)
    assert len(result) == len(points)


@pytest.mark.parametrize(
    ("rotation", "origin", "expected_mm"),
    # measured with KiKit's Panel.appendBoard (KiCad 10.0.5, KiKit 1.8.1): a 30 x 20 mm outline
    # in a source area that is wider on the left and top, appended at (0, 0) about `origin`
    [
        (0, "top-left", (4, 8, 34, 28)),
        (90, "top-right", (8, 1, 28, 31)),
        (180, "bottom-right", (1, 1, 31, 21)),
        (270, "bottom-left", (1, 4, 21, 34)),
    ],
)
def test_planned_substrate_bounds_match_kikit(rotation, origin, expected_mm):
    mm = 1_000_000
    instance = {
        "outline_bounds_iu": [0, 0, 30 * mm, 20 * mm],
        "source_area_iu": [-4 * mm, -8 * mm, 31 * mm, 21 * mm],
        "packing_rotation_deg": rotation,
        "append": {"destination_iu": [0, 0], "origin": origin, "rotation_deg": rotation},
    }
    assert ORIGIN_FOR_ROTATION[rotation] == origin
    assert planned_substrate_bounds(instance) == [v * mm for v in expected_mm]


def test_rotate_box_in_area_rejects_other_angles():
    with pytest.raises(ValueError):
        rotate_box_in_area([0, 0, 1, 1], [0, 0, 2, 2], 45)
