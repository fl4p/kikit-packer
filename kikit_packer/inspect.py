from collections.abc import Iterable
import tempfile
from pathlib import Path

from .diagnostics import Diagnostic, warning
from .model import BoardInspection
from .protocol import file_sha256
from .stackup import parse_setup_digest, parse_stackup
from .titles import read_title_block


def _box_tuple(box) -> tuple[int, int, int, int]:
    return (box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom())


def _saved_setup_digest(board) -> str:
    """Digest of the board's setup as the running KiCad saves it. A file saved by an older KiCad
    has other setup keys than the panel KiCad writes now, so its own text cannot be compared."""
    with tempfile.TemporaryDirectory(prefix="kikit-packer-setup-") as directory:
        resaved = Path(directory) / "board.kicad_pcb"
        board.Save(str(resaved))
        return parse_setup_digest(resaved)


def load_as_saved(path: Path, bake: bool = False):
    """The board as the running KiCad saves it, loaded back. KiCad upgrades older files on
    saving (a KiCad 9 pad on "F&B.Cu" is written as "*.Cu"), and the panel is such a save, so
    the copy expected in it must come from the same round trip. With `bake`, text variables in
    the board's texts are expanded first, as KiKit's appendBoard(bakeText=True) does, against
    the board's title block and the project beside it."""
    import pcbnew

    board = pcbnew.LoadBoard(str(path))
    if board is None:
        raise RuntimeError(f"pcbnew could not load {path}")
    if bake:
        from kikit.panelize import bakeTextVars

        bakeTextVars(board)
    with tempfile.TemporaryDirectory(prefix="kikit-packer-resave-") as directory:
        resaved = Path(directory) / Path(path).name
        board.Save(str(resaved))
        return pcbnew.LoadBoard(str(resaved))


def inspect_board(path: Path, source_id: str) -> BoardInspection:
    import pcbnew
    from kikit.panelize import findBoardBoundingBox

    board = pcbnew.LoadBoard(str(path))
    if board is None:
        raise RuntimeError(f"pcbnew could not load {path}")
    edge_bbox = findBoardBoundingBox(board)
    if edge_bbox.GetWidth() <= 0 or edge_bbox.GetHeight() <= 0:
        raise RuntimeError(f"board has an empty outline: {path}")
    full_bbox = pcbnew.BOX2I(edge_bbox.GetPosition(), edge_bbox.GetSize())
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            full_bbox.Merge(pad.GetBoundingBox())
        for graphic in footprint.GraphicalItems():
            if pcbnew.IsCopperLayer(graphic.GetLayer()):
                full_bbox.Merge(graphic.GetBoundingBox())
    for track in board.GetTracks():
        full_bbox.Merge(track.GetBoundingBox())
    for drawing in board.GetDrawings():
        if pcbnew.IsCopperLayer(drawing.GetLayer()):
            full_bbox.Merge(drawing.GetBoundingBox())
    diagnostics: list[Diagnostic] = []
    for zone in board.Zones():
        bounds = zone.GetBoundingBox()
        if (
            bounds.GetLeft() < full_bbox.GetLeft()
            or bounds.GetRight() > full_bbox.GetRight()
            or bounds.GetTop() < full_bbox.GetTop()
            or bounds.GetBottom() > full_bbox.GetBottom()
        ):
            diagnostics.append(warning(
                "ZONE_OUTSIDE_PACKED_EXTENT",
                f"/sources/{source_id}",
                "zone outline extends beyond the packed copper extent",
                zone=zone.GetZoneName() or zone.GetNetname(),
            ))
    enabled = board.GetEnabledLayers()
    copper_layers = tuple(
        board.GetLayerName(layer)
        for layer in enabled.CuStack()
        if pcbnew.IsCopperLayer(layer)
    )
    stackup = parse_stackup(path)
    has_stackup = bool(getattr(board.GetDesignSettings(), "m_HasStackup", False))
    if has_stackup != stackup["present"]:
        raise RuntimeError(f"pcbnew stackup presence disagrees with board syntax: {path}")
    if stackup["present"] and not stackup["verified"]:
        raise RuntimeError(
            f"explicit stackup could not be fully normalized for {path}: "
            f"unknown={stackup.get('unknown_keys', [])} problems={stackup.get('problems', [])}"
        )
    return BoardInspection(
        source_id=source_id,
        path=path,
        sha256=file_sha256(path),
        outline_bounds_iu=_box_tuple(edge_bbox),
        copper_bounds_iu=_box_tuple(full_bbox),
        copper_layers=copper_layers,
        copper_layer_count=board.GetCopperLayerCount(),
        thickness_iu=board.GetDesignSettings().GetBoardThickness(),
        setup_sha256=_saved_setup_digest(board),
        stackup=stackup,
        title_block=read_title_block(board),
        diagnostics=tuple(diagnostics),
    )


def validate_authority(
    authority: BoardInspection,
    sources: Iterable[BoardInspection],
    allow_mixed_layers: bool,
    allow_mixed_thickness: bool,
) -> tuple[Diagnostic, ...]:
    diagnostics: list[Diagnostic] = []
    authority_stackup = authority.stackup or {}
    if authority_stackup.get("present") and not authority_stackup.get("verified"):
        raise RuntimeError(f"authority {authority.path} has an unverified explicit stackup")
    authority_layers = set(authority.copper_layers)
    for source in sources:
        source_layers = set(source.copper_layers)
        if not source_layers.issubset(authority_layers):
            raise RuntimeError(f"source {source.path} has copper layers absent from authority")
        if source_layers != authority_layers:
            if not allow_mixed_layers:
                raise RuntimeError(f"source {source.path} layer set differs from authority")
            diagnostics.append(warning(
                "MIXED_LAYER_COUNT",
                f"/sources/{source.source_id}",
                "source uses a strict subset of authority copper layers",
                source_layers=list(source.copper_layers),
                authority_layers=list(authority.copper_layers),
            ))
        if source.thickness_iu != authority.thickness_iu:
            if not allow_mixed_thickness:
                raise RuntimeError(f"source {source.path} thickness differs from authority")
            diagnostics.append(warning(
                "MIXED_THICKNESS",
                f"/sources/{source.source_id}",
                "source thickness will be coerced to authority thickness",
                source_thickness_iu=source.thickness_iu,
                authority_thickness_iu=authority.thickness_iu,
            ))
        a_stack = authority.stackup or {}
        s_stack = source.stackup or {}
        if s_stack.get("present") and not s_stack.get("verified"):
            raise RuntimeError(f"source {source.path} has an unverified explicit stackup")
        if source.copper_layer_count != authority.copper_layer_count and s_stack.get("present"):
            raise RuntimeError(f"mixed-layer source {source.path} has an explicit stackup")
        if source.copper_layer_count == authority.copper_layer_count and (a_stack.get("present") or s_stack.get("present")):
            if not a_stack.get("verified") or not s_stack.get("verified"):
                raise RuntimeError(f"explicit stackup comparison is unverified for {source.path}")
            if a_stack.get("descriptor") != s_stack.get("descriptor"):
                raise RuntimeError(f"source {source.path} explicit stackup differs from authority")
    return tuple(diagnostics)
