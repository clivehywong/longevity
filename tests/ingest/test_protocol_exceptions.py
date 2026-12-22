"""Accepted session-specific missing-protocol deviation tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from utils.ingest_jobs import list_jobs
from utils.ingest_summary import build_ingest_summary
from utils.protocol_exceptions import (
    FIELDS,
    ProtocolExceptionError,
    accept_protocol_missing,
    apply_protocol_exceptions,
    protocol_exception_path,
    protocol_exceptions,
)


def _project(temp_project, expected="T1w: 1"):
    rules = temp_project.root / "rules.yaml"
    rules.write_text(
        "version: 1\n"
        "default_task: rest\n"
        f"expected:\n  {expected}\n"
        "protocol:\n  sequences: {}\n"
        "rules: []\n",
        encoding="utf-8",
    )
    return replace(temp_project, rules_path=rules)


def _write_t1(project, run="01"):
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    path = anat / f"sub-902_ses-01_run-{run}_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)),
        str(path),
    )
    return path


def _missing_issue(project):
    summary = build_ingest_summary(project)
    return next(
        issue
        for issue in summary["issues"]
        if issue["code"] == "protocol_series_missing"
        and issue["subject"] == "sub-902"
        and issue["session"] == "ses-01"
        and issue["sequence"] == "T1w"
    )


def test_ra_accepts_historical_missing_sequence_without_changing_data(temp_project):
    project = _project(temp_project, "T1w: 2")
    path = _write_t1(project)
    before = path.read_bytes()
    issue = _missing_issue(project)

    result = accept_protocol_missing(
        project, issue, "第二次随访只采集了一个 T1w", "ra1", "ra"
    )
    assert path.read_bytes() == before
    assert list_jobs(project, limit=100) == []
    assert result["role"] == "ra"

    summary = build_ingest_summary(project)
    assert not any(
        issue["code"] == "protocol_series_missing"
        and issue["sequence"] == "T1w"
        for issue in summary["issues"]
    )
    history = summary["protocol_exceptions"]
    assert len(history) == 1
    assert history[0]["state"] == "accepted"
    assert history[0]["reason"] == "第二次随访只采集了一个 T1w"
    audit = (project.audit_dir / "protocol_exceptions.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    assert json.loads(audit[-1])["actor"] == "ra1"


def test_acceptance_is_sequence_specific(temp_project):
    project = _project(temp_project, "T1w: 2\n  dwi: 1")
    _write_t1(project)
    accept_protocol_missing(project, _missing_issue(project), "Only one T1w", "ra1", "ra")
    summary = build_ingest_summary(project)
    remaining = {
        issue["sequence"]
        for issue in summary["issues"]
        if issue["code"] == "protocol_series_missing"
    }
    assert "dwi" in remaining
    assert "T1w" not in remaining


def test_changed_expected_evidence_reopens_acceptance(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    accept_protocol_missing(project, _missing_issue(project), "Only one acquired", "ra1", "ra")

    project.rules_path.write_text(
        project.rules_path.read_text(encoding="utf-8").replace("T1w: 2", "T1w: 3"),
        encoding="utf-8",
    )
    summary = build_ingest_summary(project)
    reopened = _missing_issue(project)
    assert reopened["expected"] == 3
    assert summary["protocol_exceptions"][0]["state"] == "evidence_changed"


def test_stale_preview_is_rejected_before_writing(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = _missing_issue(project)
    _write_t1(project, run="02")

    with pytest.raises(ProtocolExceptionError, match="changed after the preview"):
        accept_protocol_missing(project, issue, "Outdated preview", "ra1", "ra")
    assert not protocol_exception_path(project).exists()


def test_reacceptance_backs_up_table_and_appends_audit(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = _missing_issue(project)
    accept_protocol_missing(project, issue, "First reason", "ra1", "ra")
    first = protocol_exception_path(project).read_bytes()
    second = accept_protocol_missing(project, issue, "Updated reason", "ra1", "ra")
    assert (Path(second["backup"]) / "protocol_exceptions.tsv").read_bytes() == first
    audit = (project.audit_dir / "protocol_exceptions.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    assert len(audit) == 2


def test_malformed_exception_table_fails_closed(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    path = protocol_exception_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("participant_id\tbad\nsub-902\tx\n", encoding="utf-8")
    with pytest.raises(ProtocolExceptionError, match="missing required columns"):
        build_ingest_summary(project)


def test_pending_finding_cannot_be_accepted(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = {
        **_missing_issue(project),
        "job_status": "review_ready",
        "related_statuses": ["review_ready"],
    }
    with pytest.raises(ProtocolExceptionError, match="committed/completed"):
        accept_protocol_missing(project, issue, "Not yet committed", "ra1", "ra")
    assert not protocol_exception_path(project).exists()


def test_invalid_target_actor_role_and_reason_are_rejected(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = _missing_issue(project)

    with pytest.raises(ProtocolExceptionError, match="Only a protocol_series_missing"):
        accept_protocol_missing(
            project, {**issue, "code": "protocol_series_extra"}, "Reason", "ra1", "ra"
        )
    with pytest.raises(ProtocolExceptionError, match="another project"):
        accept_protocol_missing(
            project, {**issue, "project_id": "other"}, "Reason", "ra1", "ra"
        )
    with pytest.raises(ProtocolExceptionError, match="reason"):
        accept_protocol_missing(project, issue, "", "ra1", "ra")
    with pytest.raises(ProtocolExceptionError, match="authenticated actor"):
        accept_protocol_missing(project, issue, "Reason", "", "ra")
    with pytest.raises(ProtocolExceptionError, match="analyst or admin role"):
        accept_protocol_missing(project, issue, "Reason", "user", "viewer")
    assert not protocol_exception_path(project).exists()


def test_missing_physical_bids_is_rejected(temp_project):
    project = _project(temp_project, "T1w: 2")
    path = _write_t1(project)
    issue = _missing_issue(project)
    session = path.parents[1]
    session.rename(session.with_name("ses-backup"))
    with pytest.raises(ProtocolExceptionError, match="physical BIDS"):
        accept_protocol_missing(project, issue, "No current BIDS", "ra1", "ra")


def test_short_and_duplicate_rows_fail_closed(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    path = protocol_exception_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\t".join(FIELDS) + "\nsub-902\tses-01\n", encoding="utf-8"
    )
    with pytest.raises(ProtocolExceptionError, match="Malformed"):
        protocol_exceptions(project)
    path.unlink()

    accept_protocol_missing(project, _missing_issue(project), "Reason", "ra1", "ra")
    text = path.read_text(encoding="utf-8")
    path.write_text(text + text.splitlines()[-1] + "\n", encoding="utf-8")
    with pytest.raises(ProtocolExceptionError, match="Duplicate"):
        protocol_exceptions(project)


def test_acceptance_deliberately_covers_identical_pending_duplicate(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = _missing_issue(project)
    accept_protocol_missing(project, issue, "Still genuinely missing", "ra1", "ra")
    pending = {**issue, "job_status": "review_ready"}
    filtered, history = apply_protocol_exceptions(project, [pending])
    assert filtered == []
    assert history[0]["state"] == "accepted"


def test_merged_pending_committed_issue_can_be_accepted(temp_project):
    project = _project(temp_project, "T1w: 2")
    _write_t1(project)
    issue = {
        **_missing_issue(project),
        "job_status": "review_ready",
        "related_statuses": ["committed", "review_ready"],
    }
    result = accept_protocol_missing(
        project, issue, "Committed BIDS still has one T1w", "ra1", "ra"
    )
    assert result["subject"] == "sub-902"
    assert result["observed"] == "1"
