"""Not-expected/withdrawn session override tests."""

from __future__ import annotations

import json

import pytest

from utils.ingest_summary import build_ingest_summary
from utils.ingest_validation import IngestValidationError, validate_upload_target
from utils.session_status import (
    SessionStatusError,
    clear_session_override,
    session_overrides,
    set_session_override,
)


def test_override_hides_missing_session_and_restore_recovers_worklist(temp_project):
    result = set_session_override(
        temp_project,
        "sub-902",
        "ses-02",
        "withdrawn",
        "Dropped out after baseline",
        "admin",
        is_admin=True,
    )
    assert result["backup"]
    overrides = session_overrides(temp_project)
    assert overrides[("sub-902", "ses-02")]["status"] == "withdrawn"
    summary = build_ingest_summary(temp_project)
    assert not any(
        issue["code"] == "session_missing"
        and issue["subject"] == "sub-902"
        and issue["session"] == "ses-02"
        for issue in summary["issues"]
    )
    assert any(
        row["subject"] == "sub-902"
        and row["session"] == "ses-02"
        and row["status"] == "not_expected"
        for row in summary["coverage"]
    )

    restored = clear_session_override(
        temp_project, "sub-902", "ses-02", "admin", is_admin=True
    )
    assert restored["backup"]
    assert session_overrides(temp_project) == {}
    summary = build_ingest_summary(temp_project)
    assert any(
        issue["code"] == "session_missing"
        and issue["subject"] == "sub-902"
        and issue["session"] == "ses-02"
        for issue in summary["issues"]
    )
    actions = [
        json.loads(line)["action"]
        for line in (temp_project.audit_dir / "session_status.jsonl").read_text().splitlines()
    ]
    assert actions == ["mark_not_expected", "restore_expected"]


def test_restore_preserves_other_overrides(temp_project):
    for subject in ("sub-902", "sub-903"):
        set_session_override(
            temp_project,
            subject,
            "ses-02",
            "not_expected",
            "Dropped out",
            "admin",
            is_admin=True,
        )
    clear_session_override(temp_project, "sub-902", "ses-02", "admin", is_admin=True)
    assert list(session_overrides(temp_project)) == [("sub-903", "ses-02")]


def test_corrupt_override_fails_closed_for_summary_upload_and_restore(temp_project):
    path = temp_project.bids_dir.parent / "derivatives" / "qc" / "session_status.tsv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "participant_id\tstatus\nsub-902\twithdrawn\n", encoding="utf-8"
    )
    with pytest.raises(IngestValidationError, match="required columns"):
        build_ingest_summary(temp_project)
    with pytest.raises(IngestValidationError, match="required columns"):
        validate_upload_target(temp_project, "sub-902", "ses-02")
    with pytest.raises(SessionStatusError, match="required columns"):
        session_overrides(temp_project)


def test_override_requires_admin_and_reason(temp_project):
    with pytest.raises(SessionStatusError, match="Administrator"):
        set_session_override(
            temp_project,
            "sub-902",
            "ses-02",
            "withdrawn",
            "Dropped out",
            "ra1",
            is_admin=False,
        )
    with pytest.raises(SessionStatusError, match="reason is required"):
        set_session_override(
            temp_project,
            "sub-902",
            "ses-02",
            "withdrawn",
            " ",
            "admin",
            is_admin=True,
        )
