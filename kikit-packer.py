import math
from pathlib import Path

from kikit.annotations import AnnotationReader
from kikit.common import KiPoint, collectEdges, collectFootprints, collectItems, findBoundingBox
from kikit.defs import Layer
from kikit.panelize import (
    Origin,
    Panel,
    expandRect,
    extractSourceAreaByAnnotation,
    findBoardBoundingBox,
    getOriginCoord,
    pcbnew,
)
from kikit.plugin import LayoutPlugin
from kikit.substrate import Substrate
from kikit.units import mm, readAngle, readLength

# Shared with the packaged app in kikit_packer/: packing and V-cut prediction (packcore),
# reference-text handling and the FlatEdgeTabs tab plugin (re-exported for
# `--tabs 'plugin; code: kikit-packer.py.FlatEdgeTabs'`).
import sys

_checkout = str(Path(__file__).resolve().parent)
_added = _checkout not in sys.path
if _added:
    sys.path.insert(0, _checkout)
try:
    from kikit_packer.plugin import FlatEdgeTabs, keep_reference_text, recording_renamer  # noqa: F401
    from kikit_packer.packcore import (
        FRAMED_SIDES,
        KIKIT_VCUT_TOLERANCE,
        PACK_MODES,
        VCUT_TOLERANCE,
        iter_vcut_conflicts,
        optimal_pack,
        vcuts_clear,
    )
finally:
    if _added and sys.path[0] == _checkout:
        sys.path.pop(0)


def resolve_path(filename, reference_file):
    path = Path(filename)
    if not path.is_absolute():
        path = Path(reference_file).parent / path
    path = path.resolve()
    if not path.is_file():
        raise RuntimeError("File '{}' does not exist".format(path))
    return path


def read_length(value, what, positive=False):
    """
    Read a length: a KiKit unit string ("2mm", "0.5in") or a bare number in mm.
    Negative lengths are refused; with positive=True zero is refused too.
    """
    if isinstance(value, bool):
        raise RuntimeError(f"{what}: expected a length, got '{value}'")
    if isinstance(value, (int, float)):
        length = int(round(value * mm))
    elif isinstance(value, str):
        length = int(readLength(value))
    else:
        raise RuntimeError(f"{what}: expected a length like '2mm' or a number in mm, got '{value}'")
    if length < 0 or (positive and length == 0):
        raise RuntimeError(f"{what}: must be {'greater than zero' if positive else 'zero or more'}, got '{value}'")
    return length


def read_qty(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise RuntimeError(f"{what}: qty must be a positive integer, got '{value}'")
    try:
        qty = int(value)
    except ValueError:
        raise RuntimeError(f"{what}: qty must be a positive integer, got '{value}'")
    if qty <= 0:
        raise RuntimeError(f"{what}: qty must be a positive integer, got '{value}'")
    return qty


def read_rotation(board_config, what):
    """
    Return (rotate, allow_rotation) for a board.

    rotate: a KiKit angle string ("90deg", "0.5rad") or a bare number in
    degrees; default 0. Counter-clockwise, as in KiCad.
    allow_rotation: whether the optimizer may turn the board by another 90deg.
    Defaults to true, but to false when `rotate` is given, so `rotate` on its
    own fixes the angle.
    """
    value = board_config.get("rotate", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise RuntimeError(f"{what} rotate: expected an angle like '90deg' or a number in degrees, got '{value}'")
    if isinstance(value, str):
        rotate = pcbnew.EDA_ANGLE(readAngle(value).AsDegrees(), pcbnew.DEGREES_T)
    else:
        rotate = pcbnew.EDA_ANGLE(float(value), pcbnew.DEGREES_T)
    allow_rotation = board_config.get("allow_rotation", "rotate" not in board_config)
    if not isinstance(allow_rotation, bool):
        raise RuntimeError(f"{what} allow_rotation: expected true or false, got '{allow_rotation}'")
    return rotate, allow_rotation


def rotate_point(point, center, angle):
    """Rotate like KiCad's RotatePoint: positive angles turn counter-clockwise on screen (y down)."""
    a = angle.AsRadians()
    dx, dy = point.x - center.x, point.y - center.y
    return (
        center.x + round(dx * math.cos(a) + dy * math.sin(a)),
        center.y + round(-dx * math.sin(a) + dy * math.cos(a)),
    )


def rotated_outline(board, area, angle):
    """
    The board's Edge.Cuts items inside `area`, rotated by `angle` about the
    centre of `area` (the transform appendBoard applies with Origin.Center),
    and the widest edge line. Edges are matched against `area` grown by the
    widest edge line only, so outlines of neighbouring boards in a multi-board
    source are not picked up.
    """
    edges = collectEdges(board, Layer.Edge_Cuts)
    widest = max((e.GetWidth() for e in edges), default=0)
    center = getOriginCoord(Origin.Center, area)
    rotated_edges = []
    for edge in collectEdges(board, Layer.Edge_Cuts, expandRect(area, widest)):
        edge = edge.Duplicate()
        edge.Rotate(center, angle)
        rotated_edges.append(edge)
    return rotated_edges, widest


def rotated_bbox(board, area, angle, tolerance):
    """
    Bounding box of everything appendBoard extracts from `area` after rotating
    it by `angle` about the centre of `area` (the transform appendBoard applies
    with Origin.Center).

    Besides the outline this covers footprints, tracks and drawings that
    stick out of it, e.g. edge connectors, so the packer reserves room for
    them. Edges are matched against `area` grown by the widest edge line only,
    so outlines of neighbouring boards in a multi-board source are not picked
    up. Zones are left out: they are usually drawn larger than the board and
    clipped when filled. Footprint text and KiKit annotations are left out too.
    """
    rotated_edges, widest = rotated_outline(board, area, angle)
    center = getOriginCoord(Origin.Center, area)
    bbox = findBoundingBox(rotated_edges)

    # The same selection appendBoard makes.
    enlarged = expandRect(area, tolerance + widest)
    annotations = AnnotationReader.getDefault()
    boxes = [
        fp.GetBoundingBox(False, False)
        for fp in collectFootprints(board.GetFootprints(), enlarged)
        if not annotations.isAnnotation(fp)
    ]
    boxes += [t.GetBoundingBox() for t in collectItems(board.GetTracks(), enlarged)]
    boxes += [
        d.GetBoundingBox()
        for d in collectItems(board.GetDrawings(), enlarged)
        if d.GetLayer() != Layer.Edge_Cuts
    ]
    for box in boxes:
        # Rotating the corners of an item's box gives a box that covers the
        # rotated item (exact for multiples of 90deg).
        corners = [
            pcbnew.VECTOR2I(x, y)
            for x in (box.GetLeft(), box.GetRight())
            for y in (box.GetTop(), box.GetBottom())
        ]
        xs, ys = [], []
        for c in corners:
            x, y = rotate_point(c, center, angle)
            xs.append(x)
            ys.append(y)
        bbox.Merge(
            pcbnew.BOX2I(
                pcbnew.VECTOR2I(min(xs), min(ys)),
                pcbnew.VECTOR2L(max(xs) - min(xs), max(ys) - min(ys)),
            )
        )
    return bbox


def normalize_boards(boards):
    """
    Return the board list as (name, config) pairs.

    Accepts the current format, a mapping of board name to config, and the
    legacy format, a list of entries with a `board:` file path.
    """
    if isinstance(boards, dict):
        items = []
        for name, cfg in boards.items():
            if cfg is not None and not isinstance(cfg, dict):
                raise RuntimeError(
                    f"board '{name}': expected settings like 'qty: 2', got '{cfg}'"
                )
            cfg = dict(cfg or {})
            if "board" in cfg and "filename" not in cfg:
                cfg["filename"] = cfg.pop("board")
            items.append((str(name), cfg))
        return items
    if isinstance(boards, list):
        items = []
        for i, cfg in enumerate(boards):
            if not isinstance(cfg, dict) or "board" not in cfg:
                raise RuntimeError(f"boards[{i}]: legacy list entries need a 'board:' file path")
            cfg = dict(cfg)
            cfg["filename"] = cfg.pop("board")
            # The list format accepted (and ignored) `rotate` before it was a
            # setting; keep the optimizer free to turn these boards so old
            # configs keep packing as before.
            if "rotate" in cfg:
                cfg.setdefault("allow_rotation", True)
            items.append((Path(cfg["filename"]).stem, cfg))
        return items
    raise RuntimeError("'boards' must be a mapping of board names to settings")


def is_board_annotation(footprint):
    fpid = footprint.GetFPID()
    return (
        str(fpid.GetLibNickname()).lower() in ("kikit", "pcm_kikit")
        and str(fpid.GetLibItemName()).lower() == "board"
    )


def warn_overlapping_extraction(board, annotated):
    """
    KiKit extracts everything within `tolerance` of a board's outline. In a
    multi-board file, a neighbour closer than that contributes its footprints
    and tracks to the board being extracted. Warn about such neighbours.
    """
    areas = {}
    for fp in board.GetFootprints():
        if is_board_annotation(fp):
            ref = fp.GetReference()
            try:
                areas[ref] = extractSourceAreaByAnnotation(board, ref, Layer.Edge_Cuts)
            except RuntimeError:
                pass  # an annotation not pointing at an outline is not our concern here
    for name, area, tolerance in annotated:
        band = expandRect(area, tolerance)
        for other, other_area in areas.items():
            if other != name and band.Intersects(other_area):
                print(
                    f"Warning: board '{other}' is closer than tolerance "
                    f"({tolerance / mm:g} mm) to board '{name}'; its footprints and "
                    f"tracks near the gap may be copied into '{name}'. Increase the "
                    f"gap or lower '{name}'s tolerance."
                )


def framing_overlaps(outlines, extents, framing):
    """
    Find parts that stick out of a board into the frame or rails.

    KiKit places the framing from the board outlines and the framing settings,
    ignoring parts that stick out of an outline: rails and frames start
    `vspace`/`hspace` beyond the outlines' common bounding box, and a tight
    frame also fills everything farther than `slotwidth` from an outline.
    outlines[i] and extents[i] are (x0, y0, x1, y1) of board i's outline and
    of everything extracted with it, as placed. Yields (board index, side,
    [(setting, overlap)]) for every side whose parts reach into the framing,
    naming the setting that would have to grow by `overlap`.
    """
    kind = framing.get("type", "none")
    if kind not in ("railstb", "railslr", "frame", "tightframe") or not outlines:
        return
    X0 = min(o[0] for o in outlines)
    Y0 = min(o[1] for o in outlines)
    X1 = max(o[2] for o in outlines)
    Y1 = max(o[3] for o in outlines)
    hspace, vspace = framing.get("hspace", 0), framing.get("vspace", 0)
    lr = kind in ("railslr", "frame", "tightframe")
    tb = kind in ("railstb", "frame", "tightframe")
    slot = framing.get("slotwidth", 0)
    for i, ((ox0, oy0, ox1, oy1), (ex0, ey0, ex1, ey1)) in enumerate(zip(outlines, extents)):
        sides = (
            ("left", lr, "hspace", (X0 - hspace) - ex0, (ox0 - slot) - ex0),
            ("top", tb, "vspace", (Y0 - vspace) - ey0, (oy0 - slot) - ey0),
            ("right", lr, "hspace", ex1 - (X1 + hspace), ex1 - (ox1 + slot)),
            ("bottom", tb, "vspace", ey1 - (Y1 + vspace), ey1 - (oy1 + slot)),
        )
        for side, faces, space, frame_overlap, slot_overlap in sides:
            if not faces:
                continue
            found = []
            if frame_overlap > 1000:  # more than 1 um
                found.append((space, frame_overlap))
            if kind == "tightframe" and slot_overlap > 1000:
                found.append(("slotwidth", slot_overlap))
            if found:
                yield i, side, found


class Plugin(LayoutPlugin):
    def buildLayout(self, panel: Panel, mainInputFile: str, _sourceArea):
        layout = self.preset["layout"]

        # `arg:` is KiKit's standard plugin argument; `input:` is the legacy name.
        config_file = getattr(self, "userArg", None) or layout.get("input", "")
        if not config_file:
            raise RuntimeError(
                "Specify the packer config file like this: --layout 'plugin; code: ...; arg: boards.yaml'"
            )

        import yaml

        with open(config_file, "r") as file:
            config_data = yaml.safe_load(file) or {}
        if not isinstance(config_data, dict):
            raise RuntimeError(f"'{config_file}': expected a mapping at the top level")
        if "version" in config_data:
            raise RuntimeError(
                "versioned projects must be generated with 'kikit-packer pack'; "
                "raw KiKit invocation cannot enforce project-owned tabs, cuts, and post settings"
            )

        # The layer for annotation-based extraction is fixed to Edge.Cuts: upstream
        # KiKit only honours a custom layer for annotations, not for whole-board
        # extraction, so a config option could not behave consistently.
        # see: https://github.com/yaqwsx/KiKit/blob/d1957c535781371db5a2f507f8154d460095f9f1/kikit/panelize_ui_impl.py#L187-L193
        layer = Layer.Edge_Cuts

        max_width = config_data.get("max_width")
        max_height = config_data.get("max_height")
        if max_width is not None:
            max_width = read_length(max_width, "max_width", positive=True)
            print(f"Panel max width: {max_width / mm:g} mm")
        if max_height is not None:
            max_height = read_length(max_height, "max_height", positive=True)
            print(f"Panel max height: {max_height / mm:g} mm")

        boards = normalize_boards(config_data.get("boards"))
        if not boards:
            raise RuntimeError(f"No boards listed in '{config_file}'")
        merge_titles = config_data.get("merge_board_titles", True)
        if not isinstance(merge_titles, bool):
            raise RuntimeError(f"merge_board_titles: expected true or false, got '{merge_titles}'")

        # TODO use math.gcd
        # scale extents for better numerical stability, not sure if necessary
        # board bbox is given in nm, S=1000 means we work with µm precision
        S = int(layout.get("eps", 1000))
        assert S > 0, "eps must be a positive integer"

        # A V-cut is a straight line across the whole panel, so a free packing
        # usually scores through neighbouring boards (issue #1). With --cuts
        # vcuts, only accept layouts whose cut lines miss every board.
        cuts = self.preset.get("cuts", {})
        vcuts = cuts.get("type") == "vcuts"
        mode = config_data.get("pack", "vcut" if vcuts else "free")
        if mode not in PACK_MODES:
            raise RuntimeError(f"pack: '{mode}' unknown, use one of {', '.join(PACK_MODES)}")
        center = config_data.get("center", False)
        if not isinstance(center, bool):
            raise RuntimeError(f"center: expected true or false, got '{center}'")
        copy_outlines = []  # per copy, per variant: board outline relative to the variant's bbox

        main_board = None
        annotated = []  # (name, area, tolerance) of boards taken from the main file
        # per copy: (filename, sourceArea, tolerance, variants); variants[0] is
        # the configured orientation, variants[1] (if allowed) is turned by
        # another 90deg. A variant is (angle, rotated board bbox, margin).
        placements = []
        names = []
        labels = {}  # panel title: copies per board label, in config order
        from_files = False  # any board loaded from its own file
        sizes, turned_sizes, groups = [], [], []

        for board_name, board_config in boards:
            what = f"board '{board_name}'"
            count = read_qty(board_config.get("qty", 1), what)
            if "margin" in board_config:
                margin = read_length(board_config["margin"], f"{what} margin")
            elif "margin_mm" in board_config:  # legacy key
                margin = read_length(float(board_config["margin_mm"]), f"{what} margin_mm")
            else:
                margin = 1 * mm
            tolerance = read_length(board_config.get("tolerance", "1mm"), f"{what} tolerance")
            rotate, allow_rotation = read_rotation(board_config, what)

            if "filename" in board_config:
                filename = resolve_path(board_config["filename"], config_file)
                source_board = pcbnew.LoadBoard(str(filename))
                # Expand text variables (${PROJECT_TITLE}, ...) against the source board's
                # project: left as is, KiCad would expand them against the panel's.
                title_block = source_board.GetTitleBlock()
                title, revision = (pcbnew.ExpandTextVars(s, source_board.GetProject())
                                   for s in (title_block.GetTitle(), title_block.GetRevision()))
                label = "-".join(filter(None, (title or board_name, revision)))
                from_files = True
                area = findBoardBoundingBox(source_board)
                print(f"Extracted board {board_name} from {filename}; count: {count}")
            else:
                if main_board is None:
                    main_board = pcbnew.LoadBoard(mainInputFile)
                source_board = main_board
                label = board_name
                area = extractSourceAreaByAnnotation(main_board, board_name, layer)
                filename = mainInputFile
                print(f"Extracted board reference {board_name}; count: {count}")

            # The margin only reserves space around the board in the packing; the
            # extracted area stays tight so that neighbouring boards in a
            # multi-board source file are not pulled in. The cell is the
            # rotated board's bounding box grown by the margin.
            variants = []
            for turn in (0, 90) if allow_rotation else (0,):
                angle = self.rotation + rotate + pcbnew.EDA_ANGLE(turn, pcbnew.DEGREES_T)
                variants.append((angle, rotated_bbox(source_board, area, angle, tolerance), margin))
                if vcuts and round(angle.AsDegrees(), 6) % 90 != 0:
                    raise RuntimeError(
                        f"{what}: rotated by {angle.AsDegrees():g} deg; V-cuts need board edges"
                        " at multiples of 90 deg. Use --cuts mousebites or a rotate of 0/90/180/270.")
            if vcuts:
                # V-cuts lie on the outline, which may sit inside the bbox when
                # parts stick out of the board.
                outline_offsets = []
                for angle, bbox, _ in variants:
                    x0, y0, x1, y1 = Substrate(rotated_outline(source_board, area, angle)[0]).bounds()
                    outline_offsets.append((x0 - bbox.GetX(), y0 - bbox.GetY(),
                                            x1 - bbox.GetX(), y1 - bbox.GetY()))
                copy_outlines.extend([outline_offsets] * count)

            def pack_size(variant):
                cell = expandRect(variant[1], variant[2])
                return (
                    -(-int(cell.GetWidth() + self.hspace) // S),
                    -(-int(cell.GetHeight() + self.vspace) // S),
                )

            first = len(placements)
            sizes.extend([pack_size(variants[0])] * count)
            turned_sizes.extend([pack_size(variants[1]) if allow_rotation else None] * count)
            if allow_rotation:
                groups.append(list(range(first, first + count)))
            placements.extend([(filename, area, tolerance, variants)] * count)
            names.extend([board_name] * count)
            labels[label] = labels.get(label, 0) + count
            if filename == mainInputFile:
                annotated.append((board_name, area, tolerance))

        if annotated:
            warn_overlapping_extraction(main_board, annotated)

        # Round the limits down (sizes are rounded up) so the panel never exceeds them.
        pack_max_w = int(max_width) // S if max_width is not None else None
        pack_max_h = int(max_height) // S if max_height is not None else None

        frame_kind = self.preset.get("framing", {}).get("type", "none")
        framed_sides = FRAMED_SIDES.get(frame_kind, (True, True))  # a framing plugin: assume all
        # `frame` adds its own corner cuts along the outermost board edges
        # (KiKit's makeFrame, chosen by the framing's `cuts`: both/v/h/none).
        frame_cut_kind = self.preset.get("framing", {}).get("cuts", "both")
        frame_cuts = ((frame_cut_kind in ("both", "v"), frame_cut_kind in ("both", "h"))
                      if frame_kind == "frame" else (False, False))
        offset = int(cuts.get("offset", 0) or 0)
        if vcuts and offset > 0:
            print(f"kikit-packer: the V-cut offset ({offset / mm:g} mm) moves every V-cut that far"
                  f" into its own board, so each board is scored {offset / mm:g} mm inside its edge."
                  + (" KiKit reports every cut more than 1 mm inside a board as an error."
                     if offset > KIKIT_VCUT_TOLERANCE else ""))

        def board_rects(rotate, positions):
            # appendBoard puts the rotated bbox `margin` inside its packed cell
            # (same as the placement below); the outline sits at its offset in it.
            # Returns the outlines and the bboxes including protruding parts.
            rects, extents = [], []
            for i, ((x, y), turned) in enumerate(zip(positions, rotate)):
                v = 1 if turned else 0
                _, bbox, margin = placements[i][3][v]
                ox0, oy0, ox1, oy1 = copy_outlines[i][v]
                x0, y0 = x * S + margin, y * S + margin
                rects.append((x0 + ox0, y0 + oy0, x0 + ox1, y0 + oy1))
                extents.append((x0, y0, x0 + bbox.GetWidth(), y0 + bbox.GetHeight()))
            return rects, extents

        def strict_check(sides, frame_cuts=(False, False)):
            def check(r, p):
                rects, extents = board_rects(r, p)
                return vcuts_clear(rects, sides, offset, extents=extents, frame_cuts=frame_cuts)
            return check

        checks = []
        if vcuts:
            checks.append(strict_check(framed_sides, frame_cuts))
            if any(framed_sides):
                # KiKit often leaves an edge facing the frame across open space
                # untabbed. If no layout passes the strict check, accept one
                # that passes when only the outermost edges are tabbed to the
                # frame, as long as every cut the strict check predicts is more
                # than 1 mm inside a board outline, so that KiKit's own check
                # reports it if KiKit does tab that edge (KiKit ignores cuts up
                # to 1 mm inside a board, and cuts under protruding parts).
                def loose(r, p):
                    rects, extents = board_rects(r, p)
                    return vcuts_clear(rects, framed_sides, offset, strict=False,
                                       extents=extents, frame_cuts=frame_cuts) and all(
                        c[3] > KIKIT_VCUT_TOLERANCE + VCUT_TOLERANCE
                        for c in iter_vcut_conflicts(rects, framed_sides, offset, extents=extents))
                checks.append(loose)
        stats = {"candidates": []} if vcuts and any(framed_sides) else {}
        best_rotates, best_positions = optimal_pack(
            sizes, turned_sizes, groups, max_width=pack_max_w, max_height=pack_max_h,
            mode=mode, accept=checks, stats=stats, center=center,
        )

        hint = ""
        if vcuts and any(framed_sides) and stats["rank"] != 0 and stats["fits"]:
            # Nothing passes the strict check with this framing: tell which
            # framing would have a V-cut-safe layout among the same candidates.
            alternatives = []
            for kind in ("none", "railstb", "railslr"):
                if kind == frame_kind:
                    continue
                check = strict_check(FRAMED_SIDES[kind])
                if any(check(r, p) for r, p in stats["candidates"]):
                    alternatives.append("no framing" if kind == "none" else f"'{kind}'")
            hint = (f" No V-cut-safe layout with '{frame_kind}'; "
                    + (f"{' or '.join(alternatives)} would work, or use mouse bites."
                       if alternatives else "no other framing would help either; use mouse bites."))

        if len(best_positions) != len(sizes):
            if vcuts and stats["fits"]:
                raise RuntimeError(
                    "No layout found whose V-cuts miss every board (a V-cut spans the whole"
                    " panel). Use --cuts mousebites, or relax max_width/max_height." + hint)
            raise RuntimeError(
                "The boards do not fit into max_width x max_height "
                "(bare numbers are millimetres)"
            )
        if stats["rank"] == 1:
            print(f"kikit-packer: no layout passes the V-cut check with framing '{frame_kind}';"
                  " using one that assumes only the outermost edges are tabbed to the frame."
                  " This relies on KiKit's own V-cut check: if a cut still crosses a board,"
                  " KiKit reports it, marks it in the output board and exits with code 1." + hint)

        panel.sourcePaths.add(mainInputFile)

        netRenamer = lambda n, orig: self.netPattern.format(n=n, orig=orig)

        for i, (filename, area, tolerance, variants) in enumerate(placements):
            angle, bbox, margin = variants[1 if best_rotates[i] else 0]
            # Rotate about the centre of the source area, then shift so that the
            # rotated board's bounding box sits `margin` inside its packed cell.
            center = getOriginCoord(Origin.Center, area)
            # Renamed references (e.g. B{n}-{orig}) keep their original text on silk.
            originals = {}
            panel.appendBoard(
                filename=filename,
                destination=KiPoint(
                    int(best_positions[i][0] * S) + margin + center[0] - bbox.GetX(),
                    int(best_positions[i][1] * S) + margin + center[1] - bbox.GetY(),
                ),
                origin=Origin.Center,
                sourceArea=area,
                tolerance=tolerance,
                netRenamer=netRenamer,
                refRenamer=recording_renamer(self.refPattern, originals),
                rotationAngle=angle,
                inheritDrc=False,
                bakeText=True,
                bakeRef=False,
            )
            keep_reference_text(panel.board, originals)

        # List the packed boards in the panel's title block instead of keeping
        # the title and revision of the main board. A panel made only from
        # annotations in the main board keeps that board's title: their names
        # in the .yaml say less than it does.
        if merge_titles and from_files:
            title_block = panel.board.GetTitleBlock()
            title_block.SetTitle(" + ".join(f"{n}x {label}" if n > 1 else label for label, n in labels.items()))
            title_block.SetRevision("")
            panel.setTitleBlock(title_block)

        # Parts sticking out of a board on the outside of the panel can reach
        # into the frame or rails, which KiKit places from the outlines only.
        framing = self.preset.get("framing", {})
        outlines = [sub.bounds() for sub in panel.substrates]
        extents = []
        for i, (_, _, _, variants) in enumerate(placements):
            _, bbox, margin = variants[1 if best_rotates[i] else 0]
            x0 = int(best_positions[i][0] * S) + margin
            y0 = int(best_positions[i][1] * S) + margin
            extents.append((x0, y0, x0 + bbox.GetWidth(), y0 + bbox.GetHeight()))
        for i, side, found in framing_overlaps(outlines, extents, framing):
            copy = names[: i + 1].count(names[i])
            overlap = max(o for _, o in found)
            fixes = [
                f"{setting}: {math.ceil((framing.get(setting, 0) + o) / mm * 100) / 100:g}mm"
                for setting, o in found
            ]
            print(
                f"Warning: board '{names[i]}' (copy {copy}) has parts {overlap / mm:.3g} mm into the "
                f"{framing['type']} on its {side} side; KiKit places the framing from the board "
                f"outlines only. To clear it, set at least {' and '.join(fixes)} in --framing."
            )

        return panel.substrates


"""

names:
pcb-pack
boardpack
pcbpack

2d rectangle packing problem
https://github.com/Penlect/rectangle-packer
with rotation: https://github.com/Penlect/rectangle-packer/issues/17

TODO optimal packaing
https://stackoverflow.com/questions/1213394/what-algorithm-can-be-used-for-packing-rectangles-of-different-sizes-into-the-sm
https://www.csc.liv.ac.uk/~epa/surveyhtml.html


"""
