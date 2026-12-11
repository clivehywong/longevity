"""Guarded participant-table import tests."""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

import pytest

from utils.participants import (
    apply_participant_import,
    group_summary,
    participant_session_coverage,
    plan_participant_import,
)


def _write_participants(project, text):
    path = project.bids_dir / "participants.tsv"
    path.write_text(text, encoding="utf-8")
    return path


def _rows(path):
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def test_merge_adds_group_and_preserves_omitted_participants(temp_project):
    path = _write_participants(
        temp_project,
        "participant_id\tAge\tGender\nsub-902\t65\tF\nsub-903\t64\tM\n",
    )
    plan = plan_participant_import(
        temp_project,
        b"participant_id,group,Age\n902,Control,66\n904,Walking,61\n",
        "participants.csv",
    )
    assert plan["errors"] == []
    assert len(plan["changes"]) == 2
    result = apply_participant_import(temp_project, plan, "ra1")
    assert result["added"] == 1
    assert result["updated"] == 1
    assert result["backup"]
    rows = _rows(path)
    assert [row["participant_id"] for row in rows] == ["sub-902", "sub-903", "sub-904"]
    assert rows[0]["group"] == "Control"
    assert rows[0]["Age"] == "66"
    assert rows[0]["Gender"] == "F"
    assert rows[1]["group"] == ""  # Omitted row is unchanged.
    assert rows[2]["group"] == "Walking"
    audit = (temp_project.audit_dir / "participants_import.jsonl").read_text()
    assert json.loads(audit)["actor"] == "ra1"


def test_blank_optional_cells_preserve_existing_values(temp_project):
    _write_participants(
        temp_project,
        "participant_id\tAge\tGender\tgroup\nsub-902\t65\tF\tControl\n",
    )
    plan = plan_participant_import(
        temp_project,
        b"subject_id,grouping,Age\n902,control,\n",
        "participants.csv",
    )
    assert plan["errors"] == []
    assert plan["changes"] == []  # Existing group casing wins; Age stays 65.
    rows = plan["rows"]
    assert rows[0] == ["sub-902", "65", "F", "Control"]


def test_group_change_is_explicit_in_preview(temp_project):
    _write_participants(
        temp_project,
        "participant_id\tgroup\nsub-902\tControl\n",
    )
    plan = plan_participant_import(
        temp_project, b"participant_id,group\n902,Walking\n", "update.csv"
    )
    assert plan["errors"] == []
    assert plan["changes"][0]["fields"]["group"] == {
        "old": "Control", "new": "Walking"
    }


def test_missing_group_and_duplicate_ids_are_errors(temp_project):
    missing = plan_participant_import(
        temp_project, b"participant_id,Age\n902,65\n", "bad.csv"
    )
    assert any("group column" in error for error in missing["errors"])

    duplicate = plan_participant_import(
        temp_project,
        b"participant_id,group\n902,A\nsub-902,B\n",
        "duplicate.csv",
    )
    assert any("duplicate participant" in error for error in duplicate["errors"])


def test_blank_group_and_invalid_age_are_errors(temp_project):
    plan = plan_participant_import(
        temp_project,
        b"participant_id,group,Age\n902,,65\n903,Control,not-a-number\n",
        "bad.csv",
    )
    assert any("group is required" in error for error in plan["errors"])
    assert any("invalid Age" in error for error in plan["errors"])


def test_new_group_is_warning_not_silent_normalization(temp_project):
    _write_participants(
        temp_project, "participant_id\tgroup\nsub-902\tControl\n"
    )
    plan = plan_participant_import(
        temp_project, b"participant_id,group\n903,Intervention\n", "new.csv"
    )
    assert plan["errors"] == []
    assert any("new group label" in warning for warning in plan["warnings"])


def test_apply_rejects_table_changed_after_preview(temp_project):
    path = _write_participants(temp_project, "participant_id\tgroup\n")
    plan = plan_participant_import(
        temp_project, b"participant_id,group\n902,Control\n", "update.csv"
    )
    path.write_text("participant_id\tgroup\nsub-999\tOther\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after the preview"):
        apply_participant_import(temp_project, plan, "ra1")
    assert "sub-999" in path.read_text(encoding="utf-8")


def test_group_summary_counts_sessions_and_unassigned(tmp_path):
    bids = tmp_path / "bids"
    for subject, sessions in {
        "sub-902": ("ses-01", "ses-02"),
        "sub-903": ("ses-01",),
        "sub-905": ("ses-01", "ses-02"),
    }.items():
        for session in sessions:
            (bids / subject / session).mkdir(parents=True)
    rows = [
        {"participant_id": "sub-902", "group": "Control"},
        {"participant_id": "sub-903", "group": "Control"},
        {"participant_id": "sub-904", "group": "Walking"},
        {"participant_id": "sub-905", "group": ""},
    ]
    assert group_summary(rows, bids) == [
        {
            "Group": "Control", "Subjects": 2, "ses-01": 2, "ses-02": 1,
            "Both sessions": 1, "Percent": 50.0,
        },
        {
            "Group": "Unassigned", "Subjects": 1, "ses-01": 1, "ses-02": 1,
            "Both sessions": 1, "Percent": 25.0,
        },
        {
            "Group": "Walking", "Subjects": 1, "ses-01": 0, "ses-02": 0,
            "Both sessions": 0, "Percent": 25.0,
        },
    ]


def test_participant_session_coverage(tmp_path):
    bids = tmp_path / "bids"
    (bids / "sub-902" / "ses-01").mkdir(parents=True)
    (bids / "sub-902" / "ses-02").mkdir()
    (bids / "sub-903" / "ses-01").mkdir(parents=True)
    assert participant_session_coverage(bids, "sub-902") == {
        "ses-01": "✅", "ses-02": "✅", "Both sessions": "✅"
    }
    assert participant_session_coverage(bids, "sub-903") == {
        "ses-01": "✅", "ses-02": "—", "Both sessions": "—"
    }


def test_participant_coverage_uses_configured_session_count(tmp_path):
    bids = tmp_path / "bids"
    sessions = ("ses-baseline", "ses-followup", "ses-year2")
    for session in sessions[:2]:
        (bids / "sub-902" / session).mkdir(parents=True)
    assert participant_session_coverage(bids, "sub-902", sessions) == {
        "ses-baseline": "✅",
        "ses-followup": "✅",
        "ses-year2": "—",
        "All sessions": "—",
    }
    summary = group_summary(
        [{"participant_id": "sub-902", "group": "Control"}], bids, sessions
    )
    assert summary[0]["ses-year2"] == 0
    assert summary[0]["All sessions"] == 0


def test_age_leading_zero_is_normalized(temp_project):
    _write_participants(
        temp_project, "participant_id\tAge\tGender\tgroup\nsub-902\t65\tF\tControl\n"
    )
    plan = plan_participant_import(
        temp_project, b"participant_id,group,Age\n902,Control,066\n", "age.csv"
    )
    assert plan["errors"] == []
    assert plan["rows"][0][plan["header"].index("Age")] == "66"


def test_chinese_names_and_extra_columns_are_preserved(temp_project):
    _write_participants(
        temp_project,
        "participant_id\tAge\tGender\tgroup\nsub-902\t65\tF\tControl\n",
    )
    content = (
        "participant_id,group,name_en,name_zh,preferred_name,notes\n"
        "902,Control,SYNTHPATIENT ALPHA,合成測試甲,測甲,Retired teacher\n"
        "903,Walking,SYNTHPATIENT BETA,合成測試乙,測乙,Night walks\n"
    ).encode("utf-8")
    plan = plan_participant_import(temp_project, content, "participants.csv")
    assert plan["errors"] == []
    result = apply_participant_import(temp_project, plan, "ra1")
    assert result["added"] == 1
    assert result["updated"] == 1
    rows = _rows(temp_project.bids_dir / "participants.tsv")
    assert rows[0]["name_zh"] == "合成測試甲"
    assert rows[0]["preferred_name"] == "測甲"
    assert rows[1]["name_zh"] == "合成測試乙"
    assert rows[1]["notes"] == "Night walks"


def test_semicolon_tsv_and_aliases_are_accepted(temp_project):
    plan = plan_participant_import(
        temp_project,
        "subject;arm;Gender\n902;Control;female\n".encode(),
        "participants.txt",
    )
    # .txt defaults to TSV; semicolon use requires .csv for sniffing.
    assert plan["errors"]

    plan = plan_participant_import(
        temp_project,
        "subject;arm;Gender\n902;Control;female\n".encode(),
        "participants.csv",
    )
    assert plan["errors"] == []
    assert plan["rows"][0][:3] == ["sub-902", "Control", "F"]


def test_participant_page_uses_archived_dicom_name_fallback(temp_project, monkeypatch):
    path = (
        Path(__file__).resolve().parents[2]
        / "neuconn_app/pages_ingest/04_participants.py"
    )
    spec = importlib.util.spec_from_file_location("participant_archive_fallback", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "inbox_patient_names", lambda project: {})
    monkeypatch.setattr(module, "list_jobs", lambda project, limit: [])

    rows = module._with_dicom_names(
        temp_project,
        [{"participant_id": "sub-902", "group": "Control"}],
        ("ses-01", "ses-02"),
        {("sub-902", "ses-01"): ["ARCHIVED PATIENT"]},
    )
    assert rows[0]["DICOM PatientName"] == "ARCHIVED PATIENT"


def test_participant_page_shows_derived_session_withdrawals(temp_project, monkeypatch):
    path = (
        Path(__file__).resolve().parents[2]
        / "neuconn_app/pages_ingest/04_participants.py"
    )
    spec = importlib.util.spec_from_file_location("participant_withdrawals", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "inbox_patient_names", lambda project: {})
    monkeypatch.setattr(module, "list_jobs", lambda project, limit: [])

    from utils.session_status import status_path

    overrides_path = status_path(temp_project)
    overrides_path.parent.mkdir(parents=True, exist_ok=True)
    overrides_path.write_text(
        "participant_id\tsession_id\tstatus\tnotes\n"
        "sub-902\tses-02\twithdrawn\tDropped out after baseline\n"
        "sub-903\tses-01\tnot_expected\tNo baseline visit scheduled\n",
        encoding="utf-8",
    )
    participants_path = temp_project.bids_dir / "participants.tsv"
    before = participants_path.read_bytes()

    rows = module._with_dicom_names(
        temp_project,
        [
            {"participant_id": "sub-902", "group": "Control"},
            {"participant_id": "sub-903", "group": "Walking"},
        ],
        ("ses-01", "ses-02"),
        {},
    )

    assert rows[0]["Not expected / withdrawn"] == (
        "ses-02 (withdrawn): Dropped out after baseline"
    )
    assert rows[1]["Not expected / withdrawn"] == (
        "ses-01 (not expected): No baseline visit scheduled"
    )
    assert participants_path.read_bytes() == before
