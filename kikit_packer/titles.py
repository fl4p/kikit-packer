"""The panel's title block, as the KiKit plugin sets it: the packed boards' titles listed in the
title ("2x Sensor-B + Controller"), with text variables expanded against each board's own
project."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

COMMENT_COUNT = 9  # KiCad's title block has comments 1 to 9

# The smallest board pcbnew loads: a stand-in next to a copy of a source's project, so the
# project's text variables can be expanded with KiCad's own function (pcbnew.ExpandTextVars)
# without loading the source board again.
_STUB_BOARD = '(kicad_pcb (version 20241229) (generator "kikit-packer"))\n'


def read_title_block(board) -> dict[str, Any]:
    block = board.GetTitleBlock()
    return {
        "title": str(block.GetTitle()),
        "revision": str(block.GetRevision()),
        "company": str(block.GetCompany()),
        "date": str(block.GetDate()),
        "comments": [str(block.GetComment(index)) for index in range(COMMENT_COUNT)],
    }


def write_title_block(board, record: dict[str, Any]) -> None:
    block = board.GetTitleBlock()
    block.SetTitle(record["title"])
    block.SetRevision(record["revision"])
    block.SetCompany(record["company"])
    block.SetDate(record["date"])
    for index, comment in enumerate(record["comments"]):
        block.SetComment(index, comment)
    board.SetTitleBlock(block)


def expand_text_vars(texts: list[str], project_file: Path | None, stem: str, workdir: Path) -> list[str]:
    """Expand text variables (${PROJECT_TITLE}, ${PROJECTNAME}, ...) in `texts` as the plugin does,
    against the project `project_file` of a board named `stem` (None: a board without one).
    `workdir` must be a new, empty directory; the copy and stand-in board stay there."""
    import pcbnew

    workdir.mkdir(parents=True)
    board_path = workdir / (stem + ".kicad_pcb")
    # the board first: pcbnew must find the project already there when it loads the board
    board_path.write_text(_STUB_BOARD, encoding="utf-8")
    if project_file is not None:
        shutil.copyfile(str(project_file), str(workdir / (stem + ".kicad_pro")))
    board = pcbnew.LoadBoard(str(board_path))
    if board is None:
        raise RuntimeError(f"pcbnew could not load the title stand-in {board_path}")
    project = board.GetProject()
    return [str(pcbnew.ExpandTextVars(text, project)) for text in texts]


def board_label(title: str, revision: str, name: str) -> str:
    """The plugin's label for a board: its title (or its name) and revision, joined by '-'."""
    return "-".join(part for part in (title or name, revision) if part)


def merged_title(labels: list[tuple[str, int]]) -> str:
    """'2x A + B' from [(label, copies), ...] in board order; rows with the same label add up."""
    counts: dict[str, int] = {}
    for label, copies in labels:
        counts[label] = counts.get(label, 0) + copies
    return " + ".join(f"{count}x {label}" if count > 1 else label for label, count in counts.items())
