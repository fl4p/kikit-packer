import copy

import pytest

from kikit_packer.titles import board_label, merged_title
from kikit_packer.verify import VerificationError, _verify_title_block


def test_board_label_is_title_or_name_and_revision():
    assert board_label("Sensor", "B", "sensor-v2") == "Sensor-B"
    assert board_label("", "B", "sensor-v2") == "sensor-v2-B"
    assert board_label("Sensor", "", "sensor-v2") == "Sensor"
    assert board_label("", "", "sensor-v2") == "sensor-v2"


def test_merged_title_counts_copies_in_board_order():
    assert merged_title([("B", 1), ("A", 2)]) == "B + 2x A"
    # rows with the same label add up, at the first row's place
    assert merged_title([("A", 1), ("B", 1), ("A", 2)]) == "3x A + B"
    assert merged_title([("A", 1)]) == "A"


def _block(title="Main", revision="3"):
    return {"title": title, "revision": revision, "company": "ACME", "date": "2026-12-15", "comments": ["keep"] + [""] * 8}


class _SavedBlock:
    def __init__(self, record):
        self.record = record

    def GetTitle(self):
        return self.record["title"]

    def GetRevision(self):
        return self.record["revision"]

    def GetCompany(self):
        return self.record["company"]

    def GetDate(self):
        return self.record["date"]

    def GetComment(self, index):
        return self.record["comments"][index]


class _Board:
    def __init__(self, record):
        self.block = _SavedBlock(record)

    def GetTitleBlock(self):
        return self.block


def _source(number, stem, block, project_sha256=None):
    return {
        "source_id": f"source-{number}",
        "original_path": f"/boards/{stem}.kicad_pcb",
        "inspection": {"title_block": block},
        "companions": {"kicad_pro": {"present": project_sha256 is not None, "sha256": project_sha256}},
    }


def _plan(merged=True):
    labels = [
        {"row_id": "row-0001", "label": "Main-3", "copies": 1, "project_sha256": "a" * 64},
        {"row_id": "row-0002", "label": "Long-B", "copies": 2, "project_sha256": None},
    ]
    expected = _block("Main-3 + 2x Long-B", "") if merged else _block()
    return {
        "authority": {"source_id": "source-0001"},
        "sources": [_source("0001", "main", _block(), "a" * 64), _source("0002", "long", _block("Long", "B"))],
        "resolved_settings": {"project": {"merge_board_titles": merged, "boards": [
            {"board": "/boards/main.kicad_pcb", "qty": 1},
            {"board": "/boards/long.kicad_pcb", "qty": 2},
        ]}},
        "title_block": {"merged": merged, "labels": labels if merged else [], "expected": expected},
    }


@pytest.mark.parametrize("merged", [True, False])
def test_title_block_matching_the_plan_passes(merged):
    plan = _plan(merged)
    _verify_title_block(_Board(plan["title_block"]["expected"]), plan)


def _mutations():
    def saved(plan):
        board = copy.deepcopy(plan["title_block"]["expected"])
        board["comments"][0] = "edited"
        return plan, board

    def planned_title(plan):
        # planned and saved agree, but the plan's title is not the boards' labels
        plan["title_block"]["expected"]["title"] = "Something else"
        return plan, plan["title_block"]["expected"]

    def planned_company(plan):
        plan["title_block"]["expected"]["company"] = "Other"
        return plan, plan["title_block"]["expected"]

    def missing_row(plan):
        del plan["title_block"]["labels"][1]
        plan["title_block"]["expected"]["title"] = "Main-3"
        return plan, plan["title_block"]["expected"]

    def wrong_copies(plan):
        plan["title_block"]["labels"][1]["copies"] = 1
        plan["title_block"]["expected"]["title"] = "Main-3 + Long-B"
        return plan, plan["title_block"]["expected"]

    def merge_flag(plan):
        plan["resolved_settings"]["project"]["merge_board_titles"] = False
        return plan, plan["title_block"]["expected"]

    def kept_revision(plan):
        plan["title_block"]["expected"]["revision"] = "3"
        return plan, plan["title_block"]["expected"]

    def wrong_label(plan):
        # consistent with the expected title, but not what the board's title block says
        plan["title_block"]["labels"][1]["label"] = "Short-B"
        plan["title_block"]["expected"]["title"] = "Main-3 + 2x Short-B"
        return plan, plan["title_block"]["expected"]

    def other_project(plan):
        plan["title_block"]["labels"][0]["project_sha256"] = "b" * 64
        return plan, plan["title_block"]["expected"]

    return [
        saved, planned_title, planned_company, missing_row, wrong_copies, merge_flag, kept_revision,
        wrong_label, other_project,
    ]


def test_label_with_text_variables_is_taken_from_the_plan():
    plan = _plan()
    plan["sources"][1]["inspection"]["title_block"]["title"] = "${LONG_NAME}"
    plan["title_block"]["labels"][1]["label"] = "Long board-B"
    plan["title_block"]["expected"]["title"] = "Main-3 + 2x Long board-B"
    _verify_title_block(_Board(plan["title_block"]["expected"]), plan)


@pytest.mark.parametrize("mutation", _mutations())
def test_title_block_mismatch_is_rejected(mutation):
    plan, saved = mutation(_plan())
    with pytest.raises(VerificationError):
        _verify_title_block(_Board(saved), plan)


def test_unmerged_plan_with_labels_is_rejected():
    plan = _plan(merged=False)
    plan["title_block"]["labels"] = _plan()["title_block"]["labels"]
    with pytest.raises(VerificationError):
        _verify_title_block(_Board(plan["title_block"]["expected"]), plan)
