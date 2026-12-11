"""High-risk identity, ledger, and commit safety regression tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.ingest.test_commit import _make_job
from tests.ingest.test_identity_cases import _dicom, _mixed_job, _project
from utils.bids_commit import CommitError, commit_job
from utils.identity_cases import (
    build_identity_cases,
    open_cases_for_job,
    record_case_decision,
    validate_review_note,
)
from utils.identity_history import history_path, load_identity_history
from utils.identity_ledger import append_decision, read_ledger, verify_ledger
from utils.ingest_jobs import create_job, update_job


def _warning_job(project):
    job, _ = _make_job(project)
    payload_path = job / "series.json"
    payload = json.loads(payload_path.read_text())
    payload["series"][0].update(
        {
            "identity_hash": "main-identity",
            "identity_hash_version": "2",
            "patient_name": "TEST PERSON",
        }
    )
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    (job / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (job / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "reason": "Verify the stored identity key.",
                "best_score": 1.2,
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    return job


def test_failed_and_cancelled_jobs_cannot_commit(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    for status in ("failed", "cancelled"):
        update_job(job, status=status)
        with pytest.raises(CommitError, match="review-ready ingest attempts"):
            commit_job(project, job, "sub-902", "ses-01", "ra1", is_admin=False)
    assert not (project.bids_dir / "sub-902" / "ses-01").exists()


def test_stored_key_mismatch_requires_admin(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert case["strong_conflict"] is True
    with pytest.raises(ValueError, match="administrator"):
        record_case_decision(
            project, case, "confirmed_same", "Overlay appears consistent", {"username": "ra1", "role": "ra"}
        )


def test_note_guard_covers_ids_dates_all_names_and_override_reason(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    from utils.identity_cases import _case_reference_names, record_identity_overrides

    for note in (
        "SYNTH-FOREIGN-900123 appears here",
        "1950-01-01 was the scanned date",
        "01/01/1950 was the scanned date",
        "Short ID SYNTH-MAIN-0902 should not be recorded",
        "SYNTHPATIENT ALPHA should not be recorded",
    ):
        with pytest.raises(ValueError):
            validate_review_note(note, job, extra_names=_case_reference_names([case]))

    with pytest.raises(ValueError):
        record_identity_overrides(
            project,
            {"job_id": job.name, "subject": "sub-902", "session": "ses-01"},
            [case],
            "admin1",
            "SYNTH-FOREIGN-900123 was included in the override reason",
        )
    assert read_ledger(project) == []


def test_torn_ledger_is_quarantined_and_append_continues(temp_project):
    project = _project(temp_project)
    append_decision(
        project,
        case_id="case-a",
        decision="confirmed_same",
        note="Reviewed the first valid event",
        actor="ra1",
        role="ra",
        evidence_sha="a" * 64,
        job_id="job-a",
        subject="sub-902",
        session="ses-01",
        issue_codes=["identity_name_mismatch"],
    )
    path = project.audit_dir / "identity_review.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"case_id":')
    append_decision(
        project,
        case_id="case-b",
        decision="confirmed_same",
        note="Reviewed the repaired ledger append",
        actor="ra1",
        role="ra",
        evidence_sha="b" * 64,
        job_id="job-b",
        subject="sub-902",
        session="ses-01",
    )
    append_decision(
        project,
        case_id="case-c",
        decision="confirmed_same",
        note="Reviewed another valid append",
        actor="ra1",
        role="ra",
        evidence_sha="c" * 64,
        job_id="job-c",
        subject="sub-902",
        session="ses-01",
    )
    events = read_ledger(project)
    assert len(events) == 3
    assert events[0]["issue_codes"] == ["identity_name_mismatch"]
    assert verify_ledger(project)
    assert list((project.audit_dir).glob("identity_review_torn_*.jsonl"))
    assert path.stat().st_mode & 0o777 == 0o600


def test_override_write_failure_rolls_back_all_artifacts(temp_project, monkeypatch):
    project = _project(temp_project)
    job = _warning_job(project)
    target = project.bids_dir / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"

    def fail_override(*args, **kwargs):
        raise RuntimeError("synthetic ledger failure")

    monkeypatch.setattr("utils.bids_commit.record_identity_overrides", fail_override)
    with pytest.raises(RuntimeError, match="synthetic ledger failure"):
        commit_job(
            project,
            job,
            "sub-902",
            "ses-01",
            "admin1",
            is_admin=True,
            identity_override_reason="Administrator reviewed the identity evidence",
        )
    assert not target.exists()
    assert not (job / "manifest.json").exists()
    assert not (project.identity_dir / "sub-902.json").exists()
    assert not (project.identity_dir / "sub-902_sessions.json").exists()
    assert open_cases_for_job(project, job.name)


def test_partial_override_events_require_matching_commit_manifest(temp_project, monkeypatch):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    real_append = append_decision
    calls = {"count": 0}

    def fail_second(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("second ledger write failed")
        return real_append(*args, **kwargs)

    monkeypatch.setattr("utils.bids_commit.assert_identity_gate", lambda *args, **kwargs: [case, case])
    monkeypatch.setattr("utils.identity_cases.append_decision", fail_second)
    with pytest.raises(RuntimeError, match="second ledger write failed"):
        commit_job(
            project,
            job,
            "sub-902",
            "ses-01",
            "admin1",
            is_admin=True,
            identity_override_reason="Administrator reviewed the identity evidence",
        )
    assert not (job / "manifest.json").exists()
    assert verify_ledger(project)
    current = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert current["status"] == "open"


def test_zero_target_commit_does_not_rewrite_identity(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    manifest = commit_job(
        project,
        job,
        "sub-902",
        "ses-01",
        "admin1",
        is_admin=True,
        identity_override_reason="Administrator reviewed the identity evidence",
    )
    assert manifest["targets"]
    registry = project.identity_dir / "sub-902.json"
    history = project.identity_dir / "sub-902_sessions.json"
    assert registry.exists() and history.exists()
    registry.unlink()
    history.unlink()
    second = commit_job(
        project,
        job,
        "sub-902",
        "ses-01",
        "admin1",
        is_admin=True,
        identity_override_reason="Administrator reviewed the identity evidence",
    )
    assert second["targets"]
    assert second["commit_id"] == manifest["commit_id"]
    assert second["committed_at"] == manifest["committed_at"]
    assert not registry.exists()
    assert not history.exists()


def test_backfill_excludes_set_aside_and_latest_committed_wins(temp_project, monkeypatch):
    from script import backfill_identity_history as backfill

    project = _project(temp_project)

    def committed_job(job_id, created, patient_id, patient_name, identity):
        job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
        update_job(job, status="committed", created_at=created, committed_at=created)
        (job / "series.json").write_text(
            json.dumps(
                {
                    "series": [
                        {
                            "series_uid": "included",
                            "series_number": 6,
                            "description": "t1_mprage",
                            "identity_hash": identity,
                            "identity_hash_version": "2",
                            "patient_name": patient_name,
                            "primary_output": {"nifti": str(job / "nifti" / "series-001" / "image.nii.gz")},
                            "mapping": {"action": "include", "suffix": "T1w"},
                        },
                        {
                            "series_uid": "excluded",
                            "series_number": 45,
                            "description": "ep2d_diff_acc6_1sh",
                            "identity_hash": "foreign",
                            "patient_name": "FOREIGN PERSON",
                            "primary_output": {"nifti": str(job / "nifti" / "series-002" / "image.nii.gz")},
                            "mapping": {"action": "exclude", "suffix": "dwi"},
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        _dicom(
            job / "dicoms" / "series-001" / "one.dcm",
            patient_id=patient_id,
            name=patient_name,
            birth="19500101",
            study_uid="study-main",
            series_number=6,
            acquisition="20250828151707.000000",
        )
        _dicom(
            job / "dicoms" / "series-002" / "one.dcm",
            patient_id="foreign-id",
            name="FOREIGN PERSON",
            birth="19500101",
            study_uid="study-other",
            series_number=45,
            acquisition="20250828151739.000000",
        )
        return job

    committed_job(
        "20260101-000000-old", "2026-01-01T00:00:00", "SYNTH-MAIN-0902", "OLD PERSON", "main-identity"
    )
    latest = committed_job(
        "20260201-000000-new", "2026-02-01T00:00:00", "SYNTH-MAIN-0902", "NEW PERSON", "main-identity"
    )
    archive = project.archive_dir / "sub-902" / "ses-01" / latest.name / "dicoms"
    archive.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(latest / "dicoms"), str(archive))
    monkeypatch.setattr("sys.argv", ["backfill_identity_history.py", "--project", "longevity", "--apply"])
    assert backfill.main() == 0
    history = load_identity_history(history_path(project.identity_dir, "sub-902"))
    record = history["sessions"]["ses-01"]
    assert record["patient_name"] == ["NEW PERSON"]
    assert record["identity_hash_version"] == ["2"]
    assert record["patient_name_hash"]
    assert record["birth_date_hash"]
    assert "FOREIGN PERSON" not in record.get("patient_name", [])
    assert "foreign" not in record["identity_hash"]


def test_backfill_ignores_zero_target_commit(temp_project, monkeypatch):
    from script import backfill_identity_history as backfill

    project = _project(temp_project)
    for job_id, created, identity, name, targets in (
        ("20260101-000000-old", "2026-01-01T00:00:00", "old-identity", "OLD PERSON", ["file.nii.gz"]),
        ("20260201-000000-new", "2026-02-01T00:00:00", "new-identity", "NEW PERSON", []),
    ):
        job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
        update_job(job, status="committed", created_at=created, committed_at=created)
        (job / "series.json").write_text(
            json.dumps({
                "series": [{
                    "identity_hash": identity,
                    "identity_hash_version": "2",
                    "patient_name": name,
                    "mapping": {"action": "include"},
                }]
            }),
            encoding="utf-8",
        )
        (job / "manifest.json").write_text(json.dumps({"targets": targets}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["backfill_identity_history.py", "--project", "longevity", "--apply"])
    assert backfill.main() == 0
    record = load_identity_history(history_path(project.identity_dir, "sub-902"))["sessions"]["ses-01"]
    assert record["patient_name"] == ["OLD PERSON"]


def test_backfill_refuses_divergent_committed_identities(temp_project, monkeypatch):
    from script import backfill_identity_history as backfill

    project = _project(temp_project)
    for job_id, created, identity in (
        ("20260101-000000-old", "2026-01-01T00:00:00", "old-identity"),
        ("20260201-000000-new", "2026-02-01T00:00:00", "new-identity"),
    ):
        job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
        update_job(job, status="committed", created_at=created, committed_at=created)
        (job / "series.json").write_text(
            json.dumps({"series": [{"identity_hash": identity, "mapping": {"action": "include"}}]}),
            encoding="utf-8",
        )
    monkeypatch.setattr("sys.argv", ["backfill_identity_history.py", "--project", "longevity", "--apply"])
    with pytest.raises(ValueError, match="divergent identities"):
        backfill.main()
    assert not (project.identity_dir / "sub-902_sessions.json").exists()


def test_older_attempt_requires_newer_cancellation(temp_project):
    project = _project(temp_project)
    older = _warning_job(project)
    newer = _warning_job(project)
    update_job(older, created_at="2026-02-01T00:00:00")
    update_job(newer, created_at="2026-03-01T00:00:00")
    with pytest.raises(CommitError, match="newer ingest attempt"):
        commit_job(
            project,
            older,
            "sub-902",
            "ses-01",
            "admin1",
            is_admin=True,
            identity_override_reason="Administrator reviewed the identity evidence",
        )
    update_job(newer, status="cancelled")
    manifest = commit_job(
        project,
        older,
        "sub-902",
        "ses-01",
        "admin1",
        is_admin=True,
        identity_override_reason="Administrator reviewed the identity evidence",
    )
    assert manifest["targets"]


def test_reassign_blocks_identity_until_rechecked_and_writes_audit(temp_project):
    from utils.subject_admin import reassign_job_subject

    project = _project(temp_project)
    job = _warning_job(project)
    result = reassign_job_subject(project, job, "sub-903", "ses-01", "ra1")
    assert result["changed"] is True
    identity = json.loads((job / "t1_identity.json").read_text())
    assert identity["status"] == "unavailable"
    assert (job / "identity_comparison.json").exists()
    audit = (project.audit_dir / "subject_admin.jsonl").read_text()
    assert '"actor": "ra1"' in audit
    with pytest.raises(CommitError):
        commit_job(project, job, "sub-903", "ses-01", "ra1", is_admin=False)


def test_worker_guards_reject_committed_status_changes(temp_project):
    from utils.ingest_jobs import JobError, start_worker

    project = _project(temp_project)
    job = _warning_job(project)
    update_job(job, status="committed")
    with pytest.raises(JobError):
        start_worker(job)
    with pytest.raises(JobError):
        update_job(job, expected_statuses={"created"}, status="review_ready")
    assert json.loads((job / "job.json").read_text())["status"] == "committed"


def test_ledger_redaction_rechains_and_strong_case_reopens(temp_project):
    from script.redact_identity_ledger import escalate_for_admin_review, redact_case_note

    project = _project(temp_project)
    first = append_decision(
        project,
        case_id="case-phi",
        decision="confirmed_same",
        note="SYNTH-FOREIGN-900123 must not remain in the ledger",
        actor="ra1",
        role="ra",
        evidence_sha="a" * 64,
        job_id="job-a",
        subject="sub-902",
        session="ses-01",
    )
    redact_case_note(project, "case-phi")
    events = read_ledger(project)
    assert "SYNTH-FOREIGN-900123" not in events[-1]["note"]
    assert events[-1]["actor"] == "system-remediation"
    assert verify_ledger(project)
    assert "SYNTH-FOREIGN-900123" in first["note"]
    backups = list((project.audit_dir).glob("identity_review_before_remediation_*.jsonl"))
    assert backups and "SYNTH-FOREIGN-900123" in backups[0].read_text()

    escalate_for_admin_review(project, "case-phi")
    assert read_ledger(project)[-1]["decision"] == "escalate"
    assert verify_ledger(project)


def test_excluded_series_do_not_supply_identity_names(temp_project):
    from utils.ingest_summary import _archive_included_series, _included_patient_names
    from utils.metadata_index import query_dicom_patient_names, scan_project_metadata

    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    record_case_decision(
        project,
        case,
        "set_aside",
        "Foreign series excluded after metadata review",
        {"username": "ra1", "role": "ra"},
    )
    payload = json.loads((job / "series.json").read_text())
    assert _included_patient_names(payload) == ["SYNTHPATIENT ALPHA"]
    scan_project_metadata(project, [job / "dicoms"], include_static=False)
    uids, directories = _archive_included_series(project, job.name)
    names = query_dicom_patient_names(
        project,
        job / "dicoms",
        include_series_uids=uids,
        include_series_dirs=directories,
    )
    assert names == ["SYNTHPATIENT ALPHA"]
