"""Rectangle packing and V-cut prediction, shared by the KiKit plugin (kikit-packer.py) and the app.

Pure code: needs rpack and numpy, not pcbnew or KiKit. Lengths are integers in any unit unless
noted; the V-cut functions take KiCad internal units (nm).
"""

from itertools import chain, combinations, product

import numpy as np
from rpack import PackingImpossibleError, pack, packing_density

__all__ = [
    "FRAMED_SIDES",
    "KIKIT_VCUT_TOLERANCE",
    "PACK_MODES",
    "PackingCancelled",
    "PackingImpossibleError",
    "VCUT_TOLERANCE",
    "iter_vcut_conflicts",
    "optimal_pack",
    "powerset",
    "rotation_subsets",
    "strip_pack",
    "vcut_conflicts",
    "vcuts_clear",
]


def powerset(iterable):
    "powerset([1,2,3]) --> () (1,) (2,) (3,) (1,2) (1,3) (2,3) (1,2,3)"
    s = list(iterable)
    return chain.from_iterable(combinations(s, r) for r in range(len(s) + 1))


def rotation_subsets(groups):
    """
    Yield every set of rectangle indices the optimizer may turn by 90deg.

    `groups` lists the indices of interchangeable rectangles (the copies of one
    board entry); only boards that allow rotation take part. The copies in a
    group are identical, so only the number of turned copies matters: a group
    of qty q contributes q+1 choices instead of 2^q.
    """
    for counts in product(*(range(len(g) + 1) for g in groups)):
        yield frozenset(chain.from_iterable(g[:k] for g, k in zip(groups, counts)))


def strip_pack(sizes, axis, max_width=None, max_height=None, center=False):
    """Place all rectangles in one row (axis=0) or one column (axis=1), aligned at the top/left
    edge, or centered across the strip. A strip is the simplest layout whose V-cuts never cross
    another board."""
    positions, cursor = [], 0
    for w, h in sizes:
        positions.append((cursor, 0) if axis == 0 else (0, cursor))
        cursor += w if axis == 0 else h
    extent_w = cursor if axis == 0 else max(w for w, _ in sizes)
    extent_h = cursor if axis == 1 else max(h for _, h in sizes)
    if (max_width is not None and extent_w > max_width) or (max_height is not None and extent_h > max_height):
        raise PackingImpossibleError("strip exceeds max_width/max_height", [])
    if center:
        positions = [(x, (extent_h - h) // 2) if axis == 0 else ((extent_w - w) // 2, y)
                     for (x, y), (w, h) in zip(positions, sizes)]
    return positions


# Board edges that face the frame, per KiKit framing type: (left/right, top/bottom).
FRAMED_SIDES = {
    "none": (False, False),
    "railstb": (False, True),
    "railslr": (True, False),
    "frame": (True, True),
    "tightframe": (True, True),
}
VCUT_TOLERANCE = 1000  # 1 um, in KiCad units (nm)
KIKIT_VCUT_TOLERANCE = 1_000_000  # 1 mm; KiKit only reports cuts deeper than this inside a board


def iter_vcut_conflicts(rects, framed_sides=(False, False), offset=0, strict=True, tol=VCUT_TOLERANCE,
                        extents=None, frame_cuts=(False, False)):
    """
    Predict KiKit's V-cuts for boards with outlines `rects` [(x0, y0, x1, y1)]
    and yield the cut lines that cross a board, as
    (axis, coord, board index, depth inside that board).

    A V-cut runs across the whole panel. KiKit puts one on every board edge that
    gets a tab, moved `offset` into that board (the `offset` of --cuts). An edge
    gets a tab where it faces another board (spans overlapping at all) or a
    frame/rail; `framed_sides` says which edges face the frame for the framing
    type (left/right, top/bottom). With strict=False only the outermost edges
    count as facing the frame, which is how KiKit often but not always tabs.
    A cut crosses a board if it lies more than `tol` inside it, unless it is
    that board's own (offset) cut. With `extents` (each board's box including
    parts that stick out of its outline), a cut that only runs under another
    board's protruding pad or connector counts as crossing too; a board's own
    cut under its own connector is fine. The depth reported is how far the cut
    lies inside the board outline, 0 if it only hits a protrusion.

    frame_cuts (vertical, horizontal): KiKit's `frame` framing also cuts the
    frame corners free, with lines along the outermost board edges (vertical
    ones at the leftmost and rightmost edge, horizontal ones at the top and
    bottom edge). These ignore `offset` and do not depend on any tab, so they
    are checked in strict and non-strict mode alike. Such a line belongs to
    the boards whose edge it is.
    """
    cuts = predicted_vcuts(rects, framed_sides, offset, strict, tol, frame_cuts)
    blocked = extents or rects
    for (axis, c), owners in sorted(cuts.items()):
        for j, ((x0, y0, x1, y1), (bx0, by0, bx1, by1)) in enumerate(zip(rects, blocked)):
            lo, hi = (bx0, bx1) if axis == "x" else (by0, by1)
            if lo + tol < c < hi - tol and j not in owners:
                lo, hi = (x0, x1) if axis == "x" else (y0, y1)
                yield axis, c, j, max(0, min(c - lo, hi - c))


def predicted_vcuts(rects, framed_sides=(False, False), offset=0, strict=True, tol=VCUT_TOLERANCE,
                    frame_cuts=(False, False)):
    """KiKit's V-cuts as iter_vcut_conflicts() predicts them: {(axis, coord): indices of the
    boards whose edge each cut is}. An "x" cut is a vertical line at x = coord."""
    X0, Y0 = min(r[0] for r in rects), min(r[1] for r in rects)
    X1, Y1 = max(r[2] for r in rects), max(r[3] for r in rects)
    frame_lr, frame_tb = framed_sides
    cuts = {}  # (axis, coord) -> indices of the boards whose edge it is
    for i, (x0, y0, x1, y1) in enumerate(rects):
        left = right = top = bottom = False
        for j, (u0, v0, u1, v1) in enumerate(rects):
            if j == i:
                continue
            if min(y1, v1) > max(y0, v0):  # spans overlap: the boards face each other
                left = left or u1 <= x0 + tol
                right = right or u0 >= x1 - tol
            if min(x1, u1) > max(x0, u0):
                top = top or v1 <= y0 + tol
                bottom = bottom or v0 >= y1 - tol
        if frame_lr:
            left = left or strict or x0 <= X0 + tol
            right = right or strict or x1 >= X1 - tol
        if frame_tb:
            top = top or strict or y0 <= Y0 + tol
            bottom = bottom or strict or y1 >= Y1 - tol
        for edge, axis, coord in ((left, "x", x0 + offset), (right, "x", x1 - offset),
                                  (top, "y", y0 + offset), (bottom, "y", y1 - offset)):
            if edge:
                cuts.setdefault((axis, coord), set()).add(i)
    if frame_cuts[0]:
        for c, k in ((X0, 0), (X1, 2)):
            cuts.setdefault(("x", c), set()).update(
                i for i, r in enumerate(rects) if abs(r[k] - c) <= tol)
    if frame_cuts[1]:
        for c, k in ((Y0, 1), (Y1, 3)):
            cuts.setdefault(("y", c), set()).update(
                i for i, r in enumerate(rects) if abs(r[k] - c) <= tol)
    return cuts


def vcut_conflicts(*args, **kwargs):
    """All of iter_vcut_conflicts() as a list."""
    return list(iter_vcut_conflicts(*args, **kwargs))


def vcuts_clear(*args, **kwargs):
    """True if iter_vcut_conflicts() finds no crossing cut (stops at the first)."""
    return next(iter_vcut_conflicts(*args, **kwargs), None) is None


PACK_MODES = ("free", "row", "column", "vcut")


class PackingCancelled(Exception):
    """optimal_pack() was stopped by its `cancelled` callback."""


def optimal_pack(sizes, turned_sizes=None, groups=None, max_width=None, max_height=None,
                 mode="free", accept=(), stats=None, center=False, cancelled=None):
    """
    sizes[i]: (w, h) of rectangle i in its configured orientation.
    turned_sizes[i]: (w, h) of rectangle i turned by another 90deg, or None if
    it must keep its orientation. Defaults to the swapped size for all.
    groups: lists of interchangeable indices (see rotation_subsets). Defaults to
    one group per rotatable rectangle, i.e. the full powerset.

    mode: "free" (rpack), "row" or "column" (one strip), "vcut" (all three).
    center: center the boards across a row or column instead of aligning them
    at the top/left edge.
    accept: checks in order of preference, each accept(turned flags, positions)
    -> bool. A layout that fits is ranked by the first check it passes and is
    dropped if it passes none; the best layout of the best rank wins. With no
    checks every layout that fits is accepted. stats (a dict), if given, gets
    "fits" (layouts that fit) and "rank" (rank of the result, or None); if it
    has "candidates" (a list), every layout that fits is appended to it as
    (turned flags, positions).

    cancelled: optional callable, checked before each rotation candidate; when it
    returns True, PackingCancelled is raised.

    Returns (turned flags, positions); both are empty if nothing fits. Among
    equally dense packings the one that turns the least board area away from
    the configured orientation wins.
    """
    if turned_sizes is None:
        turned_sizes = [(h, w) for (w, h) in sizes]
    if groups is None:
        groups = [[i] for i in range(len(sizes)) if turned_sizes[i] is not None]
    assert all(turned_sizes[i] is not None for g in groups for i in g)

    def free(sz):
        return pack(sz, max_width=max_width, max_height=max_height)

    def row(sz):
        return strip_pack(sz, 0, max_width, max_height, center)

    def column(sz):
        return strip_pack(sz, 1, max_width, max_height, center)

    packers = {"free": [free], "row": [row], "column": [column], "vcut": [free, row, column]}[mode]

    areas = np.array([w * h for w, h in sizes])
    checks = list(accept) or [None]
    # per rank: (density, rotated_area, rotate, positions), or None while no layout passed
    best: list = [None] * len(checks)
    fits = 0
    for turned in rotation_subsets(groups):
        if cancelled is not None and cancelled():
            raise PackingCancelled()
        sizes_with_rotations = [
            (turned_sizes[i] if i in turned else sizes[i]) for i in range(len(sizes))
        ]

        rotate = [(i in turned) for i in range(len(sizes))]
        for packer in packers:
            try:
                positions = packer(sizes_with_rotations)
            except PackingImpossibleError:
                continue
            fits += 1
            if stats is not None and "candidates" in stats:
                stats["candidates"].append((rotate, positions))
            density = packing_density(sizes_with_rotations, positions)
            assert density <= 1.0, "unexpected packing density > 1"
            rotated_area = sum(np.array(rotate) * areas)
            for rank, check in enumerate(checks):
                if any(b is not None for b in best[:rank]):
                    break  # a better rank already has a layout
                b = best[rank]
                # only check layouts that would beat the best one of this rank
                if b is not None and not (density > b[0] or (
                        density / b[0] > (1 - 1e-9) and rotated_area < b[1])):
                    continue
                if check is None or check(rotate, positions):
                    # prefer topologies with less rotational area
                    best[rank] = (density, rotated_area, rotate, positions)
                    break

    rank = next((r for r, b in enumerate(best) if b is not None), None)
    if stats is not None:
        stats.update(fits=fits, rank=rank)
    if rank is None:
        return (), ()
    return best[rank][2], best[rank][3]
