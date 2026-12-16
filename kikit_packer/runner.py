import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from .artifacts import ArtifactError, manifest_path, promote
from .command import child_argv
from .companions import CompanionError, expected_panel_project, has_own_net_classes, load_project_file
from .diagnostics import Diagnostic, warning
from .fingerprint import source_copy_profile
from .geometry import ORIGIN_FOR_ROTATION, rotate_box_in_area
from .inspect import inspect_board, load_as_saved, validate_authority
from .manifest import build_manifest
from .packcore import vcuts_clear
from .packing import PackingResult, PlanningError, legacy_optimal_pack, plan_v1
from .protocol import append_event, atomic_write_json, digest, file_sha256
from .titles import board_label, expand_text_vars, merged_title
from .snapshot import (
    SnapshotSource,
    snapshot_sources,
    verify_snapshots,
    verify_snapshots_from_plan,
)
from .verify import VerificationError, verify_result

IU_PER_MM = 1_000_000


def _emit(root: Path, contract: dict[str, Any], sequence: int, stage: str, event: str, payload=None) -> None:
    append_event(
        root / contract["events_path"],
        {
            "kind": "kikit-packer.event",
            "schema_version": 1,
            "run_id": contract["run_id"],
            "nonce": contract["nonce"],
            "sequence": sequence,
            "stage": stage,
            "event": event,
            "payload": payload or {},
        },
    )


class RunError(RuntimeError):
    def __init__(self, message: str, exit_code: int):
        super().__init__(message)
        self.exit_code = exit_code


def _jsonable(value: Any) -> Any:
    if isinstance(value, float):
        return format(value, ".15g")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if hasattr(value, "value"):
        return value.value
    return value


def _project_settings(project) -> dict[str, Any]:
    authority = project.panel.authority
    return _jsonable({
        "version": project.version,
        "authority": None if authority is None else {
            "board": authority.board,
            "reference_only": authority.reference_only,
        },
        "output": project.panel.output,
        "max_width_mm": project.panel.max_width_mm,
        "max_height_mm": project.panel.max_height_mm,
        "layout": asdict(project.panel.layout),
        "tabs": asdict(project.panel.tabs),
        "cuts": asdict(project.panel.cuts),
        "post": asdict(project.panel.post),
        "page": asdict(project.panel.page),
        "allow_mixed_layers": project.panel.allow_mixed_layers,
        "allow_mixed_thickness": project.panel.allow_mixed_thickness,
        "pack": project.panel.pack,
        "center": project.panel.center,
        "merge_board_titles": project.panel.merge_board_titles,
        "boards": [asdict(board) for board in project.boards],
    })


def _snapshot_record(root: Path, source: SnapshotSource, inspection) -> dict[str, Any]:
    return {
        "source_id": source.source_id,
        "original_path": str(source.board.original),
        "snapshot_path": str(source.board.relative),
        "sha256": source.board.sha256,
        "ignored_companions": [str(path) for path in source.ignored_companions],
        "companions": {
            "kicad_pro": {
                "present": source.kicad_pro is not None,
                "snapshot_path": None if source.kicad_pro is None else str(source.kicad_pro.relative),
                "sha256": None if source.kicad_pro is None else source.kicad_pro.sha256,
            },
            "kicad_dru": {
                "present": source.kicad_dru is not None,
                "snapshot_path": None if source.kicad_dru is None else str(source.kicad_dru.relative),
                "sha256": None if source.kicad_dru is None else source.kicad_dru.sha256,
            },
        },
        "inspection": _jsonable(asdict(inspection)),
    }


def _expected_panel_project(
    project, root: Path, snapshots, authority_source, instance_inputs
) -> tuple[Optional[dict[str, Any]], list[Diagnostic]]:
    """The sections of the panel's .kicad_pro that verification checks (companions.py), or None
    when the authority has no project (KiKit then transfers nothing into the panel's, and the
    boards' own net classes are lost: warned about)."""
    if authority_source.kicad_pro is None:
        placed = {source_id for _instance_id, source_id, *_ in instance_inputs}
        return None, [
            warning(
                "BOARD_NET_CLASSES_DROPPED",
                f"/sources/{source.source_id}",
                "the authority has no project, so this board's net classes do not reach the panel",
                board=str(source.board.original),
            )
            for source in snapshots
            if source.source_id in placed
            and source.kicad_pro is not None
            and has_own_net_classes(root / source.kicad_pro.relative)
        ]
    import pcbnew

    boards: dict[str, Any] = {}

    def board(source):
        if source.source_id not in boards:
            boards[source.source_id] = pcbnew.LoadBoard(str(root / source.board.relative))
        return boards[source.source_id]

    by_id = {source.source_id: source for source in snapshots}
    try:
        return expected_panel_project(
            root / authority_source.kicad_pro.relative,
            board(authority_source) if project.panel.authority.reference_only else None,
            [board(by_id[source_id]) for _instance_id, source_id, *_ in instance_inputs],
            project.panel.layout.rename_net,
        ), []
    except CompanionError as exc:
        raise RunError(str(exc), 3) from exc


def _panel_title_block(project, root: Path, by_original, inspections, authority_inspection) -> tuple[dict[str, Any], list[Diagnostic]]:
    """The title block the saved panel must have: the authority's, inherited by KiKit, with the
    title listing the packed boards (and no revision) when merge_board_titles is on, as in the
    KiKit plugin. Each label's text variables are expanded against its board's own project."""
    expected = dict(authority_inspection.title_block)
    expected["comments"] = list(expected["comments"])
    if not project.panel.merge_board_titles:
        return {"merged": False, "labels": [], "expected": expected}, []
    diagnostics: list[Diagnostic] = []
    expanded: dict[str, tuple[str, Optional[str]]] = {}
    labels = []
    for row_index, board in enumerate(project.boards, 1):
        source = by_original[board.board.resolve()]
        if source.source_id not in expanded:
            project_file = None if source.kicad_pro is None else root / source.kicad_pro.relative
            workdir = root / "titles" / source.source_id
            stem = source.board.original.stem
            block = inspections[source.source_id].title_block
            title, revision = expand_text_vars([block["title"], block["revision"]], project_file, stem, workdir)
            if "${" in title + revision:
                diagnostics.append(warning(
                    "TITLE_VARIABLE_UNRESOLVED",
                    f"/sources/{source.source_id}",
                    "the board's title or revision keeps a text variable its project does not define",
                    title=title,
                    revision=revision,
                ))
            copied = workdir / (stem + ".kicad_pro")
            expanded[source.source_id] = (
                board_label(title, revision, stem),
                file_sha256(copied) if project_file is not None else None,
            )
        label, project_sha256 = expanded[source.source_id]
        labels.append({
            "row_id": f"row-{row_index:04d}",
            "label": label,
            "copies": board.qty,
            "project_sha256": project_sha256,
        })
    expected["title"] = merged_title([(item["label"], item["copies"]) for item in labels])
    expected["revision"] = ""
    return {"merged": True, "labels": labels, "expected": expected}, diagnostics


def _runtime_versions() -> dict[str, str]:
    import kikit
    import pcbnew
    import rpack
    import shapely

    return {
        "python": sys.version.split()[0],
        "kicad": str(pcbnew.GetBuildVersion()),
        "pcbnew": str(pcbnew.GetBuildVersion()),
        "kikit": str(getattr(kikit, "__version__", "unknown")),
        "rectangle_packer": str(getattr(rpack, "__version__", "unknown")),
        "shapely": str(getattr(shapely, "__version__", "unknown")),
    }


def _inventory_at(inventory: dict[str, Any], rotation: int) -> dict[str, Any]:
    """A source's expected inventory with only the profiles for one placement angle."""
    key = str(rotation)
    return {
        **inventory,
        "profiles": {key: inventory["profiles"][key]},
        "substrates": {key: inventory["substrates"][key]},
    }


def placed_board_boxes(inspection, rotation: int, destination) -> tuple[list[int], list[int]]:
    """Where a board lands in the panel: its outline box and its box including parts that stick
    out of the outline, for a copy placed at `destination` turned by `rotation`. The same
    placement as the plan's (geometry.planned_substrate_bounds)."""
    left, top, right, bottom = inspection.copper_bounds_iu
    area = [left - IU_PER_MM, top - IU_PER_MM, right + IU_PER_MM, bottom + IU_PER_MM]
    x, y = destination
    boxes = []
    for bounds in (inspection.outline_bounds_iu, inspection.copper_bounds_iu):
        x0, y0, x1, y1 = rotate_box_in_area(bounds, area, rotation)
        boxes.append([x + x0, y + y0, x + x1, y + y1])
    return boxes[0], boxes[1]


def _vcut_check(instance_inputs, offset: int):
    """The packer's check for a V-cut panel: a V-cut runs across the whole panel, so only a
    layout whose cut lines miss every other board is accepted (packcore.iter_vcut_conflicts,
    strict: every edge facing another board is cut). The app has no frame."""

    def check(turned, positions) -> bool:
        rects, extents = [], []
        for (*_, inspection, _margin, _ordinal, _row, rotate), flag, position in zip(instance_inputs, turned, positions):
            outline, extent = placed_board_boxes(inspection, (rotate + (90 if flag else 0)) % 360, position)
            rects.append(outline)
            extents.append(extent)
        return vcuts_clear(rects, (False, False), offset, extents=extents)

    return check


def _plan_v1_with_cancellation(
    instance_ids,
    source_ids,
    sizes,
    max_width,
    max_height,
    candidate_limit,
    cancel_event,
    groups=None,
    turned_sizes=None,
    mode="free",
    center=False,
    accept=(),
):
    try:
        return plan_v1(
            instance_ids,
            source_ids,
            sizes,
            max_width,
            max_height,
            candidate_limit,
            cancelled=None if cancel_event is None else cancel_event.is_set,
            groups=groups,
            turned_sizes=turned_sizes,
            mode=mode,
            center=center,
            accept=accept,
        )
    except PlanningError as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("planning cancelled", 130) from exc
        raise


def prepare_run(project, candidate_limit: int = 1_048_576, cancel_event=None) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    from kikit.common import fakeKiCADGui

    _app = fakeKiCADGui()
    if project.panel.authority is None:
        raise RunError("legacy projects require --main", 2)
    if project.panel.output is None:
        raise RunError("an output path is required", 2)
    output = project.panel.output
    output.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="." + output.stem + ".kikit-packer-", dir=str(output.parent))).resolve()
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("planning cancelled", 130)
        snapshots = snapshot_sources(
            [board.board for board in project.boards],
            project.panel.authority.board,
            root,
        )
        by_original = {source.board.original.resolve(): source for source in snapshots}
        for source in snapshots:
            if source.kicad_pro is not None:
                try:
                    load_project_file(root / source.kicad_pro.relative)
                except CompanionError as exc:
                    raise RunError(f"project file of {source.board.original} cannot be used: {exc}", 3) from exc
        inspections = {}
        for source in snapshots:
            if cancel_event is not None and cancel_event.is_set():
                raise RunError("planning cancelled", 130)
            inspections[source.source_id] = inspect_board(root / source.board.relative, source.source_id)
        authority_source = by_original[project.panel.authority.board.resolve()]
        authority_inspection = inspections[authority_source.source_id]
        source_inspections = [inspections[by_original[board.board.resolve()].source_id] for board in project.boards]
        compatibility_diagnostics = validate_authority(
            authority_inspection,
            source_inspections,
            project.panel.allow_mixed_layers,
            project.panel.allow_mixed_thickness,
        )
        instance_ids: list[str] = []
        source_ids: list[str] = []
        sizes: list[tuple[int, int]] = []  # in the configured orientation (`rotate`)
        turned_sizes: list[Optional[tuple[int, int]]] = []  # turned by another 90deg, None if fixed
        instance_inputs = []
        groups: list[list[int]] = []  # per rotatable board row: the indices of its copies
        horizontal = round(project.panel.layout.horizontal_spacing_mm * IU_PER_MM)
        vertical = round(project.panel.layout.vertical_spacing_mm * IU_PER_MM)
        for row_index, board in enumerate(project.boards, 1):
            source = by_original[board.board.resolve()]
            inspection = inspections[source.source_id]
            left, top, right, bottom = inspection.copper_bounds_iu
            margin = round(board.margin_mm * IU_PER_MM)
            width, height = right - left + 2 * margin, bottom - top + 2 * margin

            def spaced(rotation, width=width, height=height):
                # the spacing applies to the panel's axes, so it is added after turning
                w, h = (height, width) if rotation % 180 else (width, height)
                return (w + horizontal, h + vertical)

            if board.allow_rotation:
                groups.append(list(range(len(sizes), len(sizes) + board.qty)))
            for ordinal in range(1, board.qty + 1):
                instance_id = f"row-{row_index:04d}/instance-{ordinal:04d}"
                instance_ids.append(instance_id)
                source_ids.append(source.source_id)
                sizes.append(spaced(board.rotate_deg))
                turned_sizes.append(spaced(board.rotate_deg + 90) if board.allow_rotation else None)
                instance_inputs.append((instance_id, source.source_id, inspection, margin, ordinal, row_index, board.rotate_deg))
        max_width = None if project.panel.max_width_mm is None else round(project.panel.max_width_mm * IU_PER_MM)
        max_height = None if project.panel.max_height_mm is None else round(project.panel.max_height_mm * IU_PER_MM)
        if project.legacy:
            # legacy projects have no rotate/allow_rotation: sizes are unturned, all may turn
            turns, positions = legacy_optimal_pack(sizes, max_width, max_height)
            placed_sizes = [(h, w) if turned else (w, h) for (w, h), turned in zip(sizes, turns)]
            width = max(x + w for (w, _), (x, _) in zip(placed_sizes, positions))
            height = max(y + h for (_, h), (_, y) in zip(placed_sizes, positions))
            packing = PackingResult((), (0, 0, width, height), 1 << len(sizes), 1 << len(sizes))
        else:
            accept = ()
            if project.panel.cuts.mode == "vcuts":
                accept = (_vcut_check(instance_inputs, round(project.panel.cuts.offset_mm * IU_PER_MM)),)
            packing = _plan_v1_with_cancellation(
                instance_ids,
                source_ids,
                sizes,
                max_width,
                max_height,
                candidate_limit,
                cancel_event,
                groups,
                turned_sizes,
                project.panel.pack,
                project.panel.center,
                accept,
            )
            turns = [item.rotated for item in packing.placements]
            positions = [(item.x_iu, item.y_iu) for item in packing.placements]
            placed_sizes = [(item.width_iu, item.height_iu) for item in packing.placements]
        rotations = [
            (rotate + (90 if turned else 0)) % 360
            for (*_, rotate), turned in zip(instance_inputs, turns)
        ]
        # what a copy looks like in the panel, for each angle a source is placed at
        copy_profiles = {}
        for source in snapshots:
            used = sorted({rotation for (_, source_id, *_), rotation in zip(instance_inputs, rotations) if source_id == source.source_id})
            if not used:
                continue  # a reference-only authority is not placed
            inspection = inspections[source.source_id]
            left, top, right, bottom = inspection.copper_bounds_iu
            source_board = load_as_saved(root / source.board.relative, bake=project.panel.layout.bake_text)
            copy_profiles[source.source_id] = source_copy_profile(
                source_board,
                [left - IU_PER_MM, top - IU_PER_MM, right + IU_PER_MM, bottom + IU_PER_MM],
                inspection.outline_bounds_iu,
                used,
            )
        instances = []
        for index, (instance_id, source_id, inspection, margin, ordinal, row_index, _rotate) in enumerate(instance_inputs):
            left, top, right, bottom = inspection.copper_bounds_iu
            rotation = rotations[index]
            coercions = []
            if inspection.copper_layers != authority_inspection.copper_layers:
                coercions.append({"code": "MIXED_LAYER_COUNT", "authority_layers": list(authority_inspection.copper_layers)})
            if inspection.thickness_iu != authority_inspection.thickness_iu:
                coercions.append({"code": "MIXED_THICKNESS", "authority_thickness_iu": authority_inspection.thickness_iu})
            instances.append({
                "instance_id": instance_id,
                "row_id": f"row-{row_index:04d}",
                "source_id": source_id,
                "ordinal": ordinal,
                "outline_bounds_iu": list(inspection.outline_bounds_iu),
                "copper_bounds_iu": list(inspection.copper_bounds_iu),
                "source_area_iu": [left - IU_PER_MM, top - IU_PER_MM, right + IU_PER_MM, bottom + IU_PER_MM],
                "packing_size_iu": list(placed_sizes[index]),
                "margin_iu": margin,
                "packing_rotation_deg": rotation,
                "append": {
                    "destination_iu": list(positions[index]),
                    "origin": ORIGIN_FOR_ROTATION[rotation],
                    "rotation_deg": rotation,
                },
                "expected_inventory": _inventory_at(copy_profiles[source_id], rotation),
                "coercions": coercions,
            })
        panel_project, project_diagnostics = _expected_panel_project(project, root, snapshots, authority_source, instance_inputs)
        title_block, title_diagnostics = _panel_title_block(project, root, by_original, inspections, authority_inspection)
        settings = _project_settings(project)
        sources = [_snapshot_record(root, source, inspections[source.source_id]) for source in snapshots]
        authority = {
            "source_id": authority_source.source_id,
            "reference_only": project.panel.authority.reference_only,
            "board_sha256": authority_source.board.sha256,
            "copper_layer_count": authority_inspection.copper_layer_count,
            "copper_layers": list(authority_inspection.copper_layers),
            "thickness_iu": authority_inspection.thickness_iu,
            "setup_sha256": authority_inspection.setup_sha256,
            "stackup": authority_inspection.stackup,
            "companions": {
                "kicad_pro": {
                    "present": authority_source.kicad_pro is not None,
                    "sha256": None if authority_source.kicad_pro is None else authority_source.kicad_pro.sha256,
                    "authority_profile": panel_project,
                },
                "kicad_dru": {"present": authority_source.kicad_dru is not None, "sha256": None if authority_source.kicad_dru is None else authority_source.kicad_dru.sha256},
            },
        }
        row_identities = [
            {
                "source_id": by_original[board.board.resolve()].source_id,
                "qty": board.qty,
                "margin_mm": format(board.margin_mm, ".15g"),
                "rotate_deg": board.rotate_deg,
                "allow_rotation": board.allow_rotation,
            }
            for board in project.boards
        ]
        digest_input = {
            "version": project.version,
            "settings": {
                key: settings[key]
                for key in (
                    "layout",
                    "tabs",
                    "cuts",
                    "post",
                    "page",
                    "allow_mixed_layers",
                    "allow_mixed_thickness",
                    "pack",
                    "center",
                    "merge_board_titles",
                )
            },
            "rows": row_identities,
            "sources": [
                (item["source_id"], item["sha256"], item["companions"]["kicad_pro"]["sha256"]) for item in sources
            ],
            "authority": authority,
            "max_width_iu": max_width,
            "max_height_iu": max_height,
            "candidate_limit": candidate_limit,
        }
        plan = {
            "kind": "kikit-packer.run-plan",
            "schema_version": 1,
            "run_id": str(uuid.uuid4()),
            "nonce": secrets.token_hex(32),
            "project_digest": digest(digest_input),
            "runtime": _runtime_versions(),
            "authority": authority,
            "sources": sources,
            "instances": instances,
            "title_block": title_block,
            "packing": {
                "max_width_iu": max_width,
                "max_height_iu": max_height,
                "candidate_limit": candidate_limit,
                "candidate_count": packing.candidate_count,
                "evaluated_count": packing.evaluated_count,
                "bounds_iu": list(packing.bounds_iu),
            },
            "resolved_settings": {
                "project": settings,
                "kikit_raw_preset": {},
                "kikit_raw_preset_digest": "0" * 64,
                "kikit_processed_preset_digest": "0" * 64,
            },
            "diagnostics": (
                [diagnostic.to_dict() for inspection in inspections.values() for diagnostic in inspection.diagnostics]
                + [diagnostic.to_dict() for diagnostic in compatibility_diagnostics]
                + [diagnostic.to_dict() for diagnostic in project.diagnostics]
                + [diagnostic.to_dict() for diagnostic in title_diagnostics]
                + [diagnostic.to_dict() for diagnostic in project_diagnostics]
            ),
        }
        from .plugin_child import complete_raw_preset

        raw_preset = complete_raw_preset(plan)
        raw_preset_digest = digest(raw_preset)
        plan["resolved_settings"]["kikit_raw_preset"] = raw_preset
        plan["resolved_settings"]["kikit_raw_preset_digest"] = raw_preset_digest
        plan["resolved_settings"]["kikit_processed_preset_digest"] = raw_preset_digest
        digest_input["kikit_raw_preset"] = raw_preset
        digest_input["kikit_processed_preset_digest"] = raw_preset_digest
        plan["project_digest"] = digest(digest_input)
        plan_path = root / "run-plan.json"
        atomic_write_json(plan_path, plan)
        staged_output = Path("artifacts") / output.name
        contract = {
            "kind": "kikit-packer.run-contract",
            "schema_version": 1,
            "run_id": plan["run_id"],
            "nonce": plan["nonce"],
            "staging_root": str(root),
            "run_plan_path": "run-plan.json",
            "run_plan_sha256": file_sha256(plan_path),
            "staged_output": str(staged_output),
            "plugin_result_path": "plugin-result.json",
            "events_path": "events.jsonl",
            "log_limits": {
                "stdout_bytes": 1_048_576,
                "stderr_bytes": 1_048_576,
                "events_bytes": 1_048_576,
            },
        }
        atomic_write_json(root / "run-contract.json", contract)
        verify_snapshots(root, snapshots)
        _emit(root, contract, 1, "plan", "completed", {"instances": len(instances)})
        return root, plan, contract
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


class _TailBuffer:
    def __init__(self, limit: int):
        self.limit = limit
        self.data = bytearray()

    def append(self, chunk: bytes) -> None:
        self.data.extend(chunk)
        if len(self.data) > self.limit:
            del self.data[: len(self.data) - self.limit]

    def text(self) -> str:
        return bytes(self.data).decode("utf-8", errors="replace")


def _drain(stream, buffer: _TailBuffer) -> None:
    for chunk in iter(lambda: stream.read(65536), b""):
        buffer.append(chunk)


def _windows_kill_job(process: subprocess.Popen):
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x00002000
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel.CloseHandle(job)
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
    if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(process._handle)):
        kernel.CloseHandle(job)
        raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
    return job


def _close_windows_job(job) -> None:
    if job is not None:
        import ctypes

        getattr(ctypes, "WinDLL")("kernel32", use_last_error=True).CloseHandle(job)


def _process_group_exists(process: subprocess.Popen) -> bool:
    if os.name == "nt":
        return process.poll() is None
    try:
        os.killpg(process.pid, 0)
        return True
    except (PermissionError, ProcessLookupError):
        return False


def _terminate_process_tree(process: subprocess.Popen, windows_job=None) -> None:
    if os.name == "nt" and windows_job is not None:
        _close_windows_job(windows_job)
    elif os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            if process.poll() is None:
                raise
    deadline = time.monotonic() + 3
    while _process_group_exists(process) and time.monotonic() < deadline:
        if process.poll() is None:
            try:
                process.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                pass
        else:
            time.sleep(0.05)
    if _process_group_exists(process):
        if os.name == "nt":
            process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    if process.poll() is None:
        process.wait(timeout=3)


def _run_child(
    argv,
    cwd: Path,
    environment: dict[str, str],
    stdout_limit: int,
    stderr_limit: int,
    cancel_event=None,
):
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=creationflags,
    )
    windows_job = _windows_kill_job(process)
    assert process.stdout is not None and process.stderr is not None
    stdout = _TailBuffer(stdout_limit)
    stderr = _TailBuffer(stderr_limit)
    drainers = [
        threading.Thread(target=_drain, args=(process.stdout, stdout), daemon=True),
        threading.Thread(target=_drain, args=(process.stderr, stderr), daemon=True),
    ]
    for drainer in drainers:
        drainer.start()
    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                _terminate_process_tree(process, windows_job)
                windows_job = None
                raise RunError("generation cancelled", 130)
            try:
                process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        deadline = time.monotonic() + 0.5
        while any(drainer.is_alive() for drainer in drainers) and time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                _terminate_process_tree(process, windows_job)
                windows_job = None
                raise RunError("generation cancelled", 130)
            for drainer in drainers:
                drainer.join(timeout=0.05)
        if any(drainer.is_alive() for drainer in drainers):
            _terminate_process_tree(process, windows_job)
            windows_job = None
            for drainer in drainers:
                drainer.join(timeout=1)
        if any(drainer.is_alive() for drainer in drainers):
            process.stdout.close()
            process.stderr.close()
            raise RunError("child output pipes did not close", 5)
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("generation cancelled", 130)
        _close_windows_job(windows_job)
        windows_job = None
        return process.returncode, stdout.text(), stderr.text()
    except BaseException:
        _terminate_process_tree(process, windows_job)
        for drainer in drainers:
            drainer.join(timeout=1)
        raise


def execute_prepared(
    project,
    interpreter: Path,
    root: Path,
    plan: dict[str, Any],
    contract: dict[str, Any],
    cancel_event=None,
) -> dict[str, Any]:
    output = project.panel.output
    assert output is not None
    try:
        environment = dict(os.environ)
        package_root = str(Path(__file__).resolve().parent.parent)
        environment["PYTHONPATH"] = package_root + (os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else "")
        _emit(root, contract, 2, "generate", "started")
        returncode, stdout, stderr = _run_child(
            child_argv(interpreter, root / "run-contract.json"),
            root,
            environment,
            contract["log_limits"]["stdout_bytes"],
            contract["log_limits"]["stderr_bytes"],
            cancel_event,
        )
        if returncode != 0:
            message = stderr[-4000:] or stdout[-4000:] or "KiKit child failed"
            raise RunError(message.strip(), 130 if returncode == 130 else 5)
        _emit(root, contract, 3, "generate", "completed")
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("generation cancelled", 130)
        _emit(root, contract, 4, "verify", "started")
        try:
            result = verify_result(root, plan, contract)
            verify_snapshots_from_plan(root, plan)
        except (VerificationError, OSError, RuntimeError) as exc:
            raise RunError(str(exc), 6) from exc
        _emit(root, contract, 5, "verify", "completed")
        staged_output = root / contract["staged_output"]
        staged_artifacts = [staged_output]
        for suffix in (".kicad_pro", ".kicad_dru"):
            candidate = staged_output.with_suffix(suffix)
            if candidate.exists():
                staged_artifacts.append(candidate)
        manifest = build_manifest(plan["project_digest"], plan, result, staged_artifacts)
        atomic_write_json(manifest_path(staged_output), manifest)
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("generation cancelled", 130)
        _emit(root, contract, 6, "promote", "started")
        try:
            promoted = promote(staged_output, output)
        except (ArtifactError, OSError) as exc:
            raise RunError(str(exc), 6) from exc
        _emit(root, contract, 7, "promote", "completed")
        return {"plan": plan, "result": result, "manifest": manifest, "artifacts": [str(path) for path in promoted], "stdout": stdout, "stderr": stderr}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def execute_run(project, interpreter: Path, candidate_limit: int = 1_048_576, cancel_event=None) -> dict[str, Any]:
    try:
        root, plan, contract = prepare_run(project, candidate_limit, cancel_event)
    except RunError:
        raise
    except PlanningError as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise RunError("planning cancelled", 130) from exc
        raise RunError(str(exc), 4) from exc
    except (OSError, RuntimeError) as exc:
        raise RunError(str(exc), 3) from exc
    return execute_prepared(project, interpreter, root, plan, contract, cancel_event)
