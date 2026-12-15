import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Callable, cast

from .geometry import canonical_ring_points, rotate_in_area

PROFILE = "kicad10-kikit181-v3"
SUPPORTED_CLASSES = {
    "FOOTPRINT",
    "PAD",
    "PCB_TRACK",
    "PCB_VIA",
    "PCB_ARC",
    "ZONE",
    "PCB_SHAPE",
    "PCB_TEXT",
    "PCB_TEXTBOX",
    "PCB_FIELD",
    "FP_TEXT",
    "FP_SHAPE",
}


class FingerprintError(RuntimeError):
    pass
_POINT_FIELDS = {"position", "start", "end", "center", "mid", "bezierc1", "bezierc2"}
_VALUE_METHODS = (
    "GetText",
    "GetWidth",
    "GetDrill",
    "GetOrientationDegrees",
    "GetShape",
    "GetAttribute",
    "GetFabricationProperty",
    "GetDrillShape",
    "GetRoundRectRadius",
    "GetRoundRectRadiusRatio",
    "GetChamferPositions",
    "GetChamferRectRatio",
    "GetClearance",
    "GetSolderMaskMargin",
    "GetSolderPasteMargin",
    "GetSolderPasteMarginRatio",
    "GetZoneConnection",
    "GetThermalSpokeWidth",
    "GetThermalSpokeAngle",
    "GetThermalGap",
    "GetMinThickness",
    "GetPriority",
    "GetLocalClearance",
    "GetLocalSolderMaskMargin",
    "GetFillMode",
    "GetHatchStyle",
    "IsLocked",
    "IsFilled",
    "IsRuleArea",
    "GetDoNotAllowVias",
    "GetDoNotAllowTracks",
    "GetDoNotAllowPads",
    "GetDoNotAllowFootprints",
    "GetDoNotAllowZoneFills",
    "GetThermalReliefGap",
    "GetThermalReliefSpokeWidth",
    "GetCornerRadius",
    "GetCornerSmoothingType",
    "GetViaType",
    "IsBlindVia",
    "IsBuriedVia",
    "IsMicroVia",
    "GetTopLayer",
    "GetBottomLayer",
    "GetUnconnectedLayerMode",
    "GetRemoveUnconnected",
    "GetKeepTopBottom",
    "GetArcAngle",
    "GetRadius",
    "IsSolidFill",
    "IsMirrored",
    "IsBold",
    "IsItalic",
    "GetHorizJustify",
    "GetVertJustify",
    "GetTextThickness",
    "GetTextWidth",
    "GetTextHeight",
    "GetTextAngle",
    "GetLineSpacing",
    "GetBorderWidth",
    "IsKnockout",
    "GetFontName",
)
_TEXT_CLASSES = {"PCB_TEXT", "PCB_TEXTBOX", "PCB_FIELD", "FP_TEXT"}


def semantic_digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def multiset(values: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    return dict(Counter(semantic_digest(value) for value in values))


def _point(value):
    if value is None:
        return None
    if hasattr(value, "x") and hasattr(value, "y"):
        return [int(value.x), int(value.y)]
    return None


def _primitive(value: Any) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, float):
        return format(value, ".15g")
    if hasattr(value, "AsDegrees"):
        return format(float(value.AsDegrees()), ".15g")
    point = _point(value)
    if point is not None:
        return point
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise FingerprintError(f"unsupported fingerprint value type: {type(value).__name__}") from exc


def _call(item, name):
    method = getattr(item, name, None)
    if method is None:
        return None
    try:
        return method()
    except (TypeError, RuntimeError):
        return None


def iter_board_items(board):
    for footprint in board.GetFootprints():
        yield footprint
        yield from footprint.GetFields()
        yield from footprint.Pads()
        yield from footprint.GraphicalItems()
        yield from footprint.Zones()
    yield from board.GetTracks()
    yield from board.Zones()
    yield from board.GetDrawings()


def item_uuid(item) -> str:
    return str(item.m_Uuid.AsString())


def _canonical_points(points: list[tuple[int, int]]) -> list[list[int]]:
    return canonical_ring_points(points)


def _canonical_ring(chain) -> list[list[int]]:
    return canonical_ring_points([
        (chain.CPoint(index).x, chain.CPoint(index).y)
        for index in range(chain.PointCount())
    ])


def _polyset_geometry(polyset) -> list[dict[str, Any]]:
    polygons = []
    for outline_index in range(polyset.OutlineCount()):
        polygons.append({
            "outline": _canonical_ring(polyset.Outline(outline_index)),
            "holes": sorted(
                _canonical_ring(polyset.Hole(outline_index, hole_index))
                for hole_index in range(polyset.HoleCount(outline_index))
            ),
        })
    return sorted(polygons, key=semantic_digest)


def _padstack(pad) -> dict[str, Any]:
    """A pad's copper shape on each layer it defines separately (front, inner, back, or each
    copper layer). The pad-level getters report only the default layer. All values are in the
    pad's own frame, so they do not change when the pad is moved or turned."""
    import pcbnew

    padstack = pad.Padstack()
    layers = []
    for layer in padstack.UniqueLayers():
        entry = {
            "layer": int(layer),
            "shape": int(pad.GetShape(layer)),
            "anchorshape": int(pad.GetAnchorPadShape(layer)),
            "size": _point(pad.GetSize(layer)),
            "offset": _point(pad.GetOffset(layer)),
            "delta": _point(pad.GetDelta(layer)),
            "roundrectradiusratio": format(float(pad.GetRoundRectRadiusRatio(layer)), ".15g"),
            "chamferrectratio": format(float(pad.GetChamferRectRatio(layer)), ".15g"),
            "chamferpositions": int(pad.GetChamferPositions(layer)),
        }
        if entry["shape"] == int(pcbnew.PAD_SHAPE_CUSTOM):
            entry["custom_geometry"] = _polyset_geometry(pad.GetCustomShapeAsPolygon(layer))
        layers.append(entry)
    return {"mode": int(padstack.Mode()), "layers": sorted(layers, key=lambda entry: entry["layer"])}


def _via_padstack(via) -> dict[str, Any]:
    """A via's diameter on each layer it defines separately; GetWidth() reports only one."""
    padstack = via.Padstack()
    layers = [
        {"layer": int(layer), "shape": int(padstack.Shape(layer)), "size": _point(padstack.Size(layer))}
        for layer in padstack.UniqueLayers()
    ]
    return {"mode": int(padstack.Mode()), "layers": sorted(layers, key=lambda entry: entry["layer"])}


def _value_key(method: str) -> str:
    return method[2:].lower() if method.startswith("Is") else method[3:].lower()


def item_fingerprint(item) -> dict[str, Any]:
    item_class = str(item.GetClass())
    if item_class not in SUPPORTED_CLASSES:
        raise FingerprintError(f"unsupported KiCad item class: {item_class}")
    # Only geometry KiCad stores is recorded. Derived values (bounding boxes, the centre of a
    # text, track, pad or segment) are rounded by KiCad, differently once an item is turned or
    # moved. Stored geometry that the plain getters miss is recorded explicitly: a pad's
    # per-layer shapes (_padstack) and the zones a footprint owns (iter_board_items).
    value: dict[str, Any] = {
        "class": item_class,
        "layer": int(item.GetLayer()),
    }
    layer_set = _call(item, "GetLayerSet")
    if layer_set is not None and hasattr(layer_set, "Seq"):
        value["layers"] = sorted(int(layer) for layer in layer_set.Seq())
    for name in (
        "GetPosition",
        "GetStart",
        "GetEnd",
        "GetCenter",
        "GetDrillSize",
        "GetSize",
        "GetOffset",
        "GetBezierC1",
        "GetBezierC2",
    ):
        result = _call(item, name)
        point = _point(result)
        if point is not None:
            value[name[3:].lower()] = point
    for name in _VALUE_METHODS:
        result = _call(item, name)
        if result is not None:
            value[_value_key(name)] = _primitive(result)
    if item_class == "PCB_ARC":
        # a track arc is stored as start, mid and end; its centre (GetPosition) and radius are
        # computed from them
        value["mid"] = _point(item.GetMid())
        value.pop("position", None)
        value.pop("radius", None)
    if item_class == "PCB_VIA":
        value["padstack"] = _via_padstack(item)
    if not (item_class in {"PCB_SHAPE", "FP_SHAPE"} and value.get("shape") in (2, 3)):
        value.pop("center", None)  # stored only for graphic circles (arcs: below)
    if value["class"] == "ZONE":
        value.pop("position", None)
        value.pop("center", None)
        outline = _call(item, "Outline")
        if outline is not None:
            value["outline_geometry"] = _polyset_geometry(outline)
        filled = {}
        for layer in value.get("layers", []):
            if item.HasFilledPolysForLayer(layer):
                filled[str(layer)] = _polyset_geometry(item.GetFilledPolysList(layer))
        value["filled_geometry"] = filled
    elif value["class"] == "PAD":
        value["padstack"] = _padstack(item)  # includes custom shapes, per layer
    elif value["class"] in {"PCB_SHAPE", "FP_SHAPE"}:
        if value.get("shape") == 2:
            # KiCad saves an arc as start, mid and end and computes its centre (and from that its
            # position, radius and angle) on loading, rounded: a saved and reloaded copy can be
            # 1 nm off. The midpoint, saved as is, also says which way the arc goes.
            value["mid"] = _point(item.GetArcMid())
            for derived in ("center", "position", "radius"):
                value.pop(derived, None)
        value.pop("arcangle", None)  # derived for arcs; computed from unused data for the rest
        if value.get("shape") != 5:
            # only Bézier curves use control points; KiCad leaves them at (0, 0) on other shapes
            # and does not move them with the item, so they are not part of the geometry
            value.pop("bezierc1", None)
            value.pop("bezierc2", None)
        polygon = _call(item, "GetPolyShape")
        if polygon is not None and hasattr(polygon, "OutlineCount"):
            value["polygon_geometry"] = _polyset_geometry(polygon)
        shape = value.get("shape")
        if shape == 2 and not {"start", "mid", "end"}.issubset(value):
            raise FingerprintError(f"unsupported {value['class']} arc geometry")
        if shape == 3 and not {"center", "radius"}.issubset(value):
            raise FingerprintError(f"unsupported {value['class']} circle geometry")
        if shape == 4 and "polygon_geometry" not in value:
            raise FingerprintError(f"unsupported {value['class']} polygon geometry")
        if shape == 4:
            # a polygon is its point list; KiCad does not move its unused start/end
            value.pop("start", None)
            value.pop("end", None)
        if shape == 5 and not {"bezierc1", "bezierc2"}.issubset(value):
            raise FingerprintError(f"unsupported {value['class']} Bézier geometry")
    required = {
        "FOOTPRINT": {"position", "orientationdegrees", "layers"},
        "PAD": {"position", "orientationdegrees", "size", "drillsize", "shape", "attribute", "layers", "padstack"},
        "PCB_TRACK": {"start", "end", "width", "layer"},
        "PCB_VIA": {"position", "drill", "width", "viatype", "layers", "padstack"},
        "PCB_ARC": {"start", "end", "mid", "width", "layer"},
        "ZONE": {"outline_geometry", "layers", "minthickness"},
        "PCB_SHAPE": {"shape", "start", "end", "layer", "width"},
        "PCB_TEXT": {
            "text", "position", "layer", "textwidth", "textheight", "textthickness",
            "textangle", "linespacing", "mirrored", "bold", "italic", "knockout",
            "horizjustify", "vertjustify",
        },
        "PCB_TEXTBOX": {
            "text", "position", "layer", "textwidth", "textheight", "textthickness",
            "textangle", "linespacing", "mirrored", "bold", "italic", "knockout",
            "horizjustify", "vertjustify",
        },
        "PCB_FIELD": {
            "text", "position", "layer", "textwidth", "textheight", "textthickness",
            "textangle", "linespacing", "mirrored", "bold", "italic", "knockout",
            "horizjustify", "vertjustify",
        },
        "FP_TEXT": {
            "text", "position", "layer", "textwidth", "textheight", "textthickness",
            "textangle", "linespacing", "mirrored", "bold", "italic", "knockout",
            "horizjustify", "vertjustify",
        },
        "FP_SHAPE": {"shape", "start", "end", "layer", "width"},
    }[item_class]
    if item_class in {"PCB_SHAPE", "FP_SHAPE"} and value.get("shape") == 4:
        required = required - {"start", "end"} | {"polygon_geometry"}
    missing = required - set(value)
    if missing:
        raise FingerprintError(f"unsupported {item_class} fingerprint fields: {sorted(missing)}")
    return _map_geometry(value, lambda x, y: (x, y))


def fingerprints_by_uuid(board) -> dict[str, dict[str, Any]]:
    return {item_uuid(item): item_fingerprint(item) for item in iter_board_items(board)}


def semantic_item(fingerprint: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a fingerprint compared exactly. Zone outlines are left out: KiKit crops zones
    to the board outline in floating point, so they are compared within the outline tolerance
    instead (verify._verify_zone_outlines)."""
    value = dict(fingerprint)
    value.pop("filled_geometry", None)
    if value.get("class") == "ZONE":
        value.pop("outline_geometry", None)
    # KiCad reports some angles in [0, 360) and others (footprint orientation) in (-180, 180]
    if value.get("class") in {"PCB_SHAPE", "FP_SHAPE"} and value.get("shape") == 1:
        # KiCad keeps a rectangle's start at its top-left corner and re-sorts the corners when
        # the rectangle is turned; the rectangle is the same either way
        (x1, y1), (x2, y2) = value["start"], value["end"]
        value["start"], value["end"] = [min(x1, x2), min(y1, y2)], [max(x1, x2), max(y1, y2)]
        value["position"] = value["start"]
    for field in ("orientationdegrees", "textangle"):
        angle = value.get(field)
        if isinstance(angle, (int, float, str)) and not isinstance(angle, bool):
            value[field] = format(float(angle) % 360 + 0.0, ".15g")
    return value


def _inside(box, bounds) -> bool:
    left, top, right, bottom = bounds
    return (
        box.GetLeft() >= left
        and box.GetTop() >= top
        and box.GetRight() <= right
        and box.GetBottom() <= bottom
    )


def _intersects(box, bounds) -> bool:
    left, top, right, bottom = bounds
    return not (
        box.GetRight() < left
        or box.GetLeft() > right
        or box.GetBottom() < top
        or box.GetTop() > bottom
    )


def _transform_polyset(value: Any, transform: Callable[[int, int], tuple[int, int]]) -> Any:
    if not isinstance(value, list):
        return value
    output = []
    for polygon in value:
        if not isinstance(polygon, dict):
            continue
        output.append({
            "outline": _canonical_points([
                transform(point[0], point[1]) for point in polygon.get("outline", [])
            ]),
            "holes": sorted(
                _canonical_points([transform(point[0], point[1]) for point in ring])
                for ring in polygon.get("holes", [])
            ),
        })
    return sorted(output, key=semantic_digest)


def _quantized(point: tuple[int, int]) -> tuple[int, int]:
    return (int(point[0]), int(point[1]))


def _map_geometry(value: dict[str, Any], transform: Callable[[int, int], tuple[int, int]]) -> dict[str, Any]:
    def transformed(x, y):
        return _quantized(transform(x, y))

    output = dict(value)
    for field in _POINT_FIELDS:
        item = output.get(field)
        if not isinstance(item, list):
            continue
        if len(item) == 2:
            output[field] = list(transformed(item[0], item[1]))
    for field in ("outline_geometry", "polygon_geometry"):
        if field in output:
            output[field] = _transform_polyset(output[field], transformed)
    if isinstance(output.get("filled_geometry"), dict):
        output["filled_geometry"] = {
            layer: _transform_polyset(polygons, transformed)
            for layer, polygons in output["filled_geometry"].items()
        }
    return output


def _geometry_min(values: list[dict[str, Any]]) -> tuple[int, int]:
    points = []
    for value in values:
        for field in _POINT_FIELDS:
            item = value.get(field)
            if isinstance(item, list) and len(item) == 2:
                points.append((int(item[0]), int(item[1])))
    return (
        min((point[0] for point in points), default=0),
        min((point[1] for point in points), default=0),
    )


def _rotated_semantics(value: dict[str, Any], rotation: int) -> dict[str, Any]:
    output = dict(value)
    for field in ("orientationdegrees", "textangle"):
        angle = output.get(field)
        if angle is not None:
            output[field] = format((float(angle) + rotation) % 360, ".15g")
    return output


def _kept_upright(value: dict[str, Any], rotation: int) -> dict[str, Any]:
    """KiCad's keep-upright rule for footprint text when the footprint turns by `rotation`
    (measured on KiCad 10): text that would end at 180deg or more is turned back by 180deg and its
    justification mirrored, so it reads the same and stays in place. Turning by 0 changes nothing."""
    angle = value.get("textangle")
    if rotation % 360 == 0 or angle is None or float(angle) < 180:
        return value
    output = dict(value)
    output["textangle"] = format(float(angle) - 180, ".15g")
    for field in ("horizjustify", "vertjustify"):
        if isinstance(output.get(field), int):
            output[field] = -output[field]
    return output


def _kikit_text_adjustments(footprint) -> tuple[set[str], dict[str, float]]:
    """What KiKit's appendBoard does to the footprint's texts before turning it.

    It clears keep-upright on the PCB_FIELDs among the reference, the value and the graphical
    items and changes their angle by (draw angle without the flag - draw angle with it), so they
    look the same and then turn with the board. Returns the UUIDs of the other texts that keep
    the flag (KiCad keeps them upright when the footprint turns, see _kept_upright) and the angle
    change in degrees per cleared field. Asks KiCad for the draw angles, as KiKit does, and puts
    the flag back afterwards."""
    import pcbnew

    changes = {}
    for item in (*footprint.GraphicalItems(), footprint.Value(), footprint.Reference()):
        if isinstance(item, pcbnew.PCB_FIELD) and item.IsKeepUpright():
            actual = item.GetDrawRotation().AsDegrees()
            item.SetKeepUpright(False)
            try:
                changes[item_uuid(item)] = item.GetDrawRotation().AsDegrees() - actual
            finally:
                item.SetKeepUpright(True)
    kept = {
        item_uuid(item)
        for item in (*footprint.GetFields(), *footprint.GraphicalItems())
        if item_uuid(item) not in changes and getattr(item, "IsKeepUpright", lambda: False)()
    }
    return kept, changes


def _cropped_to_board(zone, board):
    """A copy of the zone cropped to the board outline, as KiKit's appendBoard crops every zone
    it places (kikit.panelize.cropZoneByPolygon)."""
    import pcbnew
    from kikit.panelize import cropZoneByPolygon
    from kikit.substrate import Substrate

    edges = [item for item in board.GetDrawings() if item.GetLayer() == pcbnew.Edge_Cuts]
    cropped = pcbnew.ZONE(zone)
    cropZoneByPolygon(cropped, Substrate(edges).exterior())
    return cropped


def _turned_text(value: dict[str, Any], degrees: float) -> dict[str, Any]:
    angle = value.get("textangle")
    if not degrees or angle is None:
        return value
    output = dict(value)
    output["textangle"] = format((float(angle) + degrees) % 360, ".15g")
    return output


def _profile(values: list[dict[str, Any]]) -> dict[str, Any]:
    origin_x, origin_y = _geometry_min(values)
    normalized = [
        _map_geometry(value, lambda x, y: (x - origin_x, y - origin_y))
        for value in values
    ]
    return {
        "semantic_multiset": multiset(semantic_item(value) for value in normalized),
        "geometry_origin_iu": [origin_x, origin_y],
        "items": normalized,
    }


def substrate_tolerance_iu(board) -> int:
    """How far the saved outline of a copy of this board can lie from the planned outline, in nm.

    KiKit turns the outline into a polygon whose exact points depend on where the board is
    placed, so the planned outline (built at the source position) and the saved one differ:
    - KiKit simplifies outlines with tolerance SHP_EPSILON (1 um), and which points that drops
      depends on the floating-point coordinates. The saved side is simplified at least four times
      (the board's substrate, the panel substrate after each union, serialisation, reading the
      saved panel back) and the plan once: 5 x SHP_EPSILON.
    - KiKit cuts an arc into max(angle * 128 // 360, 12) points. Only where angle * 128 / 360 is
      within float noise of a whole number (90 and 180 degree arcs, say) can a move change that
      count by one; two cuttings then lie within the chord error (sagitta) of the coarser,
      r * (1 - cos(angle / (2 * chords))). Circles always get 128 points and add nothing.
    """
    import math

    import pcbnew
    from kikit.common import SHP_EPSILON

    def points(angle: float) -> int:
        return max(int(angle * 128 // 360), 12)

    arc_error = 0.0
    for item in board.GetDrawings():
        if item.GetLayer() != pcbnew.Edge_Cuts or item.GetShape() != pcbnew.SHAPE_T_ARC:
            continue
        angle = abs(item.GetArcAngle().AsDegrees())
        fewest = points(angle - 0.01)
        if fewest == points(angle + 0.01):
            continue  # the point count cannot change with a move
        chords = max(fewest - 1, 1)  # n points make n - 1 chords
        arc_error = max(arc_error, item.GetRadius() * (1 - math.cos(math.radians(angle) / (2 * chords))))
    epsilon = cast(int, SHP_EPSILON)  # pcbnew.FromMM(0.001); its stub type is too wide
    return int(math.ceil(5 * epsilon + arc_error))


def _substrate_profiles(board, outline_bounds_iu, rotations) -> dict[str, list[dict[str, Any]]]:
    import pcbnew
    from kikit.substrate import Substrate

    edges = [item for item in board.GetDrawings() if item.GetLayer() == pcbnew.Edge_Cuts]
    material = Substrate(edges).substrates
    geometries = list(getattr(material, "geoms", [material]))
    profiles = {}
    for rotation in rotations:
        def transform(x, y, rotation=rotation):
            return rotate_in_area(int(round(x)), int(round(y)), outline_bounds_iu, rotation)

        polygons = []
        for geometry in geometries:
            polygons.append({
                "outline": _canonical_points([transform(x, y) for x, y in list(geometry.exterior.coords)[:-1]]),
                "holes": sorted(
                    _canonical_points([transform(x, y) for x, y in list(ring.coords)[:-1]])
                    for ring in geometry.interiors
                ),
            })
        profiles[str(rotation)] = sorted(polygons, key=semantic_digest)
    return profiles


def _is_npth(pad) -> bool:
    import pcbnew

    return int(pad.GetAttribute()) == int(pcbnew.PAD_ATTRIB_NPTH)


def source_copy_profile(board, source_area_iu, outline_bounds_iu, rotations=(0, 90)) -> dict[str, Any]:
    """What a copy of the board looks like in the panel, per rotation in `rotations` (degrees,
    multiples of 90), relative to the turned outline's top-left corner."""
    import pcbnew

    from kikit.common import collectEdges, collectFootprints, collectItems, collectZones
    from kikit.defs import Layer
    from kikit.panelize import expandRect

    from .kikit_adapter import box_from_bounds

    # The items KiKit's Panel.appendBoard takes, by its own rules: footprints whose origin, zones
    # whose centroid, and other items whose bounding box lies in the source area grown by the
    # widest Edge.Cuts line (appendBoard is called with its default tolerance, 0).
    edge_width = max((edge.GetWidth() for edge in collectEdges(board, Layer.Edge_Cuts)), default=0)
    area = expandRect(box_from_bounds(source_area_iu), edge_width)
    selected = []
    upright: set[str] = set()  # UUIDs of the texts KiCad keeps upright in the panel
    text_changes: dict[str, float] = {}  # angle change KiKit makes before turning, per UUID
    npth_count = 0
    for footprint in collectFootprints(board.GetFootprints(), area):
        items = [footprint] + list(footprint.GetFields()) + list(footprint.Pads()) + [
            item for item in footprint.GraphicalItems() if item.GetLayer() != pcbnew.Edge_Cuts
        ] + list(footprint.Zones())
        selected.extend(items)
        kept, changes = _kikit_text_adjustments(footprint)
        upright |= kept
        text_changes.update(changes)
        npth_count += sum(1 for pad in footprint.Pads() if _is_npth(pad))
    selected.extend(collectItems(board.GetTracks(), area))
    selected.extend(_cropped_to_board(zone, board) for zone in collectZones(board.Zones(), area))
    selected.extend(
        drawing for drawing in collectItems(board.GetDrawings(), area) if drawing.GetLayer() != pcbnew.Edge_Cuts
    )
    fingerprints = [
        _turned_text(item_fingerprint(item), text_changes.get(item_uuid(item), 0.0)) for item in selected
    ]
    keeps_upright = [item_uuid(item) in upright for item in selected]
    profiles = {}
    for rotation in rotations:
        def transform(x, y, rotation=rotation):
            return rotate_in_area(x, y, outline_bounds_iu, rotation)

        transformed = []
        for value, kept in zip(fingerprints, keeps_upright):
            value = _rotated_semantics(_map_geometry(value, transform), rotation)
            transformed.append(_kept_upright(value, rotation) if kept else value)
        profiles[str(rotation)] = _profile(transformed)
    return {
        "profile": PROFILE,
        "profiles": profiles,
        "selected_count": len(fingerprints),
        "npth_count": npth_count,
        "substrates": _substrate_profiles(board, outline_bounds_iu, rotations),
        "substrate_tolerance_iu": substrate_tolerance_iu(board),
    }


def saved_copy_profile(fingerprints: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return _profile([dict(value) for value in fingerprints])


def translated_profile_items(profile: Mapping[str, Any], x: int, y: int) -> list[dict[str, Any]]:
    return [
        _map_geometry(dict(value), lambda px, py: (px + x, py + y))
        for value in profile["items"]
    ]


def inventory_board(board) -> dict[str, int]:
    footprints = list(board.GetFootprints())
    pads = [pad for footprint in footprints for pad in footprint.Pads()]
    tracks = list(board.GetTracks())
    vias = [track for track in tracks if track.GetClass() == "PCB_VIA"]
    zones = list(board.Zones())
    drawings = list(board.GetDrawings())
    npth = [pad for pad in pads if _is_npth(pad)]
    return {
        "footprints": len(footprints),
        "pads": len(pads),
        "tracks_and_vias": len(tracks),
        "vias": len(vias),
        "zones": len(zones),
        "drawings": len(drawings),
        "npth_pads": len(npth),
    }
