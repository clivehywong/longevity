"""Spreadsheet-style participant editor validation tests."""

from __future__ import annotations

import pandas as pd

from utils.participant_editor import clean_participant_frame, plan_grid_import
from utils.participants import apply_participant_import


def _rows():
    return [{"participant_id": "sub-902", "group": "Control", "Age": "65"}]


def test_grid_edit_and_new_row_use_guarded_import(temp_project):
    (temp_project.bids_dir / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\nsub-902\tControl\t65\n", encoding="utf-8"
    )
    original = _rows()
    edited = clean_participant_frame(original, ["participant_id", "group", "Age"])
    edited.loc[0, "group"] = "Walking"
    edited.loc[1] = ["sub-904", "Control", "61"]

    plan = plan_grid_import(
        temp_project, original, edited, ["participant_id", "group", "Age"]
    )
    assert plan["errors"] == []
    actions = {change["participant_id"]: change["action"] for change in plan["changes"]}
    assert actions == {"sub-902": "update", "sub-904": "add"}
    assert plan["changes"][0]["fields"]["group"] == {
        "old": "Control", "new": "Walking"
    }


def test_no_change_participant_import_writes_nothing(temp_project):
    before = set(temp_project.backup_dir.iterdir())
    result = apply_participant_import(
        temp_project, {"errors": [], "changes": []}, "admin"
    )
    assert result == {"changed": False, "backup": "", "added": 0, "updated": 0}
    assert set(temp_project.backup_dir.iterdir()) == before


def test_grid_rejects_existing_id_change(temp_project):
    original = _rows()
    edited = clean_participant_frame(original)
    edited.loc[0, "participant_id"] = "sub-999"
    plan = plan_grid_import(temp_project, original, edited)
    assert any("is locked" in error for error in plan["errors"])


def test_grid_rejects_row_deletion(temp_project):
    original = _rows()
    edited = clean_participant_frame(original).drop(index=0)
    plan = plan_grid_import(temp_project, original, edited)
    assert any("Row deletion is not allowed" in error for error in plan["errors"])


def test_grid_new_row_requires_group(temp_project):
    original = _rows()
    edited = clean_participant_frame(original)
    edited.loc[1] = ["sub-904", "", "61"]
    plan = plan_grid_import(temp_project, original, edited)
    assert any("group is required" in error for error in plan["errors"])


def test_empty_table_allows_new_participant_row(temp_project):
    (temp_project.bids_dir / "participants.tsv").write_text(
        "participant_id\tgroup\n", encoding="utf-8"
    )
    edited = pd.DataFrame([{"participant_id": "sub-904", "group": "Control"}])
    plan = plan_grid_import(temp_project, [], edited, ["participant_id", "group"])
    assert plan["errors"] == []
    assert plan["changes"][0]["action"] == "add"


def test_grid_rejects_new_columns_and_directs_to_paste(temp_project):
    original = _rows()
    edited = clean_participant_frame(original)
    edited["Site"] = "HKBU"
    plan = plan_grid_import(temp_project, original, edited)
    assert any("New columns must be added through Paste table" in error for error in plan["errors"])
