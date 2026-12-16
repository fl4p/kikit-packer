"""The panel's project file (.kicad_pro). KiKit's panel starts as a new KiCad project; KiKit copies
into it only the authority's board design settings and text variables, and writes the net classes
of every appended board (renamed per copy) as classes, patterns and assignments
(Panel.transferProjectSettings, Panel._inheritNetClasses). Those are the sections checked here; the
rest of the file (schematic and ERC settings, sheets, last paths, format versions) is KiCad's for a
new project and does not reach the panel's fabrication outputs."""

import copy
import json
from pathlib import Path
from typing import Any, Callable

from .protocol import digest

SECTIONS = ("design_settings", "text_variables", "net_classes", "netclass_patterns", "netclass_assignments")


class CompanionError(ValueError):
    pass


def load_project_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CompanionError(f"project file cannot be read as JSON: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise CompanionError(f"project file must be a JSON object: {path}")
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, float):
        return format(value, ".15g")
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _get(value: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise CompanionError("project file has no " + "/".join(keys))
        value = value[key]
    return value


_STUB_BOARD = '(kicad_pcb (version 20241229) (generator "kikit-packer"))\n'


def as_kicad_saves(value: dict[str, Any]) -> dict[str, Any]:
    """A project as the running KiCad loads and saves it (beside a stand-in board): KiCad fills
    in its current defaults, so a project from an older KiCad compares with the panel's, which
    KiCad saves again when it refills the panel."""
    import shutil
    import tempfile

    import pcbnew

    # a new directory each time: KiCad keeps every project it loads, by path
    directory = Path(tempfile.mkdtemp(prefix="kikit-packer-project-"))
    try:
        board_path = directory / "project.kicad_pcb"
        board_path.write_text(_STUB_BOARD, encoding="utf-8")
        (directory / "project.kicad_pro").write_text(json.dumps(value), encoding="utf-8")
        board = pcbnew.LoadBoard(str(board_path))
        if board is None or not board.Save(str(board_path)):
            raise CompanionError("KiCad could not load and save the project")
        return load_project_file(directory / "project.kicad_pro")
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def new_project() -> dict[str, Any]:
    """The project the running KiCad writes for a board that has none."""
    import shutil
    import tempfile

    import pcbnew

    directory = Path(tempfile.mkdtemp(prefix="kikit-packer-project-"))
    try:
        board_path = directory / "project.kicad_pcb"
        board_path.write_text(_STUB_BOARD, encoding="utf-8")
        board = pcbnew.LoadBoard(str(board_path))
        if board is None or not board.Save(str(board_path)):
            raise CompanionError("KiCad could not create a project")
        return load_project_file(directory / "project.kicad_pro")
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def project_sections(value: dict[str, Any]) -> dict[str, str]:
    """The checked sections of a panel's project file, each as a digest, as KiCad saves it."""
    value = as_kicad_saves(value)
    design = copy.deepcopy(_get(value, "board", "design_settings"))
    if not isinstance(design, dict):
        raise CompanionError("project design settings must be an object")
    # KiKit moves each board's DRC exclusions with the board (new positions and item IDs)
    design.pop("drc_exclusions", None)
    net_settings = _get(value, "net_settings")
    sections = {
        "design_settings": design,
        "text_variables": value.get("text_variables") or {},
        "net_classes": _get(net_settings, "classes"),
        # KiKit lists the patterns of each board's Default class from a set, in arbitrary order;
        # KiCad ranks a net's classes by class order, not pattern order
        "netclass_patterns": sorted(
            _jsonable(net_settings.get("netclass_patterns") or []),
            key=lambda item: json.dumps(item, sort_keys=True),
        ),
        "netclass_assignments": net_settings.get("netclass_assignments") or {},
    }
    return {name: digest(_jsonable(sections[name])) for name in SECTIONS}


def expected_panel_project(
    authority_project: Path,
    reference_authority_board,
    placed_boards: list,
    rename_net: str,
) -> dict[str, Any]:
    """The checked sections of the project KiKit writes for the panel (predicted_panel_project)."""
    return {"sections": project_sections(
        predicted_panel_project(authority_project, reference_authority_board, placed_boards, rename_net)
    )}


def predicted_panel_project(
    authority_project: Path,
    reference_authority_board,
    placed_boards: list,
    rename_net: str,
) -> dict[str, Any]:
    """The project KiKit writes for the panel, as far as it comes from the boards, derived with
    KiKit's own code from the authority's project and each placed board (pcbnew boards loaded
    from their snapshots, whose .kicad_pro lies beside them), in append order."""
    from types import SimpleNamespace

    from kikit.panelize import Panel, netClassesDefaultFirst

    state = SimpleNamespace(newNetClasses={}, netCLassPatterns=[], netClassAssignments={})
    state._assignNetToClasses = lambda nets, patterns: Panel._assignNetToClasses(state, nets, patterns)  # type: ignore[arg-type]

    def inherit(board, renamer: Callable[[str], str]) -> None:
        try:
            Panel._inheritNetClasses(state, board, renamer)  # type: ignore[arg-type]
        except (KeyError, TypeError, AttributeError) as exc:
            # KiKit needs net_settings.classes with a Default class in each board's project
            raise CompanionError(
                f"the project beside {board.GetFileName()} has no usable net classes ({exc!r}); "
                "KiKit needs net_settings.classes with a Default class"
            ) from exc

    if reference_authority_board is not None:
        inherit(reference_authority_board, lambda name: name)
    for index, board in enumerate(placed_boards):
        inherit(board, lambda name, index=index: rename_net.format(n=index, orig=name))
    authority = load_project_file(authority_project)
    # as Panel.transferProjectSettings: the panel's project is a new one KiCad writes, with the
    # authority's design settings and text variables and every board's net classes put in
    panel = new_project()
    try:
        panel["board"]["design_settings"] = copy.deepcopy(authority["board"]["design_settings"])
        # KiKit transfers nothing (silently) when this is missing
        authority["board"]["design_settings"]["rule_severities"]
        classes = authority["net_settings"]["classes"] + [item.serialize() for item in state.newNetClasses.values()]
    except (KeyError, TypeError) as exc:
        raise CompanionError(
            f"authority project has no design settings, rule severities or net classes: {authority_project}"
        ) from exc
    panel["text_variables"] = copy.deepcopy(authority.get("text_variables", {}))
    panel["net_settings"]["classes"] = netClassesDefaultFirst(classes)
    panel["net_settings"]["netclass_patterns"] = state.netCLassPatterns
    panel["net_settings"]["netclass_assignments"] = state.netClassAssignments
    return panel


def verify_project_authority(path: Path, expected: dict[str, Any]) -> None:
    actual = project_sections(load_project_file(path))
    for name in SECTIONS:
        if actual[name] != expected["sections"].get(name):
            raise CompanionError(f"panel project {name.replace('_', ' ')} differ from the authority's and the boards'")


def has_own_net_classes(path: Path) -> bool:
    """Whether a board's project gives some net another class than Default."""
    settings = load_project_file(path).get("net_settings") or {}
    classes = [item.get("name") for item in settings.get("classes") or [] if isinstance(item, dict)]
    return any(name != "Default" for name in classes) or bool(settings.get("netclass_patterns")) or bool(
        settings.get("netclass_assignments")
    )
