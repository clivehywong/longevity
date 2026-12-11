"""Categorized ingest dashboard aggregation tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import nibabel as nib
import numpy as np

from utils.ingest_jobs import cancel_job, create_job, update_job
from utils.ingest_sessions import list_session_inventory
from utils.ingest_summary import (
    _merge_duplicate_protocol_issues,
    _select_jobs,
    build_ingest_summary,
    inbox_patient_names,
    missing_dicom_sources,
)


def _project(temp_project):
    (temp_project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-902\n", encoding="utf-8"
    )
    rules = temp_project.root / "rules.yaml"
    rules.write_text(
        "version: 1\n"
        "default_task: rest\n"
        "expected:\n  T1w: 1\n"
        "protocol:\n  sequences: {}\n"
        "rules: []\n",
        encoding="utf-8",
    )
    return replace(
        temp_project,
        rules_path=rules,
        expected_sessions=("ses-01", "ses-02"),
    )


def test_pending_issues_and_missing_session(temp_project):
    project = _project(temp_project)
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "data_checks.json").write_text(
        json.dumps({"status": "fail", "subject_id_match": False}),
        encoding="utf-8",
    )
    (job / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_t1_warn",
                "best_score": 1.1,
                "reason": "Inspect the overlay.",
            }
        ),
        encoding="utf-8",
    )
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {"T1w": 1}, "extra": {}},
                "series": [],
            }
        ),
        encoding="utf-8",
    )

    summary = build_ingest_summary(project)
    assert {issue["project_id"] for issue in summary["issues"]} == {project.id}
    codes = {issue["code"] for issue in summary["issues"]}
    assert "identity_patient_id_mismatch" in codes
    assert "identity_t1_warn" in codes
    assert "protocol_series_missing" in codes
    assert "session_missing" in codes
    missing = [i for i in summary["issues"] if i["code"] == "session_missing"]
    assert [(i["subject"], i["session"]) for i in missing] == [("sub-902", "ses-02")]


def test_not_expected_session_is_not_missing(temp_project):
    project = _project(temp_project)
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-902\n", encoding="utf-8"
    )
    status = project.bids_dir.parent / "derivatives" / "qc" / "session_status.tsv"
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(
        "participant_id\tsession_id\tstatus\tnotes\n"
        "sub-902\tses-02\twithdrawn\tWithdrew after baseline\n",
        encoding="utf-8",
    )
    summary = build_ingest_summary(project)
    assert not any(
        issue["code"] == "session_missing"
        and issue["subject"] == "sub-902"
        and issue["session"] == "ses-02"
        for issue in summary["issues"]
    )
    row = next(
        row for row in summary["coverage"]
        if row["subject"] == "sub-902" and row["session"] == "ses-02"
    )
    assert row["status"] == "not_expected"


def test_committed_job_without_bids_is_integrity_discrepancy(temp_project):
    project = _project(temp_project)
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="committed")
    summary = build_ingest_summary(project)
    row = next(
        row for row in summary["coverage"]
        if row["subject"] == "sub-902" and row["session"] == "ses-01"
    )
    assert row["status"] == "missing_bids"
    assert not any(
        issue["code"] == "session_missing" and issue["session"] == "ses-01"
        for issue in summary["issues"]
    )
    discrepancy = next(
        issue for issue in summary["issues"]
        if issue["code"] == "committed_without_bids"
    )
    assert discrepancy["category"] == "integrity"
    assert discrepancy["severity"] == "fail"
    assert discrepancy["project_id"] == project.id
    assert discrepancy["job_id"] == job.name


def test_summary_uses_supplied_inventory_without_rebuilding(temp_project, monkeypatch):
    project = _project(temp_project)
    inventory = list_session_inventory(project, jobs=[])
    (project.bids_dir / "sub-902" / "ses-01").mkdir(parents=True)

    def fail_if_rebuilt(*args, **kwargs):
        raise AssertionError("summary rebuilt the supplied inventory snapshot")

    monkeypatch.setattr(
        "utils.ingest_sessions.list_session_inventory", fail_if_rebuilt
    )
    summary = build_ingest_summary(project, inventory=inventory)
    row = next(
        row for row in summary["coverage"]
        if row["subject"] == "sub-902" and row["session"] == "ses-01"
    )
    assert row["status"] == "missing"
    assert row["project_id"] == project.id
    assert summary["issues"]
    assert {issue["project_id"] for issue in summary["issues"]} == {project.id}


def test_cancelled_duplicate_does_not_reappear(temp_project):
    project = _project(temp_project)
    cancelled = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    (cancelled / "data_checks.json").write_text(
        json.dumps({"status": "fail", "subject_id_match": False}),
        encoding="utf-8",
    )
    cancel_job(cancelled)
    active = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(active, status="review_ready")
    (active / "data_checks.json").write_text(
        json.dumps({"status": "pass", "subject_id_match": True}), encoding="utf-8"
    )
    (active / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}}, "series": []}),
        encoding="utf-8",
    )
    summary = build_ingest_summary(project)
    assert not any(
        issue["code"] == "identity_patient_id_mismatch"
        for issue in summary["issues"]
    )


def test_legacy_committed_bids_session_is_protocol_checked(temp_project):
    project = _project(temp_project)
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    path = anat / "sub-902_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)), str(path)
    )
    summary = build_ingest_summary(project)
    protocol = [
        issue for issue in summary["issues"]
        if issue["subject"] == "sub-902" and issue["session"] == "ses-01"
        and issue["category"] == "protocol"
    ]
    assert protocol == []


def test_bids_protocol_cache_reuses_and_invalidates_results(temp_project, monkeypatch):
    import utils.ingest_summary as module

    project = _project(temp_project)
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    path = anat / "sub-902_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)), str(path)
    )
    original = module.evaluate_bids_protocol
    calls = []

    def counted(*args, **kwargs):
        calls.append((args[1], args[2]))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "evaluate_bids_protocol", counted)
    first = build_ingest_summary(project)
    second = build_ingest_summary(project)
    assert calls == [("sub-902", "ses-01")]
    assert second["issues"] == first["issues"]

    build_ingest_summary(project, refresh_protocol_cache=True)
    assert calls == [("sub-902", "ses-01"), ("sub-902", "ses-01")]

    sidecar = anat / "sub-902_ses-01_run-01_T1w.json"
    sidecar.write_text('{"RepetitionTime": 0.8}\n', encoding="utf-8")
    build_ingest_summary(project)
    assert len(calls) == 3

    project.rules_path.write_text(
        project.rules_path.read_text(encoding="utf-8").replace("T1w: 1", "T1w: 2"),
        encoding="utf-8",
    )
    changed_rules = build_ingest_summary(project)
    assert len(calls) == 4
    assert any(
        issue["code"] == "protocol_series_missing"
        and issue["expected"] == 2
        and issue["observed"] == 1
        for issue in changed_rules["issues"]
    )


def test_protocol_cache_failure_falls_back_to_current_bids(temp_project, monkeypatch):
    import utils.ingest_summary as module

    project = _project(temp_project)
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)),
        str(anat / "sub-902_ses-01_run-01_T1w.nii.gz"),
    )

    def fail_index(*args, **kwargs):
        raise RuntimeError("synthetic protocol cache failure")

    monkeypatch.setattr("utils.metadata_index.get_bids_protocol_cache", fail_index)
    summary = module.build_ingest_summary(project)
    assert not any(
        issue["category"] == "protocol" and issue["subject"] == "sub-902"
        for issue in summary["issues"]
    )


def test_name_providers_are_shared_across_summary_stages(temp_project, monkeypatch):
    import utils.ingest_summary as module

    project = _project(temp_project)
    calls = {"inbox": 0, "archive": 0}

    def inbox(_project):
        calls["inbox"] += 1
        return {}

    def archive(_project):
        calls["archive"] += 1
        return {}

    monkeypatch.setattr(module, "_inbox_patient_names", inbox)
    monkeypatch.setattr(module, "_archive_patient_names", archive)
    module.build_ingest_summary(project)
    assert calls == {"inbox": 1, "archive": 1}


def test_scanner_report_noise_is_not_an_imaging_failure(temp_project):
    project = _project(temp_project)
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "data_checks.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "instance_gaps": [
                    {
                        "series_number": 99,
                        "description": "PhoenixZIPReport",
                        "missing_instances": 2,
                        "missing_numbers": [2, 7],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_number": 99,
                        "description": "PhoenixZIPReport",
                        "conversion_error": "unsupported report",
                        "mapping": {"action": "exclude"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    summary = build_ingest_summary(project)
    assert not any(
        issue["code"] in ("integrity_instance_gap", "integrity_conversion_failed")
        for issue in summary["issues"]
    )


def _named_pending_job(project, session, patient_name):
    job = create_job(project, "sub-902", session, "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_number": 6,
                        "description": "t1_mprage",
                        "patient_name": patient_name,
                        "mapping": {"action": "exclude"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return job


def test_pending_sessions_with_different_names_are_flagged(temp_project):
    project = _project(temp_project)
    _named_pending_job(project, "ses-01", "SYNTHPATIENT ALPHA")
    _named_pending_job(project, "ses-02", "SYNTHPATIENT BETA")
    summary = build_ingest_summary(project)
    mismatches = [
        issue for issue in summary["issues"]
        if issue["code"] == "identity_name_mismatch"
    ]
    assert len(mismatches) == 1
    assert "ses-01" in mismatches[0]["message"]
    assert "ses-02" in mismatches[0]["message"]
    assert mismatches[0]["patient_names"]
    assert mismatches[0]["reference_patient_names"]


def test_name_punctuation_normalization_does_not_false_alarm(temp_project):
    project = _project(temp_project)
    _named_pending_job(project, "ses-01", "SYNTHPATIENT-ALPHA")
    _named_pending_job(project, "ses-02", "synthpatient alpha")
    summary = build_ingest_summary(project)
    assert not any(
        issue["code"] == "identity_name_mismatch" for issue in summary["issues"]
    )


def test_unavailable_name_comparison_is_not_silent_match(temp_project):
    project = _project(temp_project)
    _named_pending_job(project, "ses-01", "SYNTHPATIENT ALPHA")
    _named_pending_job(project, "ses-02", "")
    summary = build_ingest_summary(project)
    not_checked = [
        issue for issue in summary["issues"]
        if issue["code"] == "identity_name_not_checked"
    ]
    assert not_checked
    assert "Not checked, not a match" in not_checked[0]["message"]


def test_legacy_subject_without_session_folder_still_has_name(temp_project):
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian

    project = _project(temp_project)
    series_dir = project.dicom_dir / "sub-960" / "1006-t1_mprage"
    series_dir.mkdir(parents=True)
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("test", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = "SYNTHPATIENT GAMMA"
    ds.PatientID = "960"
    ds.StudyInstanceUID = "1.2.826.0.1.3680043.8.498.100"
    ds.SeriesInstanceUID = ds.StudyInstanceUID + ".6"
    ds.SOPInstanceUID = ds.SeriesInstanceUID + ".1"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
    ds.Modality = "MR"
    ds.save_as(str(series_dir / "one.dcm"), enforce_file_format=True)

    names = inbox_patient_names(project)
    assert names[("sub-960", "")] == ["SYNTHPATIENT GAMMA"]
    # No artificial empty session should become a cross-session comparison.
    summary = build_ingest_summary(project)
    assert all(issue["session"] for issue in summary["issues"])


def test_older_failed_duplicate_is_superseded_by_committed_job():
    jobs = [
        {"job_id": "new", "subject": "sub-939", "session": "ses-01", "status": "committed", "created_at": "2026-11-24T07:50:00"},
        {"job_id": "old-failed", "subject": "sub-939", "session": "ses-01", "status": "failed", "created_at": "2026-11-24T07:42:00"},
        {"job_id": "old-review", "subject": "sub-939", "session": "ses-01", "status": "review_ready", "created_at": "2026-11-24T07:40:00"},
    ]
    assert [job["job_id"] for job in _select_jobs(jobs)] == ["new"]


def test_older_pending_duplicate_is_superseded_by_commit_time():
    jobs = [
        {
            "job_id": "committed",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "committed",
            "created_at": "2026-11-24T07:40:00",
            "committed_at": "2026-11-24T08:00:00",
        },
        {
            "job_id": "older-partial",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "review_ready",
            "created_at": "2026-11-24T07:45:00",
        },
    ]
    assert [job["job_id"] for job in _select_jobs(jobs)] == ["committed"]


def test_newer_failed_reupload_remains_visible_beside_committed():
    jobs = [
        {"job_id": "committed", "subject": "sub-902", "session": "ses-01", "status": "committed", "created_at": "2026-11-24T07:50:00"},
        {"job_id": "failed-new", "subject": "sub-902", "session": "ses-01", "status": "failed", "created_at": "2026-11-24T08:10:00"},
    ]
    assert [job["job_id"] for job in _select_jobs(jobs)] == ["committed", "failed-new"]


def test_newer_pending_reupload_remains_visible_beside_committed():
    jobs = [
        {"job_id": "committed", "subject": "sub-902", "session": "ses-01", "status": "committed", "created_at": "2026-11-24T07:50:00"},
        {"job_id": "pending", "subject": "sub-902", "session": "ses-01", "status": "review_ready", "created_at": "2026-11-24T08:10:00"},
    ]
    assert [job["job_id"] for job in _select_jobs(jobs)] == ["committed", "pending"]


def test_missing_dicom_source_detection(temp_project):
    project = _project(temp_project)
    session = project.bids_dir / "sub-902" / "ses-01"
    session.mkdir(parents=True)
    assert missing_dicom_sources(project) == [
        {
            "Subject": "sub-902",
            "Session": "ses-01",
            "Status": "BIDS present; DICOM source not found",
        }
    ]
    inbox = project.dicom_dir / "sub-902" / "ses-01"
    inbox.mkdir(parents=True)
    (inbox / "one.dcm").write_bytes(b"DICOM")
    assert missing_dicom_sources(project) == []


def test_pending_and_committed_protocol_duplicates_are_merged():
    issues = [
        {
            "category": "protocol", "code": "protocol_series_extra",
            "subject": "sub-963", "session": "ses-02", "sequence": "T1w",
            "expected": 2, "observed": 3, "job_status": "committed",
            "message": "T1w: expected 2 series, found 3.",
        },
        {
            "category": "protocol", "code": "protocol_series_extra",
            "subject": "sub-963", "session": "ses-02", "sequence": "T1w",
            "expected": 2, "observed": 3, "job_status": "review_ready",
            "message": "T1w: expected 2 series, found 3.",
        },
    ]
    merged = _merge_duplicate_protocol_issues(issues)
    assert len(merged) == 1
    assert merged[0]["job_status"] == "review_ready"
    assert merged[0]["related_statuses"] == ["committed", "review_ready"]


def test_stored_key_case_inherits_inbox_reference_name(temp_project):
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian

    project = _project(temp_project)
    _named_pending_job(project, "ses-02", "CURRENT NAME")
    reference_dir = project.dicom_dir / "sub-902" / "ses-01" / "series-001"
    reference_dir.mkdir(parents=True)
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("ref", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = "REFERENCE NAME"
    ds.PatientID = "902"
    ds.StudyInstanceUID = "1.2.826.0.1.3680043.8.498.1"
    ds.SeriesInstanceUID = ds.StudyInstanceUID + ".6"
    ds.SOPInstanceUID = ds.SeriesInstanceUID + ".1"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
    ds.Modality = "MR"
    ds.save_as(str(reference_dir / "one.dcm"), enforce_file_format=True)

    job = next(
        path for path in (project.ingest_dir / "jobs").glob("*")
        if json.load(open(path / "job.json"))["session"] == "ses-02"
    )
    (job / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "best_score": 1.2,
                "reason": "DICOM identity key differs.",
            }
        ),
        encoding="utf-8",
    )
    summary = build_ingest_summary(project)
    issue = next(
        issue for issue in summary["issues"]
        if issue["code"] == "identity_stored_key_mismatch"
    )
    assert issue["reference_patient_names"]["ses-01"] == ["REFERENCE NAME"]


def test_name_mismatch_message_uses_sessions_not_identifiers(temp_project):
    project = _project(temp_project)
    _named_pending_job(project, "ses-01", "SYNTHPATIENT ALPHA")
    _named_pending_job(project, "ses-02", "SYNTHPATIENT BETA")
    summary = build_ingest_summary(project)
    issue = next(
        issue for issue in summary["issues"]
        if issue["code"] == "identity_name_mismatch"
    )
    assert "PatientName differs between ses-01 and ses-02" in issue["message"]
    assert "SYNTHPATIENT" not in issue["message"]
    # Names are intentionally available in separate authorized-UI fields.
    assert issue["patient_names"] == ["SYNTHPATIENT ALPHA"]
    assert issue["reference_patient_names"]["ses-02"] == ["SYNTHPATIENT BETA"]
