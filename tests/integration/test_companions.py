import json
from pathlib import Path

import pytest


def _project(tmp_path: Path, name: str, value) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(value))
    return path


def _base():
    from kikit_packer.companions import new_project

    # the project the running KiCad writes; the example's .kicad_pro files are not in the repo
    value = new_project()
    value["net_settings"]["netclass_patterns"] = [
        {"netclass": "Default", "pattern": "/A"},
        {"netclass": "Default", "pattern": "/B"},
    ]
    return value


def test_only_what_kikit_carries_over_is_compared(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.companions import project_sections

    expected = project_sections(_base())
    other = _base()
    other["meta"]["filename"] = "panel.kicad_pro"
    other["schematic"] = {"top_level_sheets": [{"filename": "panel.kicad_sch"}]}
    other["sheets"] = []
    other["board"]["design_settings"]["drc_exclusions"] = [["moved|1|2|a|b", ""]]
    other["net_settings"]["netclass_patterns"].reverse()  # KiKit's order is arbitrary
    assert project_sections(other) == expected


@pytest.mark.parametrize(
    ("mutate", "section"),
    [
        (lambda v: v["board"]["design_settings"]["rules"].update(min_clearance=0.05), "design_settings"),
        (lambda v: v["board"]["design_settings"]["rule_severities"].update(clearance="ignore"), "design_settings"),
        (lambda v: v.update(text_variables={"X": "1"}), "text_variables"),
        (lambda v: v["net_settings"]["classes"][0].update(clearance=0.5), "net_classes"),
        (lambda v: v["net_settings"]["netclass_patterns"].append({"netclass": "Default", "pattern": "/C"}), "netclass_patterns"),
        (lambda v: v["net_settings"].update(netclass_assignments={"/A": ["Default"]}), "netclass_assignments"),
    ],
)
def test_each_section_change_is_seen(mutate, section):
    pytest.importorskip("pcbnew")
    from kikit_packer.companions import project_sections

    expected = project_sections(_base())
    changed = _base()
    mutate(changed)
    actual = project_sections(changed)
    assert [name for name in expected if expected[name] != actual[name]] == [section]


def test_unreadable_or_incomplete_project_is_refused(tmp_path: Path):
    pytest.importorskip("pcbnew")
    from kikit_packer.companions import CompanionError, load_project_file, project_sections, verify_project_authority

    broken = tmp_path / "broken.kicad_pro"
    broken.write_text("{not json")
    with pytest.raises(CompanionError, match="cannot be read"):
        load_project_file(broken)
    expected = {"sections": project_sections(_base())}
    with pytest.raises(CompanionError):
        verify_project_authority(broken, expected)
    with pytest.raises(CompanionError, match="must be a JSON object"):
        load_project_file(_project(tmp_path, "list.kicad_pro", []))
