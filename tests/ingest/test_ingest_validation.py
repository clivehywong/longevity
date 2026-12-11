"""Participant/session registration enforcement across ingest entry points."""

from __future__ import annotations

from dataclasses import replace

import pytest

from script.import_inbox_batch import scan
from utils.ingest_jobs import create_job, list_jobs
from utils.ingest_validation import (
    IngestValidationError,
    participant_ids,
    registered_subjects,
    validate_ingest_target,
)


def test_uploadable_subjects_come_only_from_participant_table(temp_project):
    (temp_project.bids_dir / "sub-999").mkdir()
    (temp_project.dicom_dir / "sub-998").mkdir()
    assert "sub-999" not in registered_subjects(temp_project)
    assert "sub-998" not in registered_subjects(temp_project)
    assert "sub-902" in participant_ids(temp_project)


def test_create_job_rejects_unregistered_participant_without_creating_job(temp_project):
    with pytest.raises(IngestValidationError, match="Open Participants"):
        create_job(temp_project, "sub-999", "ses-01", "tester", "inbox")
    assert list_jobs(temp_project, limit=1000) == []


def test_create_job_rejects_undefined_session(temp_project):
    with pytest.raises(IngestValidationError, match="New sessions cannot be created"):
        create_job(temp_project, "sub-902", "ses-03", "tester", "inbox")
    assert list_jobs(temp_project, limit=1000) == []


def test_project_must_define_sessions(temp_project):
    project = replace(temp_project, expected_sessions=())
    with pytest.raises(IngestValidationError, match="no expected_sessions"):
        validate_ingest_target(project, "sub-902", "ses-01")


def test_inbox_scan_marks_unregistered_and_undefined_targets_ineligible(temp_project):
    for subject, session in (
        ("sub-999", "ses-01"),
        ("sub-902", "ses-03"),
        ("sub-902", "ses-02"),
    ):
        folder = temp_project.dicom_dir / subject / session
        folder.mkdir(parents=True)
        (folder / "image.dcm").write_bytes(b"not-a-dicom")

    rows = {
        (row["subject"], row["session"]): row
        for row in scan(temp_project)
    }
    assert not rows[("sub-999", "ses-01")]["eligible"]
    assert "not registered" in rows[("sub-999", "ses-01")]["reason"]
    assert not rows[("sub-902", "ses-03")]["eligible"]
    assert "not configured" in rows[("sub-902", "ses-03")]["reason"]
    assert rows[("sub-902", "ses-02")]["eligible"]


def test_not_expected_target_is_rejected_by_job_creation_and_inbox_scan(temp_project):
    from utils.session_status import clear_session_override, set_session_override

    set_session_override(
        temp_project,
        "sub-902",
        "ses-02",
        "withdrawn",
        "Dropped out after baseline",
        "admin",
        is_admin=True,
    )
    with pytest.raises(IngestValidationError, match="not available for upload"):
        create_job(temp_project, "sub-902", "ses-02", "tester", "inbox")
    assert list_jobs(temp_project, limit=1000) == []

    folder = temp_project.dicom_dir / "sub-902" / "ses-02"
    folder.mkdir(parents=True)
    (folder / "image.dcm").write_bytes(b"not-a-dicom")
    row = next(row for row in scan(temp_project) if row["session"] == "ses-02")
    assert row["eligible"] is False
    assert "marked withdrawn" in row["reason"]

    clear_session_override(
        temp_project, "sub-902", "ses-02", "admin", is_admin=True
    )
    assert create_job(temp_project, "sub-902", "ses-02", "tester", "inbox").exists()
