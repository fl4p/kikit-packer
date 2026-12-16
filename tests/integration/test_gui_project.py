"""The GUI keeps every project key it shows or does not edit, through load, run and save."""
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "example/safe"


def _project(tmp_path: Path) -> Path:
    data = {
        "version": 1,
        "panel": {
            "authority": {"board": str(EXAMPLE / "main.kicad_pcb")},
            "output": str(tmp_path / "panel.kicad_pcb"),
            "tabs": {"mode": "flat-edge", "width_mm": 2},
            "cuts": {"mode": "vcuts", "offset_mm": 0.25},
            "post": {"mill_radius_mm": 0.5, "verify_refill_areas": False},
            "pack": "row",
            "center": True,
            "merge_board_titles": False,
        },
        "boards": [
            {"board": str(EXAMPLE / "main.kicad_pcb"), "qty": 1, "margin_mm": 2},
            {"board": str(EXAMPLE / "long.kicad_pcb"), "qty": 2, "margin_mm": 1, "rotate": 90},
            {"board": str(EXAMPLE / "long.kicad_pcb"), "qty": 1, "margin_mm": 1, "rotate": 180, "allow_rotation": True},
        ],
    }
    path = tmp_path / "project.yaml"
    path.write_text(cast(str, yaml.safe_dump(data, sort_keys=False)))
    return path


@pytest.fixture
def frame():
    wx = pytest.importorskip("wx")
    app = wx.App(False)
    from kikit_packer.gui.frame import MainFrame

    window = MainFrame(None)
    yield window
    window.Destroy()
    app.Destroy()


def _settings(project):
    panel = project.panel
    return (
        panel.pack, panel.center, panel.merge_board_titles, panel.cuts, panel.post,
        [(board.board, board.qty, board.margin_mm, board.rotate_deg, board.allow_rotation) for board in project.boards],
    )


def test_loaded_project_round_trips_through_the_gui(tmp_path: Path, frame):
    from kikit_packer.config import load_project

    original = load_project(_project(tmp_path))
    frame.load_project(_project(tmp_path))
    assert frame.pack_mode.GetStringSelection() == "row"
    assert frame.center.GetValue() and frame.center.IsEnabled()
    assert not frame.merge_titles.GetValue()
    assert frame.cut_mode.GetStringSelection() == "vcuts"
    assert frame.cut_offset.IsEnabled() and not frame.cut_drill.IsEnabled()
    assert [row[3:] for row in frame.boards.rows()] == [["0", True], ["90", False], ["180", True]]
    # what the GUI runs (a temporary project) and what it saves are the loaded project
    temporary = frame._temporary_project()
    try:
        assert _settings(load_project(temporary)) == _settings(original)
    finally:
        temporary.unlink()
    saved = tmp_path / "saved" / "project.yaml"
    saved.parent.mkdir()
    saved.write_text(cast(str, yaml.safe_dump(frame._project_data(saved.parent.resolve()), sort_keys=False)))
    assert _settings(load_project(saved)) == _settings(original)


def test_auto_pack_follows_the_cut_mode(tmp_path: Path, frame):
    frame.load_project(_project(tmp_path))
    frame.pack_mode.SetStringSelection("auto")
    frame.cut_mode.SetStringSelection("none")
    frame._update_mode_controls()
    assert not frame.center.IsEnabled()  # auto is free packing without V-cuts
    data = frame._project_data()
    assert "pack" not in data["panel"] and "center" not in data["panel"]
    frame.cut_mode.SetStringSelection("vcuts")
    frame._update_mode_controls()
    assert frame.center.IsEnabled()  # auto is vcut with V-cuts
