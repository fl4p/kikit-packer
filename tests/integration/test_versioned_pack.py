import copy
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "example"
FIXTURES = ROOT / "tests/fixtures"


def add_refilled_internal_cutout(pcbnew, board_path: Path):
    board = pcbnew.LoadBoard(str(board_path))
    center = board.GetBoardEdgesBoundingBox().GetCenter()
    cutout = pcbnew.PCB_SHAPE(board)
    cutout.SetShape(pcbnew.SHAPE_T_CIRCLE)
    cutout.SetLayer(pcbnew.Edge_Cuts)
    cutout.SetCenter(center)
    cutout.SetEnd(pcbnew.VECTOR2I(center.x + pcbnew.FromMM(1), center.y))
    cutout.SetWidth(pcbnew.FromMM(0.05))
    board.Add(cutout)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    board.Save(str(board_path))


def add_refilled_rectangular_cutout(pcbnew, board_path: Path):
    board = pcbnew.LoadBoard(str(board_path))
    center = board.GetBoardEdgesBoundingBox().GetCenter()
    radius = pcbnew.FromMM(1)
    points = [
        pcbnew.VECTOR2I(center.x - radius, center.y - radius),
        pcbnew.VECTOR2I(center.x + radius, center.y - radius),
        pcbnew.VECTOR2I(center.x + radius, center.y + radius),
        pcbnew.VECTOR2I(center.x - radius, center.y + radius),
    ]
    for start, end in zip(points, points[1:] + points[:1]):
        edge = pcbnew.PCB_SHAPE(board)
        edge.SetShape(pcbnew.SHAPE_T_SEGMENT)
        edge.SetLayer(pcbnew.Edge_Cuts)
        edge.SetStart(start)
        edge.SetEnd(end)
        edge.SetWidth(pcbnew.FromMM(0.05))
        board.Add(edge)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    board.Save(str(board_path))


def remove_refilled_internal_cutout(pcbnew, board_path: Path):
    add_refilled_internal_cutout(pcbnew, board_path)
    board = pcbnew.LoadBoard(str(board_path))
    cutout = next(
        item
        for item in board.GetDrawings()
        if item.GetLayer() == pcbnew.Edge_Cuts and item.GetShape() == pcbnew.SHAPE_T_CIRCLE
    )
    board.Remove(cutout)
    board.Save(str(board_path))


def project(output: Path, single=False):
    boards = [{"board": str(EXAMPLE / "safe/main.kicad_pcb"), "qty": 1, "margin_mm": 2}]
    if not single:
        boards.append({"board": str(EXAMPLE / "safe/long.kicad_pcb"), "qty": 2, "margin_mm": 1})
    return {
        "version": 1,
        "panel": {
            "authority": {"board": str(EXAMPLE / "safe/main.kicad_pcb"), "reference_only": False},
            "output": str(output),
            "max_width_mm": 100,
            "max_height_mm": 1000,
            "tabs": {"mode": "flat-edge" if single else "fixed", "width_mm": 2},
            "cuts": {"mode": "none"},
            "post": {
                "mill_radius_mm": 0,
                "verify_refill_areas": True,
            },
        },
        "boards": boards,
    }


@pytest.mark.parametrize("single", [False, True])
def test_versioned_pack_and_manifest(tmp_path: Path, single: bool):
    pytest.importorskip("pcbnew")
    output = tmp_path / "panel.kicad_pcb"
    project_path = tmp_path / "project.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(project(output, single), sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    manifest_path = Path(str(output) + ".panel.json")
    manifest = json.loads(manifest_path.read_text())
    assert manifest["kind"] == "kikit-packer.manifest"
    assert len(manifest["instances"]) == (1 if single else 3)
    import pcbnew

    assert pcbnew.LoadBoard(str(output)).GetTitleBlock().GetTitle() == ("main" if single else "main + 2x long")
    refill_check = manifest["plugin_result"]["refill_area_check"]
    assert refill_check["enabled"] is True
    assert refill_check["status"] == "passed"
    assert refill_check["canonical_refill"]["status"] == "refilled"
    assert len(refill_check["source_checks"]) == (1 if single else 2)
    if single:
        board_artifact = next(
            item for item in manifest["plugin_result"]["artifacts"] if item["kind"] == "board"
        )
        assert refill_check["board_sha256"] == board_artifact["sha256"]
        assert set(refill_check["input_sha256"]) == {"board", "kicad_pro", "kicad_dru"}
    assert output.is_file()


def test_refill_verification_can_be_skipped(tmp_path: Path):
    output = tmp_path / "skipped.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["post"]["verify_refill_areas"] = False
    project_path = tmp_path / "skipped.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    manifest = json.loads(Path(str(output) + ".panel.json").read_text())
    assert manifest["plugin_result"]["refill_area_check"] == {
        "enabled": False,
        "source_checks": [],
        "status": "skipped",
    }


def test_example_mousebites_are_classified_from_saved_output(tmp_path: Path):
    output = tmp_path / "mousebites.kicad_pcb"
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "kikit_packer",
            "pack",
            str(EXAMPLE / "project.yaml"),
            "--output",
            str(output),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    manifest = json.loads(Path(str(output) + ".panel.json").read_text())
    assert manifest["verification"]["cut_inventory"]["mode"] == "mousebites"
    assert manifest["verification"]["cut_inventory"]["npth_pads"] > 0
    assert len(manifest["verification"]["tab_connectivity"]["components"]) == 1


def test_mousebite_position_mutation_is_rejected(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, file_sha256, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_result

    root = None
    try:
        root, plan, contract = prepare_run(load_project(EXAMPLE / "project.yaml"))
        run(root / "run-contract.json")
        staged = root / contract["staged_output"]
        board = pcbnew.LoadBoard(str(staged))
        footprint = next(fp for fp in board.GetFootprints() if fp.GetReference().startswith("KiKit_MB_"))
        pad = list(footprint.Pads())[0]
        pad.SetPosition(pad.GetPosition() + pcbnew.VECTOR2I(pcbnew.FromMM(0.05), 0))  # beyond the outline tolerance
        board.Save(str(staged))
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        for artifact in result["artifacts"]:
            artifact_path = root / artifact["path"]
            artifact["sha256"] = file_sha256(artifact_path)
            result["refill_area_check"]["input_sha256"][artifact["kind"]] = artifact["sha256"]
        result["refill_area_check"]["board_sha256"] = file_sha256(staged)
        atomic_write_json(result_path, result)
        with pytest.raises(VerificationError, match="mousebite"):
            verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def test_rotated_semantic_rich_board_is_verified_from_saved_output(tmp_path: Path):
    pytest.importorskip("pcbnew")
    output = tmp_path / "rich-panel.kicad_pcb"
    data = project(output, single=True)
    source = str(FIXTURES / "semantic-rich.kicad_pcb")
    data["panel"]["authority"]["board"] = source
    data["panel"]["max_width_mm"] = 25
    data["panel"]["max_height_mm"] = 50
    data["boards"][0]["board"] = source
    project_path = tmp_path / "rich.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    manifest = json.loads(Path(str(output) + ".panel.json").read_text())
    assert manifest["instances"][0]["packing_rotation_deg"] == 90
    assert manifest["verification"]["source_profiles"]["expected_items"] == 10
    assert manifest["plugin_result"]["inventories"]["saved_output"] == {
        "drawings": 5,
        "footprints": 1,
        "npth_pads": 0,
        "pads": 1,
        "tracks_and_vias": 2,
        "vias": 1,
        "zones": 1,
    }


def add_protruding_copper(pcbnew, board_path: Path, length_mm: float = 4):
    """A copper line sticking out past the right board edge, like a connector pad: the board's
    copper bounds, and so its source area, no longer sit centred around the outline."""
    board = pcbnew.LoadBoard(str(board_path))
    box = board.GetBoardEdgesBoundingBox()
    line = pcbnew.PCB_SHAPE(board)
    line.SetShape(pcbnew.SHAPE_T_SEGMENT)
    line.SetLayer(pcbnew.F_Cu)
    line.SetStart(pcbnew.VECTOR2I(box.GetRight() - pcbnew.FromMM(2), box.GetCenter().y))
    line.SetEnd(pcbnew.VECTOR2I(box.GetRight() + pcbnew.FromMM(length_mm), box.GetCenter().y))
    line.SetWidth(pcbnew.FromMM(0.15))
    board.Add(line)
    board.Save(str(board_path))


def test_boards_at_all_four_angles_are_verified(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "rich.kicad_pcb"
    shutil.copyfile(FIXTURES / "semantic-rich.kicad_pcb", source)
    add_protruding_copper(pcbnew, source, 1)  # 4 mm: KiKit leaves tab stubs in this layout
    output = tmp_path / "angles-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["panel"]["max_width_mm"] = 200
    data["panel"]["tabs"]["mode"] = "fixed"
    data["boards"] = [
        {"board": str(source), "qty": 1, "margin_mm": 1, "rotate": angle} for angle in (0, 90, 180, 270)
    ]
    project_path = tmp_path / "angles.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    manifest = json.loads(Path(str(output) + ".panel.json").read_text())
    instances = manifest["instances"]
    assert [item["packing_rotation_deg"] for item in instances] == [0, 90, 180, 270]
    assert [item["append"]["origin"] for item in instances] == ["top-left", "top-right", "bottom-right", "bottom-left"]
    # each copy's profile holds only the angle it is placed at
    assert [sorted(item["expected_inventory"]["profiles"]) for item in instances] == [["0"], ["90"], ["180"], ["270"]]
    assert manifest["verification"]["source_profiles"]["expected_items"] == 4 * 11


def add_plain_graphics(pcbnew, board_path: Path):
    """Items whose unused KiCad fields once broke verification: a plain line, a circle, a filled
    polygon, and a zone reaching past the board edge (KiKit crops it to the outline)."""
    board = pcbnew.LoadBoard(str(board_path))
    box = board.GetBoardEdgesBoundingBox()
    left, top, mm = box.GetLeft(), box.GetTop(), pcbnew.FromMM(1)

    def point(x, y):
        return pcbnew.VECTOR2I(left + int(x * mm), top + int(y * mm))

    line = pcbnew.PCB_SHAPE(board)
    line.SetShape(pcbnew.SHAPE_T_SEGMENT)
    line.SetStart(point(2, 2))
    line.SetEnd(point(8, 2))
    circle = pcbnew.PCB_SHAPE(board)
    circle.SetShape(pcbnew.SHAPE_T_CIRCLE)
    circle.SetCenter(point(5, 15))
    circle.SetEnd(point(6, 15))
    polygon = pcbnew.PCB_SHAPE(board)
    polygon.SetShape(pcbnew.SHAPE_T_POLY)
    polygon.SetPolyPoints([point(10, 14), point(14, 14), point(12, 17)])
    polygon.SetFilled(True)
    for shape in (line, circle, polygon):
        shape.SetLayer(pcbnew.F_SilkS)
        shape.SetWidth(pcbnew.FromMM(0.15))
        board.Add(shape)
    keepout = pcbnew.ZONE(board)
    keepout.SetIsRuleArea(True)
    keepout.SetLayer(pcbnew.B_Cu)
    outline = keepout.Outline()
    outline.NewOutline()
    for x, y in ((-3, -3), (8, -3), (8, 6), (-3, 6)):
        outline.Append(left + int(x * mm), top + int(y * mm))
    board.Add(keepout)
    board.Save(str(board_path))


def test_plain_graphics_and_cropped_zones_are_verified_at_all_angles(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "plain.kicad_pcb"
    shutil.copyfile(FIXTURES / "semantic-rich.kicad_pcb", source)
    add_plain_graphics(pcbnew, source)
    output = tmp_path / "plain-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["panel"]["max_width_mm"] = 200
    data["panel"]["tabs"]["mode"] = "fixed"
    data["panel"]["post"]["verify_refill_areas"] = False
    data["boards"] = [
        {"board": str(source), "qty": 1, "margin_mm": 1, "rotate": angle} for angle in (0, 90, 180, 270)
    ]
    project_path = tmp_path / "plain.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def test_authority_plot_settings_and_older_setup_keys_are_kept(tmp_path: Path):
    """An authority with its own plot settings, in a file with a setup key older KiCad versions
    wrote: the panel gets the plot settings, and the setup check compares like with like."""
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "main.kicad_pcb"
    board = pcbnew.LoadBoard(str(EXAMPLE / "safe/main.kicad_pcb"))
    options = board.GetPlotOptions()
    options.SetOutputDirectory("plots")
    options.SetDrillMarksType(pcbnew.DRILL_MARKS_NO_DRILL_SHAPE)
    board.SetPlotOptions(options)
    board.Save(str(source))
    text = source.read_text(encoding="utf-8")
    source.write_text(text.replace("\t(setup\n", "\t(setup\n\t\t(last_trace_width 0.25)\n", 1), encoding="utf-8")
    output = tmp_path / "plot-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["boards"][0]["board"] = str(source)
    project_path = tmp_path / "plot.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    saved = pcbnew.LoadBoard(str(output)).GetPlotOptions()
    assert saved.GetOutputDirectory() == "plots"
    assert saved.GetDrillMarksType() == pcbnew.DRILL_MARKS_NO_DRILL_SHAPE


def write_rounded_board(pcbnew, board_path: Path):
    """semantic-rich with its outline replaced by a 30 x 20 mm rectangle with 2 mm corners whose
    arcs are drawn through a mid point that puts their centres off the nm grid (as KiCad saves
    many real boards). KiKit's outline polygon of such a board depends on where it is placed."""
    board = pcbnew.LoadBoard(str(FIXTURES / "semantic-rich.kicad_pcb"))
    for item in [item for item in board.GetDrawings() if item.GetLayer() == pcbnew.Edge_Cuts]:
        board.Delete(item)  # Remove() leaves pcbnew objects that crash at garbage collection
    mm = pcbnew.FromMM(1)

    def point(x, y):
        return pcbnew.VECTOR2I(int(round(x * mm)), int(round(y * mm)))

    def add(shape, *points):
        item = pcbnew.PCB_SHAPE(board)
        item.SetShape(shape)
        item.SetLayer(pcbnew.Edge_Cuts)
        item.SetWidth(pcbnew.FromMM(0.05))
        if shape == pcbnew.SHAPE_T_ARC:
            item.SetArcGeometry(*points)
        else:
            item.SetStart(points[0])
            item.SetEnd(points[1])
        board.Add(item)

    w, h, r, m = 30, 20, 2, 0.586  # m: the mid point of a 2 mm corner, rounded like KiCad's files
    add(pcbnew.SHAPE_T_SEGMENT, point(r, 0), point(w - r, 0))
    add(pcbnew.SHAPE_T_SEGMENT, point(w, r), point(w, h - r))
    add(pcbnew.SHAPE_T_SEGMENT, point(w - r, h), point(r, h))
    add(pcbnew.SHAPE_T_SEGMENT, point(0, h - r), point(0, r))
    add(pcbnew.SHAPE_T_ARC, point(0, r), point(m, m), point(r, 0))
    add(pcbnew.SHAPE_T_ARC, point(w - r, 0), point(w - m, m), point(w, r))
    add(pcbnew.SHAPE_T_ARC, point(w, h - r), point(w - m, h - m), point(w - r, h))
    add(pcbnew.SHAPE_T_ARC, point(r, h), point(m, h - m), point(0, h - r))
    board.Save(str(board_path))


def test_rounded_outline_with_off_grid_arcs_is_verified(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "rounded.kicad_pcb"
    write_rounded_board(pcbnew, source)
    output = tmp_path / "rounded-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["panel"]["max_width_mm"] = 200
    data["panel"]["tabs"]["mode"] = "fixed"
    data["panel"]["cuts"] = {"mode": "mousebites", "drill_mm": 0.5, "spacing_mm": 0.8, "offset_mm": 0, "prolong_mm": 0}
    data["panel"]["post"]["verify_refill_areas"] = False
    data["boards"] = [{"board": str(source), "qty": 1, "margin_mm": 1, "rotate": angle} for angle in (0, 90, 180, 270)]
    project_path = tmp_path / "rounded.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def add_real_board_quirks(pcbnew, board_path: Path):
    """What made real boards fail item verification: a footprint whose silkscreen reaches past
    the source area (KiKit takes a footprint by its origin), a zone KiKit crops at a rounded
    corner, a rectangle (KiCad re-sorts its corners when turned), small graphic arcs (KiCad
    recomputes their centre on loading), a track arc (whose radius is a float) and coordinates
    that are not multiples of 10 nm."""
    board = pcbnew.LoadBoard(str(board_path))
    box = board.GetBoardEdgesBoundingBox()
    mm = pcbnew.FromMM(1)
    footprint = next(iter(board.GetFootprints()))
    line = pcbnew.PCB_SHAPE(footprint)
    line.SetShape(pcbnew.SHAPE_T_SEGMENT)
    line.SetLayer(pcbnew.F_SilkS)
    line.SetWidth(pcbnew.FromMM(0.15))
    line.SetStart(footprint.GetPosition())
    line.SetEnd(pcbnew.VECTOR2I(box.GetRight() + 3 * mm, footprint.GetPosition().y))
    footprint.Add(line)
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.B_Cu)
    zone.SetIsRuleArea(True)
    outline = zone.Outline()
    outline.NewOutline()
    for x, y in ((-2, -2), (6, -2), (6, 5), (-2, 5)):
        outline.Append(box.GetLeft() + x * mm, box.GetTop() + y * mm)
    board.Add(zone)
    corner = pcbnew.VECTOR2I(box.GetLeft() + 3 * mm, box.GetTop() + 3 * mm)
    rectangle = pcbnew.PCB_SHAPE(board)
    rectangle.SetShape(pcbnew.SHAPE_T_RECTANGLE)
    rectangle.SetLayer(pcbnew.F_Fab)
    rectangle.SetWidth(pcbnew.FromMM(0.1))
    rectangle.SetStart(corner)
    rectangle.SetEnd(corner + pcbnew.VECTOR2I(4 * mm, 2 * mm))
    board.Add(rectangle)
    for index in range(8):  # small quarter arcs, like the corners of a drawn rounded box
        arc = pcbnew.PCB_SHAPE(board)
        arc.SetShape(pcbnew.SHAPE_T_ARC)
        arc.SetLayer(pcbnew.F_SilkS)
        arc.SetWidth(pcbnew.FromMM(0.15))
        center = corner + pcbnew.VECTOR2I(index * 600_000 + 50_000, 4 * mm + index * 150_000)
        arc.SetCenter(center)
        arc.SetStart(center + pcbnew.VECTOR2I(-700_000, 0))
        arc.SetArcAngleAndEnd(pcbnew.EDA_ANGLE(90, pcbnew.DEGREES_T), True)
        board.Add(arc)
    track_arc = pcbnew.PCB_ARC(board)
    track_arc.SetLayer(pcbnew.F_Cu)
    track_arc.SetWidth(pcbnew.FromMM(0.25))
    track_arc.SetStart(corner + pcbnew.VECTOR2I(0, 7 * mm))
    track_arc.SetMid(corner + pcbnew.VECTOR2I(1_234_567, 6 * mm + 333_333))
    track_arc.SetEnd(corner + pcbnew.VECTOR2I(3 * mm, 7 * mm))
    board.Add(track_arc)
    shift = pcbnew.VECTOR2I(12_345, 6_789)
    for item in [*board.GetFootprints(), *board.GetTracks(), *board.Zones(), *board.GetDrawings()]:
        item.Move(shift)
    board.Save(str(board_path))


def test_real_board_quirks_are_verified_at_all_angles(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "quirks.kicad_pcb"
    write_rounded_board(pcbnew, source)
    add_real_board_quirks(pcbnew, source)
    output = tmp_path / "quirks-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["panel"]["max_width_mm"] = 200
    data["panel"]["tabs"]["mode"] = "fixed"
    data["panel"]["post"]["verify_refill_areas"] = False
    data["boards"] = [{"board": str(source), "qty": 1, "margin_mm": 1, "rotate": angle} for angle in (0, 90, 180, 270)]
    project_path = tmp_path / "quirks.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def test_source_saved_by_older_kicad_is_verified(tmp_path: Path):
    """KiCad 9 wrote a through-hole pad on both outer layers as "F&B.Cu"; KiCad 10 loads that as
    F.Cu and B.Cu but saves it as "*.Cu", so the saved panel differs from the loaded source."""
    source_text = (FIXTURES / "semantic-rich.kicad_pcb").read_text()
    pad_layers = '(drill 1)\n\t\t\t(layers "*.Cu" "*.Mask")'
    assert source_text.count(pad_layers) == 1
    source = tmp_path / "older.kicad_pcb"
    source.write_text(source_text.replace(pad_layers, '(drill 1)\n\t\t\t(layers "F&B.Cu" "*.Mask")'))
    output = tmp_path / "older-panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["boards"][0]["board"] = str(source)
    project_path = tmp_path / "older.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


def _assert_saved_mutation_rejected(
    tmp_path: Path, mutate, source_path: Path = FIXTURES / "semantic-rich.kicad_pcb", match: str = "geometry or fabrication",
    configure=None,
):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, file_sha256, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_output, verify_result

    output = tmp_path / "mutated.kicad_pcb"
    data = project(output, single=True)
    source = str(source_path)
    data["panel"]["authority"]["board"] = source
    data["boards"][0]["board"] = source
    if configure is not None:
        configure(data)
    project_path = tmp_path / "mutated.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(project_path))
        run(root / "run-contract.json")
        staged = root / contract["staged_output"]
        board = pcbnew.LoadBoard(str(staged))
        mutate(pcbnew, board)
        board.Save(str(staged))
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        board_hash = file_sha256(staged)
        for artifact in result["artifacts"]:
            artifact_path = root / artifact["path"]
            artifact["sha256"] = file_sha256(artifact_path)
            result["refill_area_check"]["input_sha256"][artifact["kind"]] = artifact["sha256"]
        result["refill_area_check"]["board_sha256"] = board_hash
        # a consistent forgery: the inventory matches the mutated board, so only the check
        # under test can catch it
        result["inventories"]["saved_output"] = verify_output(staged)
        atomic_write_json(result_path, result)
        with pytest.raises(VerificationError, match=match):
            verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def _source_with_pad_details(pcbnew, path: Path):
    """semantic-rich plus details the fingerprint once missed: a trapezoid pad, a pad with its own
    back-layer size, a keepout zone owned by a footprint, a graphic arc (fingerprinted by its
    midpoint), a rectangle (whose corners KiCad re-sorts), a via with its own back-layer diameter
    and a track arc."""
    board = pcbnew.LoadBoard(str(FIXTURES / "semantic-rich.kicad_pcb"))
    box = board.GetBoardEdgesBoundingBox()
    mm = pcbnew.FromMM(1)
    footprint = pcbnew.FOOTPRINT(board)
    footprint.SetReference("PD1")
    footprint.SetPosition(pcbnew.VECTOR2I(box.GetLeft() + 4 * mm, box.GetTop() + 4 * mm))
    board.Add(footprint)
    trapezoid = pcbnew.PAD(footprint)
    trapezoid.SetNumber("1")
    trapezoid.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    trapezoid.SetLayerSet(pcbnew.PAD.SMDMask())
    trapezoid.SetShape(pcbnew.F_Cu, pcbnew.PAD_SHAPE_TRAPEZOID)
    trapezoid.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I(mm, mm))
    trapezoid.SetDelta(pcbnew.F_Cu, pcbnew.VECTOR2I(0, mm // 10))
    trapezoid.SetPosition(footprint.GetPosition())
    footprint.Add(trapezoid)
    stacked = pcbnew.PAD(footprint)
    stacked.SetNumber("2")
    stacked.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    stacked.SetLayerSet(pcbnew.PAD.PTHMask())
    stacked.Padstack().SetMode(pcbnew.PADSTACK.MODE_FRONT_INNER_BACK)
    stacked.SetSize(pcbnew.B_Cu, pcbnew.VECTOR2I(2 * mm, 2 * mm))
    stacked.SetPosition(footprint.GetPosition() + pcbnew.VECTOR2I(3 * mm, 0))
    footprint.Add(stacked)
    keepout = pcbnew.ZONE(footprint)
    keepout.SetLayer(pcbnew.F_Cu)
    keepout.SetIsRuleArea(True)
    keepout.SetDoNotAllowTracks(True)
    outline = keepout.Outline()
    outline.NewOutline()
    for x, y in ((-1, 2), (5, 2), (5, 4), (-1, 4)):
        outline.Append(footprint.GetPosition().x + x * mm, footprint.GetPosition().y + y * mm)
    footprint.Add(keepout)
    origin = footprint.GetPosition()
    arc = pcbnew.PCB_SHAPE(board)
    arc.SetShape(pcbnew.SHAPE_T_ARC)
    arc.SetLayer(pcbnew.F_SilkS)
    arc.SetWidth(pcbnew.FromMM(0.15))
    arc.SetArcGeometry(origin + pcbnew.VECTOR2I(0, 6 * mm), origin + pcbnew.VECTOR2I(2 * mm, 5 * mm),
                       origin + pcbnew.VECTOR2I(4 * mm, 6 * mm))
    board.Add(arc)
    rectangle = pcbnew.PCB_SHAPE(board)
    rectangle.SetShape(pcbnew.SHAPE_T_RECTANGLE)
    rectangle.SetLayer(pcbnew.F_Fab)
    rectangle.SetWidth(pcbnew.FromMM(0.1))
    rectangle.SetStart(origin + pcbnew.VECTOR2I(0, 8 * mm))
    rectangle.SetEnd(origin + pcbnew.VECTOR2I(4 * mm, 9 * mm))
    board.Add(rectangle)
    via = pcbnew.PCB_VIA(board)
    via.SetPosition(origin + pcbnew.VECTOR2I(6 * mm, 0))
    via.SetDrill(pcbnew.FromMM(0.3))
    via.Padstack().SetMode(pcbnew.PADSTACK.MODE_FRONT_INNER_BACK)
    via.SetWidth(pcbnew.F_Cu, pcbnew.FromMM(0.6))
    via.SetWidth(pcbnew.B_Cu, pcbnew.FromMM(0.8))
    board.Add(via)
    track_arc = pcbnew.PCB_ARC(board)
    track_arc.SetLayer(pcbnew.B_Cu)
    track_arc.SetWidth(pcbnew.FromMM(0.25))
    track_arc.SetStart(origin + pcbnew.VECTOR2I(0, 10 * mm))
    track_arc.SetMid(origin + pcbnew.VECTOR2I(2 * mm, 9 * mm))
    track_arc.SetEnd(origin + pcbnew.VECTOR2I(4 * mm, 10 * mm))
    board.Add(track_arc)
    board.Save(str(path))


def _pad_details_footprint(board):
    return next(footprint for footprint in board.GetFootprints() if footprint.GetReference() == "PD1")


def test_saved_padstack_zone_arc_and_rectangle_mutations_are_rejected(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "pad-details.kicad_pcb"
    _source_with_pad_details(pcbnew, source)

    def trapezoid_delta(pcbnew, board):
        pad = next(pad for pad in _pad_details_footprint(board).Pads() if pad.GetNumber() == "1")
        pad.SetDelta(pcbnew.F_Cu, pcbnew.VECTOR2I(0, pcbnew.FromMM(0.3)))

    def back_layer_size(pcbnew, board):
        pad = next(pad for pad in _pad_details_footprint(board).Pads() if pad.GetNumber() == "2")
        pad.SetSize(pcbnew.B_Cu, pcbnew.VECTOR2I(pcbnew.FromMM(4), pcbnew.FromMM(2)))

    def keepout_moved(pcbnew, board):
        next(iter(_pad_details_footprint(board).Zones())).Move(pcbnew.VECTOR2I(pcbnew.FromMM(1), 0))

    def keepout_dropped(_pcbnew, board):
        footprint = _pad_details_footprint(board)
        footprint.Delete(next(iter(footprint.Zones())))

    def silk_arc(board):
        return next(item for item in board.GetDrawings() if item.GetClass() == "PCB_SHAPE"
                    and item.GetShape() == pcbnew.SHAPE_T_ARC and item.GetLayer() == pcbnew.F_SilkS)

    def arc_bulge(pcbnew, board):
        arc = silk_arc(board)
        arc.SetArcGeometry(arc.GetStart(), arc.GetArcMid() + pcbnew.VECTOR2I(0, -pcbnew.FromMM(0.5)), arc.GetEnd())

    def rectangle_resized(pcbnew, board):
        rectangle = next(item for item in board.GetDrawings() if item.GetClass() == "PCB_SHAPE"
                         and item.GetShape() == pcbnew.SHAPE_T_RECTANGLE and item.GetLayer() == pcbnew.F_Fab)
        rectangle.SetEnd(rectangle.GetEnd() + pcbnew.VECTOR2I(pcbnew.FromMM(0.1), 0))

    def stacked_via(board):
        return next(track for track in board.GetTracks() if track.GetClass() == "PCB_VIA"
                    and track.Padstack().Mode() == pcbnew.PADSTACK.MODE_FRONT_INNER_BACK)

    def via_back_wider(pcbnew, board):
        stacked_via(board).SetWidth(pcbnew.B_Cu, pcbnew.FromMM(2.4))

    def via_back_narrower(pcbnew, board):
        stacked_via(board).SetWidth(pcbnew.B_Cu, pcbnew.FromMM(0.4))

    def track_arc_flipped(pcbnew, board):
        arc = next(track for track in board.GetTracks() if track.GetClass() == "PCB_ARC")
        start, end = arc.GetStart(), arc.GetEnd()
        arc.SetMid(pcbnew.VECTOR2I(arc.GetMid().x, 2 * start.y - arc.GetMid().y))
        arc.SetStart(start)
        arc.SetEnd(end)

    for index, (mutate, match) in enumerate((
        (trapezoid_delta, "geometry or fabrication"),
        (back_layer_size, "geometry or fabrication"),
        (keepout_moved, "zone outline differs"),
        (keepout_dropped, "geometry or fabrication|zones differ"),
        (arc_bulge, "geometry or fabrication"),
        (rectangle_resized, "geometry or fabrication"),
        (via_back_wider, "geometry or fabrication"),
        (via_back_narrower, "geometry or fabrication"),
        (track_arc_flipped, "geometry or fabrication"),
    )):
        case = tmp_path / str(index)
        case.mkdir()
        _assert_saved_mutation_rejected(case, mutate, source, match)


def test_saved_geometry_mutation_is_rejected(tmp_path: Path):
    def mutate(pcbnew, board):
        track = next(item for item in board.GetTracks() if item.GetClass() == "PCB_VIA")
        track.SetPosition(track.GetPosition() + pcbnew.VECTOR2I(pcbnew.FromMM(1), 0))

    _assert_saved_mutation_rejected(tmp_path, mutate)


def test_saved_fabrication_text_mutation_is_rejected(tmp_path: Path):
    def mutate(_pcbnew, board):
        text = next(item for item in board.GetDrawings() if item.GetClass() == "PCB_TEXT")
        text.SetText("FAR")

    _assert_saved_mutation_rejected(tmp_path, mutate)


def test_saved_footprint_field_angle_mutation_is_rejected(tmp_path: Path):
    def mutate(pcbnew, board):
        field = next(
            item
            for footprint in board.GetFootprints()
            for item in footprint.GetFields()
            if item.GetText() == "TEST"
        )
        field.SetTextAngle(pcbnew.EDA_ANGLE(180, pcbnew.DEGREES_T))

    _assert_saved_mutation_rejected(tmp_path, mutate)


def test_saved_bezier_control_mutation_is_rejected(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    source = tmp_path / "bezier-source.kicad_pcb"
    board = pcbnew.LoadBoard(str(FIXTURES / "semantic-rich.kicad_pcb"))
    shape = pcbnew.PCB_SHAPE(board)
    shape.SetShape(pcbnew.SHAPE_T_BEZIER)
    shape.SetLayer(pcbnew.F_Fab)
    shape.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(3), pcbnew.FromMM(3)))
    shape.SetBezierC1(pcbnew.VECTOR2I(pcbnew.FromMM(4), pcbnew.FromMM(2)))
    shape.SetBezierC2(pcbnew.VECTOR2I(pcbnew.FromMM(6), pcbnew.FromMM(4)))
    shape.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(7), pcbnew.FromMM(3)))
    shape.SetWidth(pcbnew.FromMM(0.2))
    board.Add(shape)
    board.Save(str(source))

    def mutate(_pcbnew, saved):
        bezier = next(
            item
            for item in saved.GetDrawings()
            if item.GetClass() == "PCB_SHAPE" and int(item.GetShape()) == 5
        )
        point = bezier.GetBezierC1()
        bezier.SetBezierC1(_pcbnew.VECTOR2I(point.x + 1, point.y))

    _assert_saved_mutation_rejected(tmp_path, mutate, source)


def test_project_digest_binds_quantities_padding_and_limits(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.runner import prepare_run

    first_data = project(tmp_path / "first.kicad_pcb")
    output_only_data = project(tmp_path / "other-output.kicad_pcb")
    second_data = project(tmp_path / "second.kicad_pcb")
    second_data["boards"][0]["qty"] = 2
    second_data["boards"][0]["margin_mm"] = 3
    second_data["panel"]["max_width_mm"] = 99
    # each setting that changes the layout or the saved panel changes the digest
    variants = []
    for panel in ({"pack": "row"}, {"pack": "row", "center": True}, {"merge_board_titles": False}):
        variant = project(tmp_path / "first.kicad_pcb")
        variant["panel"].update(panel)
        variants.append(variant)
    paths = []
    roots = []
    try:
        for index, data in enumerate((first_data, output_only_data, second_data, *variants)):
            path = tmp_path / f"project-{index}.yaml"
            path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
            paths.append(path)
            root, plan, _ = prepare_run(load_project(path))
            roots.append(root)
            data["digest"] = plan["project_digest"]
        assert first_data["digest"] == output_only_data["digest"]
        assert first_data["digest"] != second_data["digest"]
        digests = [first_data["digest"]] + [variant["digest"] for variant in variants]
        assert len(set(digests)) == len(digests)
        root, limited_plan, _ = prepare_run(load_project(paths[0]), candidate_limit=1_048_577)
        roots.append(root)
        assert limited_plan["project_digest"] != first_data["digest"]
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)


def test_protocol_rejects_nested_plan_and_result_mutations(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import ProtocolError, load_json, validate_envelope
    from kikit_packer.runner import prepare_run

    path = tmp_path / "protocol.yaml"
    path.write_text(cast(str, yaml.safe_dump(project(tmp_path / "protocol.kicad_pcb", single=True), sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(path))
        mutations = []
        mutated = copy.deepcopy(plan)
        mutated["sources"][0] = True
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["instances"][0]["append"]["destination_iu"] = [True, 0]
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["packing"]["unexpected"] = 1
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["authority"]["stackup"]["unexpected"] = 1
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["authority"]["stackup"] = {
            "present": True,
            "verified": True,
            "descriptor": {
                "layers": [{"name": "F.Cu", "fields": {"type": True}}],
                "globals": {"copper_finish": "none"},
            },
            "unknown_keys": [],
            "problems": [],
        }
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["resolved_settings"]["project"]["cuts"]["unexpected"] = 1
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["resolved_settings"]["project"]["boards"][0]["legacy_rotate"] = True
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        # a board fixed at 90deg, but its copy is planned at 0deg
        mutated["resolved_settings"]["project"]["boards"][0].update(rotate_deg=90, allow_rotation=False)
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        mutated["instances"][0]["expected_inventory"]["profiles"]["0"]["items"][0]["unexpected"] = 1
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        text_item = next(
            item
            for item in mutated["instances"][0]["expected_inventory"]["profiles"]["0"]["items"]
            if item["class"] in {"PCB_TEXT", "PCB_FIELD", "FP_TEXT"}
        )
        text_item["text"] = True
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        text_item = next(
            item
            for item in mutated["instances"][0]["expected_inventory"]["profiles"]["0"]["items"]
            if item["class"] in {"PCB_TEXT", "PCB_FIELD", "FP_TEXT"}
        )
        text_item.pop("bold")
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        text_item = next(
            item
            for item in mutated["instances"][0]["expected_inventory"]["profiles"]["0"]["items"]
            if item["class"] in {"PCB_TEXT", "PCB_FIELD", "FP_TEXT"}
        )
        text_item["linespacing"] = True
        mutations.append(mutated)
        mutated = copy.deepcopy(plan)
        text_item = next(
            item
            for item in mutated["instances"][0]["expected_inventory"]["profiles"]["0"]["items"]
            if item["class"] in {"PCB_TEXT", "PCB_FIELD", "FP_TEXT"}
        )
        text_item.pop("linespacing")
        mutations.append(mutated)
        for value in mutations:
            with pytest.raises(ProtocolError):
                validate_envelope(value, "kikit-packer.run-plan")

        run(root / "run-contract.json")
        result = load_json(root / contract["plugin_result_path"])
        result_mutations = []
        mutated = copy.deepcopy(result)
        mutated["lifecycle"]["save_complete"] = "yes"
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        mutated["artifacts"][0]["size"] = True
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        mutated["final_substrate_bounds_iu"][0] = [False, 0, 1, 1]
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        mutated["tabs"]["unexpected"] = 1
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        mutated["refill_area_check"]["unexpected"] = 1
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        mutated["refill_area_check"]["canonical_refill"]["after"]["total_area_iu2_x2"] = True
        result_mutations.append(mutated)
        mutated = copy.deepcopy(result)
        first = next(iter(mutated["semantic_copy_proof"]["saved_output"].values()))
        first["unexpected"] = 1
        result_mutations.append(mutated)
        for value in result_mutations:
            with pytest.raises(ProtocolError):
                validate_envelope(value, "kikit-packer.plugin-result")
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def test_parent_refill_rejects_child_area_mutation(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_result

    path = tmp_path / "refill-proof.yaml"
    path.write_text(cast(str, yaml.safe_dump(project(tmp_path / "refill-proof.kicad_pcb", single=True), sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(path))
        run(root / "run-contract.json")
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        result["refill_area_check"]["total_area_iu2_x2"] += 1
        atomic_write_json(result_path, result)
        with pytest.raises(VerificationError, match="independent parent"):
            verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def test_cli_exit_codes_for_planning_and_preflight(tmp_path: Path):
    pytest.importorskip("pcbnew")
    impossible = project(tmp_path / "impossible.kicad_pcb", single=True)
    impossible["panel"]["max_width_mm"] = 1
    impossible_path = tmp_path / "impossible.yaml"
    impossible_path.write_text(cast(str, yaml.safe_dump(impossible, sort_keys=False)))
    planning = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(impossible_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert planning.returncode == 4, planning.stderr

    missing = project(tmp_path / "missing-output.kicad_pcb", single=True)
    missing["boards"][0]["board"] = str(tmp_path / "missing.kicad_pcb")
    missing["panel"]["authority"]["reference_only"] = True
    missing_path = tmp_path / "missing.yaml"
    missing_path.write_text(cast(str, yaml.safe_dump(missing, sort_keys=False)))
    preflight = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(missing_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert preflight.returncode == 3, preflight.stderr


def test_pre_cancelled_run_returns_130(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.runner import RunError, execute_run

    path = tmp_path / "cancel.yaml"
    path.write_text(cast(str, yaml.safe_dump(project(tmp_path / "cancel.kicad_pcb"), sort_keys=False)))
    event = threading.Event()
    event.set()
    with pytest.raises(RunError) as caught:
        execute_run(load_project(path), Path(sys.executable), cancel_event=event)
    assert caught.value.exit_code == 130


def test_canonical_refill_absorbs_final_edge_change(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit.common import fakeKiCADGui

    from kikit_packer.refill import refill_and_save, verify_refill_areas

    _app = fakeKiCADGui()
    board_path = tmp_path / "canonical.kicad_pcb"
    shutil.copy2(EXAMPLE / "main.kicad_pcb", board_path)
    remove_refilled_internal_cutout(pcbnew, board_path)

    canonical = refill_and_save(board_path)
    assert canonical["changed_zone_layer_count"] > 0
    assert verify_refill_areas(board_path, tmp_path)["status"] == "passed"


def test_single_panel_cutout_geometry_is_enforced_after_refill(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit.common import fakeKiCADGui

    from kikit_packer.config import load_project
    from kikit_packer.fingerprint import inventory_board
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, file_sha256, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_result

    _app = fakeKiCADGui()
    source = tmp_path / "source.kicad_pcb"
    shutil.copy2(EXAMPLE / "main.kicad_pcb", source)
    add_refilled_rectangular_cutout(pcbnew, source)
    output = tmp_path / "panel.kicad_pcb"
    data = project(output, single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["boards"][0]["board"] = str(source)
    project_path = tmp_path / "project.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(project_path))
        run(root / "run-contract.json")
        verify_result(root, plan, contract)  # the unchanged panel passes
        staged = root / contract["staged_output"]
        board = pcbnew.LoadBoard(str(staged))
        center = board.GetBoardEdgesBoundingBox().GetCenter()
        cutout_edges = [
            item
            for item in board.GetDrawings()
            if item.GetLayer() == pcbnew.Edge_Cuts
            and abs(item.GetBoundingBox().GetCenter().x - center.x) < pcbnew.FromMM(2)
            and abs(item.GetBoundingBox().GetCenter().y - center.y) < pcbnew.FromMM(2)
        ]
        assert len(cutout_edges) == 4
        for edge in cutout_edges:
            board.Remove(edge)
        board.Save(str(staged))
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        result["inventories"]["saved_output"] = inventory_board(board)
        for artifact in result["artifacts"]:
            artifact_path = root / artifact["path"]
            artifact["sha256"] = file_sha256(artifact_path)
        atomic_write_json(result_path, result)
        # the missing cutout is extra board material that no source accounts for
        with pytest.raises(VerificationError, match="unmodeled added substrate material"):
            verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize(("shift_um", "accepted"), [(1, True), (10, False), (50, False)])
def test_outline_tolerance_accepts_float_noise_but_not_a_moved_cutout(tmp_path: Path, shift_um, accepted):
    """The outline check allows the few um KiKit's float outline may differ by
    (fingerprint.substrate_tolerance_iu), and no more: a cutout moved by 50 um is rejected."""
    pcbnew = pytest.importorskip("pcbnew")
    from kikit.common import fakeKiCADGui

    from kikit_packer.config import load_project
    from kikit_packer.fingerprint import inventory_board
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, file_sha256, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_result

    _app = fakeKiCADGui()
    source = tmp_path / "source.kicad_pcb"
    shutil.copy2(EXAMPLE / "main.kicad_pcb", source)
    add_refilled_rectangular_cutout(pcbnew, source)
    data = project(tmp_path / "panel.kicad_pcb", single=True)
    data["panel"]["authority"]["board"] = str(source)
    data["boards"][0]["board"] = str(source)
    data["panel"]["post"]["verify_refill_areas"] = False  # the mutation invalidates refill evidence
    project_path = tmp_path / "project.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(project_path))
        assert 3000 <= plan["instances"][0]["expected_inventory"]["substrate_tolerance_iu"] < pcbnew.FromMM(0.05)
        run(root / "run-contract.json")
        staged = root / contract["staged_output"]
        board = pcbnew.LoadBoard(str(staged))
        center = board.GetBoardEdgesBoundingBox().GetCenter()
        cutout_edges = [
            item
            for item in board.GetDrawings()
            if item.GetLayer() == pcbnew.Edge_Cuts
            and abs(item.GetBoundingBox().GetCenter().x - center.x) < pcbnew.FromMM(2)
            and abs(item.GetBoundingBox().GetCenter().y - center.y) < pcbnew.FromMM(2)
        ]
        assert len(cutout_edges) == 4
        for edge in cutout_edges:
            edge.Move(pcbnew.VECTOR2I(shift_um * 1000, 0))
        board.Save(str(staged))
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        result["inventories"]["saved_output"] = inventory_board(board)
        for artifact in result["artifacts"]:
            artifact["sha256"] = file_sha256(root / artifact["path"])
        atomic_write_json(result_path, result)
        if accepted:
            verify_result(root, plan, contract)
        else:
            with pytest.raises(VerificationError, match="substrate"):
                verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def test_removed_internal_cutout_is_detected(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit.common import fakeKiCADGui

    from kikit_packer.refill import RefillAreaError, verify_refill_areas

    _app = fakeKiCADGui()
    board_path = tmp_path / "cutout.kicad_pcb"
    shutil.copy2(EXAMPLE / "main.kicad_pcb", board_path)
    remove_refilled_internal_cutout(pcbnew, board_path)

    with pytest.raises(
        RefillAreaError, match="zone fill area changed after refill"
    ):
        verify_refill_areas(board_path, tmp_path)


def test_refill_area_change_blocks_promotion(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit.common import fakeKiCADGui

    _app = fakeKiCADGui()
    source = tmp_path / "source.kicad_pcb"
    shutil.copy2(EXAMPLE / "main.kicad_pcb", source)
    remove_refilled_internal_cutout(pcbnew, source)

    output = tmp_path / "panel.kicad_pcb"
    manifest_path = Path(str(output) + ".panel.json")
    prior_artifacts = {
        output: b"old-board",
        output.with_suffix(".kicad_pro"): b"old-project",
        output.with_suffix(".kicad_dru"): b"old-rules",
        manifest_path: b"old-manifest",
    }
    for path, content in prior_artifacts.items():
        path.write_bytes(content)
    config = project(output, single=True)
    config["panel"]["authority"]["board"] = str(source)
    config["boards"][0]["board"] = str(source)
    project_path = tmp_path / "project.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(config, sort_keys=False)))

    process = subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode != 0
    assert "source refill audit failed" in process.stderr
    assert "zone fill area changed after refill" in process.stderr
    for path, content in prior_artifacts.items():
        assert path.read_bytes() == content


def _vcut_project(output: Path, **panel):
    data = project(output, single=False)
    data["panel"]["post"]["verify_refill_areas"] = False
    data["panel"]["cuts"] = {"mode": "vcuts"}
    data["panel"]["tabs"] = {"mode": "flat-edge", "width_mm": 2}
    data["panel"].update(panel)
    return data


def _pack(tmp_path: Path, data) -> subprocess.CompletedProcess:
    project_path = tmp_path / "project.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    return subprocess.run(
        [sys.executable, "-m", "kikit_packer", "pack", str(project_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _vcut_lines(pcbnew, board):
    return [
        item for item in board.GetDrawings()
        if item.GetLayer() == pcbnew.Cmts_User and item.GetClass() == "PCB_SHAPE"
    ]


@pytest.mark.parametrize("panel", [
    {"pack": "row", "center": True, "max_width_mm": 400},
    {"pack": "column", "max_width_mm": 400},
    # the default pack mode with V-cuts tries free, row and column; free layouts within 60 mm
    # all cut through a board, a row does not
    {"max_width_mm": 1000, "max_height_mm": 60},
])
def test_vcut_panel_is_verified(tmp_path: Path, panel):
    pcbnew = pytest.importorskip("pcbnew")
    output = tmp_path / "panel.kicad_pcb"
    process = _pack(tmp_path, _vcut_project(output, **panel))
    assert process.returncode == 0, process.stderr
    board = pcbnew.LoadBoard(str(output))
    # three boards, two tabs, a cut on each side of each tab
    assert len(_vcut_lines(pcbnew, board)) == 4


def test_vcut_panel_without_a_safe_layout_is_refused(tmp_path: Path):
    pytest.importorskip("pcbnew")
    output = tmp_path / "panel.kicad_pcb"
    process = _pack(tmp_path, _vcut_project(output, pack="free", max_width_mm=1000, max_height_mm=60))
    assert process.returncode == 4, process.stderr
    assert "V-cuts miss every board" in process.stderr
    assert not output.exists()


def test_vcut_through_a_board_is_not_promoted(tmp_path: Path, monkeypatch):
    """With the planner's V-cut check switched off, the layout cuts through a board; the run
    fails (KiKit reports it after saving the staged panel) and nothing reaches the output."""
    pytest.importorskip("pcbnew")
    import kikit_packer.runner as runner
    from kikit_packer.config import load_project

    monkeypatch.setattr(runner, "_vcut_check", lambda *args: (lambda turned, positions: True))
    output = tmp_path / "panel.kicad_pcb"
    project_path = tmp_path / "project.yaml"
    data = _vcut_project(output, pack="free", max_width_mm=1000, max_height_mm=60)
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    with pytest.raises(runner.RunError, match="V-Cut cuts the original PCBs"):
        runner.execute_run(load_project(project_path), Path(sys.executable))
    assert not output.exists()
    assert not list(tmp_path.glob(".panel.kikit-packer-*"))


def test_saved_vcut_mutations_are_rejected(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM(1)

    def configure(data):
        data["panel"]["cuts"] = {"mode": "vcuts"}
        data["panel"]["pack"] = "row"
        data["panel"]["max_width_mm"] = 400
        data["boards"][0]["qty"] = 2

    def label_of(board, line):
        return next(
            item for item in board.GetDrawings()
            if item.GetLayer() == pcbnew.Cmts_User and item.GetClass() == "PCB_TEXT"
            and item.GetPosition().x == line.GetStart().x
        )

    def drop_cut(pcbnew, board):
        line = _vcut_lines(pcbnew, board)[0]
        board.Delete(label_of(board, line))
        board.Delete(line)

    def drop_label(pcbnew, board):
        board.Delete(label_of(board, _vcut_lines(pcbnew, board)[0]))

    def move_cut(pcbnew, board):
        line = _vcut_lines(pcbnew, board)[0]
        shift = pcbnew.VECTOR2I(mm // 2, 0)
        label_of(board, line).Move(shift)
        line.Move(shift)

    def add_cut(pcbnew, board):
        line = _vcut_lines(pcbnew, board)[0]
        label = label_of(board, line)
        for item in (line, label):
            copy = item.Duplicate()
            copy.Move(pcbnew.VECTOR2I(10 * mm, 0))
            board.Add(copy)

    for index, (mutate, match) in enumerate((
        (drop_cut, "no V-cut along it"),
        (drop_label, "no label"),
        (move_cut, "no V-cut along it"),
        (add_cut, "does not separate any tab"),
    )):
        case = tmp_path / str(index)
        case.mkdir()
        _assert_saved_mutation_rejected(case, mutate, match=match, configure=configure)


def test_saved_vcut_on_the_tab_side_of_its_seam_is_rejected(tmp_path: Path):
    """With an offset, KiKit moves each cut into its own board. A cut the same distance on the
    other side of the seam lies in the tab and would leave a stub on the board."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM(1)

    def configure(data):
        data["panel"]["cuts"] = {"mode": "vcuts", "offset_mm": 0.5}
        data["panel"]["pack"] = "row"
        data["panel"]["max_width_mm"] = 400
        data["boards"][0]["qty"] = 2

    def mirror(pcbnew, board):
        lines = sorted(_vcut_lines(pcbnew, board), key=lambda line: line.GetStart().x)
        assert len(lines) == 2
        labels = {
            item.GetPosition().x: item for item in board.GetDrawings()
            if item.GetLayer() == pcbnew.Cmts_User and item.GetClass() == "PCB_TEXT"
        }
        # left board's cut is 0.5 mm left of its seam, the right board's 0.5 mm right of its own
        for line, shift in ((lines[0], mm), (lines[1], -mm)):
            labels[line.GetStart().x].Move(pcbnew.VECTOR2I(shift, 0))
            line.Move(pcbnew.VECTOR2I(shift, 0))

    _assert_saved_mutation_rejected(tmp_path, mirror, match="no V-cut along it", configure=configure)


def _titled_boards(pcbnew, directory: Path):
    """main (the authority, no project) and long (its own project with a text variable)."""
    main, long = directory / "main.kicad_pcb", directory / "long.kicad_pcb"
    for source, target, title, revision in (
        (EXAMPLE / "safe/main.kicad_pcb", main, "Main", "3"),
        (EXAMPLE / "safe/long.kicad_pcb", long, "${LONG_NAME}", "B"),
    ):
        board = pcbnew.LoadBoard(str(source))
        block = board.GetTitleBlock()
        block.SetTitle(title)
        block.SetRevision(revision)
        if target == main:
            block.SetCompany("ACME")
            block.SetComment(0, "keep me")
        board.SetTitleBlock(block)
        board.Save(str(target))
    from kikit_packer.companions import new_project

    settings = new_project()  # the example's .kicad_pro files are not in the repo
    settings["text_variables"] = {"LONG_NAME": "Long board"}
    (directory / "long.kicad_pro").write_text(json.dumps(settings))
    return main, long


@pytest.mark.parametrize("merge", [True, False, "undefined variable", "broken project"])
def test_panel_title_lists_the_boards(tmp_path: Path, merge):
    pcbnew = pytest.importorskip("pcbnew")
    main, long = _titled_boards(pcbnew, tmp_path)
    if merge == "undefined variable":
        settings = json.loads((tmp_path / "long.kicad_pro").read_text())
        settings["text_variables"] = {}
        (tmp_path / "long.kicad_pro").write_text(json.dumps(settings))
    if merge == "broken project":
        (tmp_path / "long.kicad_pro").write_text("{not json")
    output = tmp_path / "panel.kicad_pcb"
    data = project(output)
    data["panel"]["authority"]["board"] = str(main)
    data["boards"][0]["board"] = str(main)
    data["boards"][1]["board"] = str(long)
    if not merge:
        data["panel"]["merge_board_titles"] = False
    process = _pack(tmp_path, data)
    if merge == "broken project":
        # KiKit reads every board's project to carry its net classes over
        assert process.returncode == 3, process.stderr
        assert "project file of" in process.stderr and "cannot be read as JSON" in process.stderr
        assert not output.exists()
        return
    assert process.returncode == 0, process.stderr
    block = pcbnew.LoadBoard(str(output)).GetTitleBlock()
    codes = [item["code"] for item in json.loads(Path(str(output) + ".panel.json").read_text())["diagnostics"]]
    if merge == "undefined variable":
        # as in the plugin, the variable stays; the run says why
        assert (block.GetTitle(), block.GetRevision()) == ("Main-3 + 2x ${LONG_NAME}-B", "")
        assert "TITLE_VARIABLE_UNRESOLVED" in codes
    elif merge:
        assert (block.GetTitle(), block.GetRevision()) == ("Main-3 + 2x Long board-B", "")
        assert not any(code.startswith("TITLE_") for code in codes)
    else:
        assert (block.GetTitle(), block.GetRevision()) == ("Main", "3")
    assert (block.GetCompany(), block.GetComment(0)) == ("ACME", "keep me")


def test_saved_title_mutation_is_rejected(tmp_path: Path):
    def mutate(_pcbnew, board):
        block = board.GetTitleBlock()
        block.SetTitle(block.GetTitle() + " (edited)")
        board.SetTitleBlock(block)

    _assert_saved_mutation_rejected(tmp_path, mutate, match="output title block differs from the plan")


def _boards_with_projects(pcbnew, directory: Path):
    """main (the authority) and long, each with its own project; long has two nets, a Power
    class in its project for one of them, and a silkscreen text using one of its variables."""
    main, long = directory / "main.kicad_pcb", directory / "long.kicad_pcb"
    shutil.copyfile(EXAMPLE / "safe/main.kicad_pcb", main)
    board = pcbnew.LoadBoard(str(EXAMPLE / "safe/long.kicad_pcb"))
    box = board.GetBoardEdgesBoundingBox()
    for index, name in enumerate(("/PWR", "/SIG")):
        net = pcbnew.NETINFO_ITEM(board, name)
        board.Add(net)
        track = pcbnew.PCB_TRACK(board)
        y = box.GetTop() + (index + 1) * box.GetHeight() // 3
        track.SetStart(pcbnew.VECTOR2I(box.GetLeft() + pcbnew.FromMM(2), y))
        track.SetEnd(pcbnew.VECTOR2I(box.GetLeft() + pcbnew.FromMM(6), y))
        track.SetWidth(pcbnew.FromMM(0.3))
        track.SetLayer(pcbnew.F_Cu)
        track.SetNet(net)
        board.Add(track)
    text = pcbnew.PCB_TEXT(board)
    text.SetText("${LONG_NAME}")
    text.SetLayer(pcbnew.F_SilkS)
    text.SetPosition(box.GetCenter())
    board.Add(text)
    board.Save(str(long))
    from kikit_packer.companions import new_project

    settings = new_project()  # the example's .kicad_pro files are not in the repo
    (directory / "main.kicad_pro").write_text(json.dumps(settings, indent=2))
    power = dict(settings["net_settings"]["classes"][0], name="Power", clearance=0.3)
    settings["net_settings"]["classes"].append(power)
    settings["net_settings"]["netclass_patterns"] = [{"netclass": "Power", "pattern": "/PWR"}]
    settings["text_variables"] = {"LONG_NAME": "Long board"}
    (directory / "long.kicad_pro").write_text(json.dumps(settings, indent=2))
    data = project(directory / "panel.kicad_pcb")
    data["panel"]["authority"]["board"] = str(main)
    data["boards"][0]["board"] = str(main)
    data["boards"][1]["board"] = str(long)
    return data


def test_every_board_keeps_its_net_classes(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    data = _boards_with_projects(pcbnew, tmp_path)
    process = _pack(tmp_path, data)
    assert process.returncode == 0, process.stderr
    settings = json.loads((tmp_path / "panel.kicad_pro").read_text())["net_settings"]
    classes = {item["name"]: item for item in settings["classes"]}
    patterns = {(item["netclass"], item["pattern"]) for item in settings["netclass_patterns"]}
    for copy_index in (1, 2):  # main is copy 0, long copies 1 and 2
        assert float(classes[f"Board_{copy_index}-Power"]["clearance"]) == 0.3
        assert (f"Board_{copy_index}-Power", f"Board_{copy_index}-/PWR") in patterns
        assert (f"Board_{copy_index}-Default", f"Board_{copy_index}-/SIG") in patterns
    texts = {item.GetText() for item in pcbnew.LoadBoard(str(tmp_path / "panel.kicad_pcb")).GetDrawings() if item.GetClass() == "PCB_TEXT"}
    assert "Long board" in texts  # baked with long's own project


def _assert_saved_project_mutation_rejected(tmp_path: Path, mutate, match: str):
    pcbnew = pytest.importorskip("pcbnew")
    from kikit_packer.config import load_project
    from kikit_packer.plugin_child import run
    from kikit_packer.protocol import atomic_write_json, file_sha256, load_json
    from kikit_packer.runner import prepare_run
    from kikit_packer.verify import VerificationError, verify_result

    data = _boards_with_projects(pcbnew, tmp_path)
    data["panel"]["post"]["verify_refill_areas"] = False
    project_path = tmp_path / "mutated.yaml"
    project_path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    root = None
    try:
        root, plan, contract = prepare_run(load_project(project_path))
        run(root / "run-contract.json")
        staged = (root / contract["staged_output"]).with_suffix(".kicad_pro")
        settings = json.loads(staged.read_text())
        mutate(settings)
        staged.write_text(json.dumps(settings, indent=2))
        result_path = root / contract["plugin_result_path"]
        result = load_json(result_path)
        for artifact in result["artifacts"]:
            artifact["sha256"] = file_sha256(root / artifact["path"])
        atomic_write_json(result_path, result)
        with pytest.raises(VerificationError, match=match):
            verify_result(root, plan, contract)
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)


def _power_class(settings, name="Board_1-Power"):
    return next(item for item in settings["net_settings"]["classes"] if item["name"] == name)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        (lambda s: _power_class(s).update(clearance=0.1), "net classes differ"),
        (lambda s: s["net_settings"]["classes"].remove(_power_class(s, "Board_2-Power")), "net classes differ"),
        (lambda s: s["net_settings"]["netclass_patterns"].remove({"netclass": "Board_1-Power", "pattern": "Board_1-/PWR"}), "netclass patterns differ"),
        (lambda s: s["net_settings"]["netclass_patterns"].append({"netclass": "Board_1-Power", "pattern": "Board_1-/SIG"}), "netclass patterns differ"),
        (lambda s: s["net_settings"].update(netclass_assignments={"Board_1-/SIG": ["Board_1-Power"]}), "netclass assignments differ"),
        (lambda s: s["board"]["design_settings"]["rules"].update(min_clearance=0.05), "design settings differ"),
        (lambda s: s.update(text_variables={"LONG_NAME": "other"}), "text variables differ"),
    ],
)
def test_saved_project_mutations_are_rejected(tmp_path: Path, mutation, match):
    _assert_saved_project_mutation_rejected(tmp_path, mutation, match)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("long without net classes", "has no usable net classes"),
        ("long without Default", "has no usable net classes"),
        ("main without rule severities", "no design settings, rule severities or net classes"),
    ],
)
def test_incomplete_project_is_refused_before_packing(tmp_path: Path, change, message):
    pcbnew = pytest.importorskip("pcbnew")
    data = _boards_with_projects(pcbnew, tmp_path)
    name = "main" if change.startswith("main") else "long"
    path = tmp_path / f"{name}.kicad_pro"
    settings = json.loads(path.read_text())
    if change == "long without net classes":
        del settings["net_settings"]
    elif change == "long without Default":
        settings["net_settings"]["classes"] = [item for item in settings["net_settings"]["classes"] if item["name"] != "Default"]
    else:
        del settings["board"]["design_settings"]["rule_severities"]
    path.write_text(json.dumps(settings))
    process = _pack(tmp_path, data)
    assert process.returncode == 3, process.stderr
    assert message in process.stderr
    assert not (tmp_path / "panel.kicad_pcb").exists()


def test_dropped_net_classes_are_warned_about(tmp_path: Path):
    pcbnew = pytest.importorskip("pcbnew")
    data = _boards_with_projects(pcbnew, tmp_path)
    (tmp_path / "main.kicad_pro").unlink()  # KiKit then transfers no board's net classes
    data["panel"]["post"]["verify_refill_areas"] = False
    process = _pack(tmp_path, data)
    assert process.returncode == 0, process.stderr
    manifest = json.loads((tmp_path / "panel.kicad_pcb.panel.json").read_text())
    dropped = [item for item in manifest["diagnostics"] if item["code"] == "BOARD_NET_CLASSES_DROPPED"]
    assert [Path(item["context"]["board"]).name for item in dropped] == ["long.kicad_pcb"]
