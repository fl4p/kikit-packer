from collections.abc import Iterable, Mapping
from typing import Any


def _least_rotation(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not points:
        return []
    doubled = points + points
    length = len(points)
    left = 0
    right = 1
    offset = 0
    while left < length and right < length and offset < length:
        first = doubled[left + offset]
        second = doubled[right + offset]
        if first == second:
            offset += 1
            continue
        if first > second:
            left += offset + 1
            if left <= right:
                left = right + 1
        else:
            right += offset + 1
            if right <= left:
                right = left + 1
        offset = 0
    start = min(left, right)
    return doubled[start : start + length]


ROTATIONS = (0, 90, 180, 270)
# KiKit's appendBoard turns the source area about this corner, so the turned area's top-left
# corner lands on the destination.
ORIGIN_FOR_ROTATION = {0: "top-left", 90: "top-right", 180: "bottom-right", 270: "bottom-left"}


def rotate_in_area(x: int, y: int, area, rotation: int) -> tuple[int, int]:
    """Point (x, y) of `area` (left, top, right, bottom) after turning the area by `rotation`
    degrees counter-clockwise on screen (KiCad's sense, y down), relative to the top-left corner
    of the turned area."""
    left, top, right, bottom = area
    if rotation == 0:
        return x - left, y - top
    if rotation == 90:
        return y - top, right - x
    if rotation == 180:
        return right - x, bottom - y
    if rotation == 270:
        return bottom - y, x - left
    raise ValueError(f"unsupported rotation: {rotation}")


def rotate_box_in_area(box, area, rotation: int) -> list[int]:
    """Box (left, top, right, bottom) inside `area` after turning, as rotate_in_area()."""
    corners = [rotate_in_area(x, y, area, rotation) for x in (box[0], box[2]) for y in (box[1], box[3])]
    return [
        min(x for x, _ in corners),
        min(y for _, y in corners),
        max(x for x, _ in corners),
        max(y for _, y in corners),
    ]


def planned_substrate_bounds(instance: Mapping[str, Any]) -> list[int]:
    destination_x, destination_y = instance["append"]["destination_iu"]
    left, top, right, bottom = rotate_box_in_area(
        instance["outline_bounds_iu"], instance["source_area_iu"], int(instance["packing_rotation_deg"])
    )
    return [destination_x + left, destination_y + top, destination_x + right, destination_y + bottom]


def canonical_ring_points(points: Iterable[tuple[int, int]]) -> list[list[int]]:
    cleaned = []
    for point in points:
        normalized = (int(point[0]), int(point[1]))
        if not cleaned or cleaned[-1] != normalized:
            cleaned.append(normalized)
    if len(cleaned) > 1 and cleaned[0] == cleaned[-1]:
        cleaned.pop()
    forward = _least_rotation(cleaned)
    reverse = _least_rotation(list(reversed(cleaned)))
    return [list(point) for point in min(forward, reverse)]
