from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import chain, combinations
from math import prod
from typing import Callable

from rpack import PackingImpossibleError, pack, packing_density

from .model import PackingResult, Placement
from .packcore import PackingCancelled, optimal_pack


class PlanningError(RuntimeError):
    pass


class PlanningImpossible(PlanningError):
    pass


class PlanningLimitExceeded(PlanningError):
    pass


def powerset(iterable: Iterable[int]):
    values = list(iterable)
    return chain.from_iterable(combinations(values, r) for r in range(len(values) + 1))


def legacy_optimal_pack(
    sizes: Sequence[tuple[int, int]],
    max_width: int | None = None,
    max_height: int | None = None,
) -> tuple[list[bool], list[tuple[int, int]]]:
    if not sizes:
        raise PlanningImpossible("at least one board instance is required")
    best_rotate: Sequence[bool] = ()
    best_positions: Sequence[tuple[int, int]] = ()
    best_density = -1.0
    best_rotated_area = 0
    for rotated_indices in powerset(range(len(sizes))):
        rotated_set = set(rotated_indices)
        candidate_sizes = [
            (height, width) if i in rotated_set else (width, height)
            for i, (width, height) in enumerate(sizes)
        ]
        try:
            positions = pack(candidate_sizes, max_width=max_width, max_height=max_height)
        except PackingImpossibleError:
            continue
        density = packing_density(candidate_sizes, positions)
        if density > 1.0:
            raise AssertionError("unexpected packing density > 1")
        rotate = [i in rotated_set for i in range(len(candidate_sizes))]
        rotated_area = sum(
            width * height for (width, height), is_rotated in zip(sizes, rotate) if is_rotated
        )
        if density > best_density or (
            best_density != 0
            and density / best_density > (1 - 1e-9)
            and rotated_area < best_rotated_area
        ):
            best_rotate = rotate
            best_positions = positions
            best_density = density
            best_rotated_area = rotated_area
    if not best_positions:
        raise PlanningImpossible("boards do not fit within the requested bounds")
    return list(best_rotate), list(best_positions)


def _bounds(sizes: Sequence[tuple[int, int]], positions: Sequence[tuple[int, int]]) -> tuple[int, int]:
    return (
        max(x + width for (width, _), (x, _) in zip(sizes, positions)),
        max(y + height for (_, height), (_, y) in zip(sizes, positions)),
    )


def plan_v1(
    instance_ids: Sequence[str],
    source_ids: Sequence[str],
    sizes: Sequence[tuple[int, int]],
    max_width: int | None = None,
    max_height: int | None = None,
    candidate_limit: int = 1_048_576,
    cancelled: Callable[[], bool] | None = None,
    groups: Sequence[Sequence[int]] | None = None,
    turned_sizes: Sequence[tuple[int, int] | None] | None = None,
    mode: str = "free",
    center: bool = False,
    accept: Sequence[Callable[[Sequence[bool], Sequence[tuple[int, int]]], bool]] = (),
) -> PackingResult:
    """Pack the instances with the shared packer (kikit_packer.packcore.optimal_pack).

    sizes: (width, height) of each instance in its configured orientation.
    turned_sizes: (width, height) of each instance turned by another 90deg, or None if the
    packer must keep its orientation. Defaults to the swapped size for all.
    groups: indices of interchangeable rotatable instances (the copies of one board row). Only
    the number of turned copies in a group matters, so a group of q copies adds q+1 rotation
    candidates instead of 2^q. Defaults to one group per rotatable instance.
    mode, center: as packcore.optimal_pack (free, row, column, or vcut for all three).
    accept: checks a layout must pass (packcore.optimal_pack); the app passes the V-cut check.
    If layouts fit but none passes, PlanningImpossible says so.
    """
    if not sizes:
        raise PlanningImpossible("at least one board instance is required")
    if len(instance_ids) != len(sizes) or len(source_ids) != len(sizes):
        raise ValueError("instance, source, and size counts must match")
    if turned_sizes is None:
        turned_sizes = [(height, width) for width, height in sizes]
    if len(turned_sizes) != len(sizes):
        raise ValueError("turned size and size counts must match")
    turnable = [i for i, turned_size in enumerate(turned_sizes) if turned_size is not None]
    if groups is None:
        groups = [[i] for i in turnable]
    grouped = [i for group in groups for i in group]
    if sorted(grouped) != turnable:
        raise ValueError("groups must list every rotatable instance index exactly once")
    candidate_count = prod(len(group) + 1 for group in groups)
    if candidate_count > candidate_limit:
        raise PlanningLimitExceeded(
            f"{candidate_count} rotation candidates exceed limit {candidate_limit}"
        )
    stats: dict = {}
    try:
        turned, positions = optimal_pack(
            list(sizes),
            turned_sizes=list(turned_sizes),
            groups=[list(group) for group in groups],
            max_width=max_width,
            max_height=max_height,
            stats=stats,
            cancelled=cancelled,
            mode=mode,
            center=center,
            accept=list(accept),
        )
    except PackingCancelled:
        raise PlanningError("planning cancelled") from None
    if not positions:
        if accept and stats["fits"]:
            raise PlanningImpossible(
                "no layout found whose V-cuts miss every board (a V-cut spans the whole panel);"
                " use mousebites, another pack mode, or relax max_width_mm/max_height_mm"
            )
        raise PlanningImpossible("boards do not fit within the requested bounds")
    candidate_sizes: list[tuple[int, int]] = []
    for size, turned_size, rotated in zip(sizes, turned_sizes, turned):
        if rotated:
            assert turned_size is not None
            size = turned_size
        candidate_sizes.append(size)
    width, height = _bounds(candidate_sizes, positions)
    placements = tuple(
        Placement(instance_id, source_id, x, y, bool(rotated), size[0], size[1])
        for instance_id, source_id, (x, y), rotated, size in zip(
            instance_ids, source_ids, positions, turned, candidate_sizes
        )
    )
    return PackingResult(placements, (0, 0, width, height), candidate_count, stats["fits"])
