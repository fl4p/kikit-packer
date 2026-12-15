from pathlib import Path

import pytest

from kikit_packer.config import load_project
from kikit_packer.diagnostics import PackerError

VALID = """
version: 1
panel:
  authority:
    board: main.kicad_pcb
    reference_only: false
  output: panel.kicad_pcb
  tabs:
    mode: flat-edge
    width_mm: 2
  cuts:
    mode: none
boards:
  - board: main.kicad_pcb
    qty: 1
    margin_mm: 1
"""


def test_version_one_paths_and_defaults(tmp_path: Path):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID)
    project = load_project(project_file)
    assert project.panel.authority is not None
    assert project.panel.authority.board == (tmp_path / "main.kicad_pcb").resolve()
    assert project.panel.tabs.mode == "flat-edge"
    assert project.panel.cuts.mode == "none"
    assert project.panel.post.verify_refill_areas is False


def test_refill_area_verification_accepts_explicit_true(tmp_path: Path):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID.replace("  cuts:\n    mode: none\n", "  cuts:\n    mode: none\n  post:\n    verify_refill_areas: true\n"))
    assert load_project(project_file).panel.post.verify_refill_areas is True


def test_refill_area_verification_accepts_explicit_false(tmp_path: Path):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID.replace(
        "  cuts:\n    mode: none\n",
        "  cuts:\n    mode: none\n  post:\n    verify_refill_areas: false\n",
    ))
    assert load_project(project_file).panel.post.verify_refill_areas is False


def test_duplicate_key_is_rejected(tmp_path: Path):
    project_file = tmp_path / "pack.yaml"
    project_file.write_text("version: 1\nversion: 1\n")
    with pytest.raises(PackerError) as caught:
        load_project(project_file)
    assert caught.value.diagnostic.code == "YAML_ERROR"


@pytest.mark.parametrize("section", ["layout", "tabs", "cuts", "post", "page"])
def test_false_section_is_rejected(tmp_path: Path, section: str):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    text = VALID
    if section == "tabs":
        text = text.replace("  tabs:\n    mode: flat-edge\n    width_mm: 2\n", "  tabs: false\n")
    elif section == "cuts":
        text = text.replace("  cuts:\n    mode: none\n", "  cuts: false\n")
    else:
        text = text.replace("  tabs:\n", f"  {section}: false\n  tabs:\n")
    project_file.write_text(text)
    with pytest.raises(PackerError) as caught:
        load_project(project_file)
    assert caught.value.diagnostic.code == "INVALID_TYPE"


def test_yaml_surprise_boolean_is_not_accepted(tmp_path: Path):
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID.replace("reference_only: false", "reference_only: no"))
    with pytest.raises(PackerError) as caught:
        load_project(project_file)
    assert caught.value.diagnostic.code == "INVALID_TYPE"




@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("", (0, True)),
        ("    rotate: 90\n", (90, False)),
        ("    rotate: -90\n", (270, False)),
        ("    rotate: 180\n    allow_rotation: true\n", (180, True)),
        ("    allow_rotation: false\n", (0, False)),
    ],
)
def test_board_rotation(tmp_path: Path, extra, expected):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID + extra)
    board = load_project(project_file).boards[0]
    assert (board.rotate_deg, board.allow_rotation, board.legacy_rotate) == (*expected, None)


@pytest.mark.parametrize("extra", ["    rotate: 45\n", "    rotate: '90deg'\n", "    allow_rotation: 1\n"])
def test_board_rotation_rejects_other_values(tmp_path: Path, extra):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID + extra)
    with pytest.raises(PackerError):
        load_project(project_file)


def _panel(tmp_path: Path, cuts: str, extra: str = "") -> Path:
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "pack.yaml"
    project_file.write_text(VALID.replace("  cuts:\n    mode: none\n", cuts + extra))
    return project_file


@pytest.mark.parametrize(
    ("cuts", "extra", "expected"),
    [
        ("  cuts:\n    mode: none\n", "", ("free", False)),
        ("  cuts:\n    mode: vcuts\n", "", ("vcut", False)),
        ("  cuts:\n    mode: vcuts\n    offset_mm: 0.2\n", "  pack: row\n  center: true\n", ("row", True)),
        ("  cuts:\n    mode: mousebites\n", "  pack: column\n", ("column", False)),
    ],
)
def test_pack_mode_and_center(tmp_path: Path, cuts, extra, expected):
    panel = load_project(_panel(tmp_path, cuts, extra)).panel
    assert (panel.pack, panel.center) == expected


@pytest.mark.parametrize(
    ("cuts", "extra", "code"),
    [
        ("  cuts:\n    mode: none\n", "  pack: grid\n", "INVALID_CHOICE"),
        ("  cuts:\n    mode: none\n", "  center: true\n", "IRRELEVANT_SETTING"),
        ("  cuts:\n    mode: vcut\n", "", "INVALID_CHOICE"),
        ("  cuts:\n    mode: vcuts\n    offset_mm: 1\n", "", "UNSUPPORTED_SETTING"),
        ("  cuts:\n    mode: none\n", "  center: 1\n", "INVALID_TYPE"),
    ],
)
def test_pack_mode_center_and_vcuts_reject_bad_values(tmp_path: Path, cuts, extra, code):
    with pytest.raises(PackerError) as caught:
        load_project(_panel(tmp_path, cuts, extra))
    assert caught.value.diagnostic.code == code


@pytest.mark.parametrize(("extra", "expected"), [("", True), ("  merge_board_titles: false\n", False)])
def test_merge_board_titles(tmp_path: Path, extra, expected):
    panel = load_project(_panel(tmp_path, "  cuts:\n    mode: none\n", extra)).panel
    assert panel.merge_board_titles is expected


def test_merge_board_titles_must_be_a_boolean(tmp_path: Path):
    with pytest.raises(PackerError) as caught:
        load_project(_panel(tmp_path, "  cuts:\n    mode: none\n", "  merge_board_titles: 'no'\n"))
    assert caught.value.diagnostic.code == "INVALID_TYPE"


def test_legacy_project_accepts_merge_board_titles(tmp_path: Path):
    (tmp_path / "main.kicad_pcb").write_text("board")
    project_file = tmp_path / "legacy.yaml"
    project_file.write_text("merge_board_titles: false\nboards:\n  - board: main.kicad_pcb\n")
    assert load_project(project_file).panel.merge_board_titles is False
