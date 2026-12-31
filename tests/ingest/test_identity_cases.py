"""Identity case derivation, decisions, evidence drift, and commit gating."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import nibabel as nib
import numpy as np
import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from utils.bids_commit import CommitError, commit_job
from utils.identity_cases import (
    assert_identity_gate,
    build_identity_cases,
    filter_unresolved_issues,
    open_cases_for_job,
    record_case_decision,
    record_identity_overrides,
)
from utils.identity_ledger import append_decision, read_ledger, verify_ledger
from utils.identity_timeline import timeline_for_job
from utils.ingest_jobs import create_job, load_job, update_job
from utils.ingest_summary import build_ingest_summary
from utils.session_keys import SessionKey


def _project(temp_project):
    rules = temp_project.root / "rules.yaml"
    rules.write_text(
        "version: 1\ndefault_task: rest\nexpected:\n  T1w: 1\n"
        "protocol:\n  sequences: {}\nrules: []\n",
        encoding="utf-8",
    )
    return replace(temp_project, rules_path=rules)


def _dicom(path, *, patient_id, name, birth, study_uid, series_number, acquisition):
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientID = patient_id
    ds.PatientName = name
    ds.PatientBirthDate = birth
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = study_uid + f".{series_number}"
    ds.SOPInstanceUID = study_uid + f".{series_number}.1"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
    ds.Modality = "MR"
    ds.SeriesNumber = series_number
    ds.SeriesDescription = "t1_mprage" if series_number == 6 else "ep2d_diff_acc6_1sh"
    ds.InstanceNumber = 1
    ds.StudyDate = "20250828"
    ds.StudyTime = "143954.8"
    ds.AcquisitionDateTime = acquisition
    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)


def _mixed_job(project):
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    entries = []
    for index, (series_number, identity, patient_id, name, suffix) in enumerate(
        [
            (6, "identity-main", "SYNTH-MAIN-0902", "SYNTHPATIENT ALPHA", "T1w"),
            (45, "identity-other", "SYNTH-FOREIGN-900123", "SYNTHPATIENT OMEGA", "dwi"),
        ],
        1,
    ):
        nifti = job / "nifti" / f"series-{index:03d}" / "image.nii.gz"
        nifti.parent.mkdir(parents=True, exist_ok=True)
        nib.save(nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)), str(nifti))
        sidecar = nifti.with_suffix("").with_suffix(".json")
        sidecar.write_text("{}", encoding="utf-8")
        _dicom(
            job / "dicoms" / f"series-{index:03d}" / "one.dcm",
            patient_id=patient_id,
            name=name,
            birth="19500101",
            study_uid="study-main" if index == 1 else "study-other",
            series_number=series_number,
            acquisition=(
                "20250828151707.000000" if index == 1 else "20250828151739.000000"
            ),
        )
        entries.append(
            {
                "series_uid": f"series-{index}",
                "series_number": series_number,
                "description": "t1_mprage" if index == 1 else "ep2d_diff_acc6_1sh",
                "dicom_count": 1,
                "identity_hash": identity,
                "patient_name": name,
                "primary_output": {"nifti": str(nifti), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "label": suffix,
                    "suffix": suffix,
                    "target_path": (
                        f"sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w"
                        if index == 1
                        else "sub-902/ses-01/dwi/sub-902_ses-01_run-01_dwi"
                    ),
                },
            }
        )
    payload = {
        "mapping_summary": {"missing": {}, "extra": {}},
        "series": entries,
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    (job / "data_checks.json").write_text(
        json.dumps(
            {
                "status": "fail",
                "patient_identity_count": 2,
                "subject_id_match": False,
                "study_uid_count": 2,
            }
        ),
        encoding="utf-8",
    )
    (job / "t1_identity.json").write_text(
        json.dumps({"status": "not_applicable", "pairs": []}), encoding="utf-8"
    )
    return job


def test_session_key_does_not_rekey_identity_case(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(
        case for case in build_identity_cases(project)
        if case["job_id"] == job.name
        and "identity_mixed_patients" in case["issue_codes"]
    )
    expected = hashlib.sha256(
        f"{project.id}|{job.name}|identity_mixed_patients".encode("utf-8")
    ).hexdigest()[:16]
    assert case["case_id"] == expected
    assert case["project_id"] == project.id
    assert case["session_key"] == SessionKey(project.id, "sub-902", "ses-01")


def test_set_aside_refreshes_checks_and_allows_ra_commit(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    with pytest.raises(CommitError):
        commit_job(project, job, "sub-902", "ses-01", "ra1", is_admin=False)

    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert len(case["candidates"]) == 1
    record_case_decision(
        project, case, "set_aside", "Foreign DWI series excluded after review", {"username": "ra1", "role": "ra"}
    )
    checks = json.loads((job / "data_checks.json").read_text())
    assert checks["status"] == "pass"
    assert not open_cases_for_job(project, job.name)

    manifest = commit_job(project, job, "sub-902", "ses-01", "ra1", is_admin=False)
    assert len(manifest["targets"]) == 1
    assert manifest["identity_override_cases"] == []

    registry = json.loads(
        (project.identity_dir / "sub-902.json").read_text(encoding="utf-8")
    )
    history = json.loads(
        (project.identity_dir / "sub-902_sessions.json").read_text(encoding="utf-8")
    )
    assert registry["sub-902"] == checks["identity_hashes"][0]
    session = history["sessions"]["ses-01"]
    assert session["identity_hash"] == checks["identity_hashes"]
    assert session["patient_name"] == ["SYNTHPATIENT ALPHA"]
    assert "SYNTHPATIENT OMEGA" not in json.dumps(history)
    assert "SYNTH-FOREIGN-900123" not in json.dumps(history)


def test_set_aside_case_remains_in_resolved_history(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(
        case for case in build_identity_cases(project)
        if case["job_id"] == job.name
        and "identity_mixed_patients" in case["issue_codes"]
    )
    record_case_decision(
        project,
        case,
        "set_aside",
        "Foreign series set aside after review",
        {"username": "ra1", "role": "ra"},
    )
    historical = next(
        case for case in build_identity_cases(project)
        if case["case_id"] == case["case_id"]
    )
    assert historical["status"] == "resolved_set_aside"
    assert historical["decision"]["decision"] == "set_aside"
    assert historical["session_key"] == case["session_key"]
    assert not open_cases_for_job(project, job.name)


def test_stale_reinclude_is_blocked_and_admin_override_is_audited(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    record_case_decision(
        project, case, "set_aside", "Foreign series set aside for review", {"username": "ra1", "role": "ra"}
    )

    payload_path = job / "series.json"
    payload = json.loads(payload_path.read_text())
    payload["series"][1]["mapping"]["action"] = "include"  # stale Review & Commit save
    payload_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(CommitError, match="evidence has changed"):
        assert_identity_gate(project, job.name, actor="ra1", is_admin=False)
    override_cases = assert_identity_gate(
        project,
        job.name,
        actor="admin1",
        is_admin=True,
        override_reason="Reviewed the re-inclusion manually",
    )
    assert [item["case_id"] for item in override_cases] == [case["case_id"]]
    current_job = load_job(job)
    current_job["_job_dir"] = str(job)
    overridden = record_identity_overrides(
        project,
        current_job,
        override_cases,
        "admin1",
        "Reviewed the re-inclusion manually",
    )
    assert overridden == [case["case_id"]]
    events = read_ledger(project)
    assert events[-1]["actor"] == "admin1"
    assert events[-1]["decision"] == "confirmed_same"
    assert verify_ledger(project)


def test_escalate_remains_unresolved_and_strong_confirmation_needs_admin(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    with pytest.raises(ValueError, match="administrator"):
        record_case_decision(project, case, "confirmed_same", "Looks similar", {"username": "ra1", "role": "ra"})
    record_case_decision(project, case, "escalate", "Need coordinator confirmation", {"username": "ra1", "role": "ra"})
    assert open_cases_for_job(project, job.name)
    with pytest.raises(CommitError):
        assert_identity_gate(project, job.name, actor="ra1", is_admin=False)


def test_timeline_reports_continuous_gap(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    payload = json.loads((job / "series.json").read_text())
    result = timeline_for_job(job, payload)
    assert result["summary"]["largest_gap_seconds"] == 32.0
    assert result["summary"]["series_count"] == 2
    assert result["summary"]["patient_names"] == [
        "SYNTHPATIENT ALPHA",
        "SYNTHPATIENT OMEGA",
    ]


def test_failed_admin_override_does_not_unlock_job(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    target = (
        project.bids_dir
        / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"existing data")
    with pytest.raises(CommitError):
        commit_job(
            project,
            job,
            "sub-902",
            "ses-01",
            "admin1",
            is_admin=True,
            identity_override_reason="Admin reviewed the mixed identity case",
        )
    assert read_ledger(project) == []
    with pytest.raises(CommitError):
        assert_identity_gate(project, job.name, actor="ra1", is_admin=False)


def test_older_live_sibling_is_gated_independently(temp_project):
    project = _project(temp_project)
    older = _mixed_job(project)
    newer = _mixed_job(project)
    assert open_cases_for_job(project, older.name)
    assert open_cases_for_job(project, newer.name)
    older_case = next(case for case in build_identity_cases(project, older.name) if case["job_id"] == older.name)
    newer_case = next(case for case in build_identity_cases(project, newer.name) if case["job_id"] == newer.name)
    assert older_case["case_id"] != newer_case["case_id"]


def test_older_open_reupload_survives_newer_resolved_attempt(temp_project):
    """A resolved newest attempt must not hide another current open attempt."""

    from utils.identity_cases import select_identity_case

    project = _project(temp_project)
    committed = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(
        committed,
        status="committed",
        created_at="2026-01-01T00:00:00",
        committed_at="2026-01-01T01:00:00",
    )

    def active_job(created_at):
        job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
        update_job(job, status="review_ready", created_at=created_at)
        (job / "series.json").write_text(
            json.dumps({"series": [], "mapping_summary": {"missing": {}, "extra": {}}}),
            encoding="utf-8",
        )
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

    older = active_job("2026-02-01T00:00:00")
    newer = active_job("2026-03-01T00:00:00")
    superseded = active_job("2025-12-01T00:00:00")
    newer_case = next(
        case
        for case in build_identity_cases(project, job_id=newer.name)
        if case["job_id"] == newer.name
    )
    record_case_decision(
        project,
        newer_case,
        "confirmed_same",
        "Reviewed the newer attempt against the study record",
        {"username": "admin1", "role": "admin"},
    )

    cases = build_identity_cases(project)
    older_case = next(
        case for case in cases if case.get("job_id") == older.name
    )
    newer_current = next(
        case for case in cases if case.get("job_id") == newer.name
    )
    assert older_case["status"] == "open"
    assert newer_current["status"] == "resolved_same"
    assert older_case["case_id"] != newer_current["case_id"]
    selected = select_identity_case(
        project,
        cases,
        SessionKey(project.id, "sub-902", "ses-01"),
        job_id=older.name,
    )
    assert selected["case_id"] == older_case["case_id"]
    assert open_cases_for_job(project, older.name)
    assert not open_cases_for_job(project, newer.name)
    assert not any(case.get("job_id") == superseded.name for case in cases)


def test_cancelled_attempt_decision_stays_in_ledger_but_not_case_queue(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    record_case_decision(
        project,
        case,
        "confirmed_same",
        "Reviewed identity evidence before replacement",
        {"username": "admin1", "role": "admin"},
    )

    from utils.ingest_jobs import cancel_job

    cancel_job(job)

    assert not any(
        item.get("job_id") == job.name for item in build_identity_cases(project)
    )
    assert any(
        event.get("job_id") == job.name and event.get("decision") == "confirmed_same"
        for event in read_ledger(project)
    )


def test_cancelled_override_with_missing_manifest_does_not_reopen(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    append_decision(
        project,
        case_id=case["case_id"],
        decision="confirmed_same",
        note="Reviewed identity override before replacement",
        actor="admin1",
        role="admin",
        evidence_sha=case["evidence_sha"],
        job_id=job.name,
        subject="sub-902",
        session="ses-01",
        issue_codes=list(case["issue_codes"]),
        commit_manifest=str(job / "commit" / "manifest.json"),
        commit_id="synthetic-commit",
    )

    from utils.ingest_jobs import cancel_job

    cancel_job(job)

    assert not any(
        item.get("job_id") == job.name for item in build_identity_cases(project)
    )
    assert verify_ledger(project)


def test_precommit_superseded_attempt_decision_does_not_reappear(temp_project):
    project = _project(temp_project)
    committed = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(
        committed,
        status="committed",
        created_at="2026-02-01T00:00:00",
        committed_at="2026-02-01T01:00:00",
    )
    superseded = _mixed_job(project)
    update_job(superseded, created_at="2026-01-01T00:00:00")
    case = next(
        case
        for case in build_identity_cases(project, job_id=superseded.name)
        if case["job_id"] == superseded.name
    )
    record_case_decision(
        project,
        case,
        "confirmed_same",
        "Reviewed identity evidence before replacement",
        {"username": "admin1", "role": "admin"},
    )

    assert not any(
        item.get("job_id") == superseded.name for item in build_identity_cases(project)
    )
    assert any(event.get("job_id") == superseded.name for event in read_ledger(project))


def test_exact_attempt_name_comparison_uses_current_attempt(temp_project):
    from utils.identity_history import (
        hash_patient_name,
        history_path,
        record_committed_identity,
    )
    from utils.ingest_jobs import list_jobs
    from utils.ingest_summary import _identity_name_context

    project = _project(temp_project)
    committed = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(
        committed,
        status="committed",
        created_at="2026-01-01T00:00:00",
        committed_at="2026-01-01T01:00:00",
    )
    record_committed_identity(
        history_path(project.identity_dir, "sub-902"),
        "sub-902",
        "ses-02",
        {
            "identity_hash": ["same-identity"],
            "identity_hash_version": ["2"],
            "patient_name_hash": [hash_patient_name("REFERENCE NAME")],
            "patient_name": ["REFERENCE NAME"],
        },
    )

    def named_attempt(created_at, patient_name):
        job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
        update_job(job, status="review_ready", created_at=created_at)
        (job / "series.json").write_text(
            json.dumps(
                {
                    "mapping_summary": {"missing": {}, "extra": {}},
                    "series": [
                        {
                            "series_uid": f"uid-{patient_name}",
                            "series_number": 6,
                            "description": "t1_mprage",
                            "patient_name": patient_name,
                            "patient_name_hash": hash_patient_name(patient_name),
                            "identity_hash": "same-identity",
                            "identity_hash_version": "2",
                            "primary_output": {
                                "info": {"shape": [2, 2, 2], "zooms": [1, 1, 1], "volumes": 1},
                                "sidecar": {},
                            },
                            "mapping": {
                                "action": "include",
                                "label": "T1w",
                                "suffix": "T1w",
                                "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (job / "data_checks.json").write_text(
            json.dumps({"status": "pass"}), encoding="utf-8"
        )
        (job / "t1_identity.json").write_text(
            json.dumps({"status": "not_applicable", "pairs": []}), encoding="utf-8"
        )
        return job

    older = named_attempt("2026-02-01T00:00:00", "OLD REUPLOAD")
    newer = named_attempt("2026-03-01T00:00:00", "NEW REUPLOAD")
    context = _identity_name_context(project, list_jobs(project, limit=100000))
    assert context[0][("sub-902", "ses-01")] == ["NEW REUPLOAD"]

    exact = build_ingest_summary(
        project,
        job_id=older.name,
        identity_only=True,
        identity_context=context,
    )
    issue = next(
        issue
        for issue in exact["issues"]
        if issue["code"] == "identity_name_mismatch"
        and issue.get("job_id") == older.name
    )
    assert issue["patient_names"] == ["OLD REUPLOAD"]
    assert issue["reference_patient_names"]["ses-02"] == ["REFERENCE NAME"]


def test_commit_target_history_update_does_not_reopen_identity_evidence(temp_project):
    from utils.identity_cases import _job_evidence_sha
    from utils.identity_history import (
        hash_patient_name,
        history_path,
        record_committed_identity,
    )

    project = _project(temp_project)
    job = _mixed_job(project)
    job_record = {**load_job(job), "_job_dir": str(job)}
    before = _job_evidence_sha(project, job_record, [])
    record_committed_identity(
        history_path(project.identity_dir, "sub-902"),
        "sub-902",
        "ses-01",
        {
            "identity_hash": ["identity-main"],
            "identity_hash_version": ["2"],
            "patient_name_hash": [hash_patient_name("SYNTHPATIENT ALPHA")],
            "patient_name": ["SYNTHPATIENT ALPHA"],
        },
    )
    assert _job_evidence_sha(project, job_record, []) == before

    record_committed_identity(
        history_path(project.identity_dir, "sub-902"),
        "sub-902",
        "ses-02",
        {
            "identity_hash": ["identity-main"],
            "identity_hash_version": ["2"],
            "patient_name_hash": [hash_patient_name("REFERENCE NAME")],
            "patient_name": ["REFERENCE NAME"],
        },
    )
    assert _job_evidence_sha(project, job_record, []) != before


def test_no_subject_anchor_disables_automatic_set_aside(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    _dicom(
        job / "dicoms" / "series-001" / "one.dcm",
        patient_id="999",
        name="SYNTHPATIENT ALPHA",
        birth="19500101",
        study_uid="study-main",
        series_number=6,
        acquisition="20250828151707.000000",
    )
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert case["candidates"] == []
    assert case["identity_anchor"] == "No reliable subject identity anchor"


def test_stale_set_aside_is_rejected_without_writing_ledger(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    payload_path = job / "series.json"
    payload = json.loads(payload_path.read_text())
    payload["series"][1]["mapping"]["target_path"] = (
        "sub-902/ses-01/dwi/sub-902_ses-01_run-99_dwi"
    )
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="Evidence changed"):
        record_case_decision(
            project,
            case,
            "set_aside",
            "Attempt to exclude using stale evidence",
            {"username": "ra1", "role": "ra"},
        )
    assert read_ledger(project) == []


def test_missing_job_record_fails_closed(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    (job / "job.json").unlink()
    with pytest.raises(CommitError, match="Cannot resolve ingest job"):
        assert_identity_gate(project, job.name, actor="ra1", is_admin=False)


def test_audit_note_rejects_raw_identifiers(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    with pytest.raises(ValueError, match="Do not enter"):
        record_case_decision(
            project,
            case,
            "set_aside",
            "Patient SYNTH-FOREIGN-900123 was entered in the note",
            {"username": "ra1", "role": "ra"},
        )


def test_ledger_tolerates_torn_final_line(temp_project):
    append_decision(
        temp_project,
        case_id="case-a",
        decision="escalate",
        note="Need another reviewer",
        actor="ra1",
        role="ra",
        evidence_sha="abc",
    )
    path = temp_project.audit_dir / "identity_review.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"incomplete":')
    assert len(read_ledger(temp_project)) == 1
    assert verify_ledger(temp_project)


def test_resolved_issue_is_hidden_from_current_findings(temp_project):
    project = _project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    code = case["issue_codes"][0]
    summary = build_ingest_summary(project)
    assert any(issue["code"] == code for issue in summary["issues"])

    case_id = case["case_id"]
    append_decision(
        project,
        case_id=case_id,
        decision="confirmed_same",
        note="Reviewed identity evidence",
        actor="admin",
        role="admin",
        evidence_sha=case["evidence_sha"],
        job_id=job.name,
        subject="sub-902",
        session="ses-01",
    )
    summary = build_ingest_summary(project)
    filtered = filter_unresolved_issues(project, summary["issues"], summary=summary)
    assert all(issue["code"] != code for issue in filtered)
    resolved = next(
        case for case in build_identity_cases(project)
        if case["case_id"] == case_id
    )
    assert resolved["status"] == "resolved_same"


def test_required_identity_cases_scopes_to_target_subject(temp_project, monkeypatch):
    import pydicom

    from utils import ingest_summary as isum
    from utils.identity_cases import required_identity_cases
    from utils.identity_history import (
        hash_patient_name,
        history_path,
        record_committed_identity,
    )

    project = _project(temp_project)
    job_902 = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job_902, status="review_ready")
    (job_902 / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_uid": "uid-902-1",
                        "series_number": 6,
                        "description": "t1_mprage",
                        "patient_name": "SYNTHPATIENT ALPHA",
                        "patient_name_hash": hash_patient_name("SYNTHPATIENT ALPHA"),
                        "identity_hash": "hash-902",
                        "identity_hash_version": "2",
                        "mapping": {
                            "action": "include",
                            "label": "T1w",
                            "suffix": "T1w",
                            "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (job_902 / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (job_902 / "t1_identity.json").write_text(
        json.dumps({"status": "not_applicable", "pairs": []}), encoding="utf-8"
    )
    record_committed_identity(
        history_path(project.identity_dir, "sub-902"),
        "sub-902",
        "ses-02",
        {
            "identity_hash": ["hash-902"],
            "identity_hash_version": ["2"],
            "patient_name_hash": [hash_patient_name("SYNTHPATIENT BETA")],
            "patient_name": ["SYNTHPATIENT BETA"],
        },
    )

    # Create another subject with inbox, archive, and job DICOMs that must not be read.
    _dicom(
        project.dicom_dir / "sub-903" / "ses-01" / "series-001" / "one.dcm",
        patient_id="SYNTH-903",
        name="SYNTHPATIENT GAMMA",
        birth="19500101",
        study_uid="study-903",
        series_number=6,
        acquisition="20250828151707.000000",
    )
    _dicom(
        project.archive_dir / "sub-903" / "ses-01" / "job-903" / "dicoms" / "series-001" / "one.dcm",
        patient_id="SYNTH-903",
        name="SYNTHPATIENT GAMMA",
        birth="19500101",
        study_uid="study-903",
        series_number=6,
        acquisition="20250828151707.000000",
    )
    job_903 = create_job(project, "sub-903", "ses-01", "tester", "inbox")
    update_job(job_903, status="review_ready")
    (job_903 / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_uid": "uid-903-1",
                        "series_number": 6,
                        "description": "t1_mprage",
                        "patient_name": "SYNTHPATIENT GAMMA",
                        "identity_hash": "hash-903",
                        "mapping": {"action": "include", "suffix": "T1w"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (job_903 / "data_checks.json").write_text(
        json.dumps({"status": "fail", "subject_id_match": False}), encoding="utf-8"
    )

    def _forbid(*args, **kwargs):
        raise AssertionError("full-project scan must not run for single-job identity check")

    monkeypatch.setattr(isum, "_evaluate_bids_protocol_cached", _forbid)
    monkeypatch.setattr(isum, "missing_dicom_sources", _forbid)

    seen_subjects: dict[str, list[object]] = {"inbox": [], "archive": [], "history": []}
    real_inbox = isum._inbox_patient_names
    real_archive = isum._archive_patient_names
    real_history = isum._history_patient_names
    real_dcmread = pydicom.dcmread

    def _spy_inbox(proj, subject=None):
        seen_subjects["inbox"].append(subject)
        return real_inbox(proj, subject=subject)

    def _spy_archive(proj, subject=None):
        seen_subjects["archive"].append(subject)
        return real_archive(proj, subject=subject)

    def _spy_history(proj, subject=None):
        seen_subjects["history"].append(subject)
        return real_history(proj, subject=subject)

    def _spy_dcmread(path, *args, **kwargs):
        assert "sub-903" not in str(path), f"unexpected read for other subject: {path}"
        return real_dcmread(path, *args, **kwargs)

    monkeypatch.setattr(isum, "_inbox_patient_names", _spy_inbox)
    monkeypatch.setattr(isum, "_archive_patient_names", _spy_archive)
    monkeypatch.setattr(isum, "_history_patient_names", _spy_history)
    monkeypatch.setattr(pydicom, "dcmread", _spy_dcmread)

    required = required_identity_cases(project, job_902.name)
    assert any("identity_name_mismatch" in case.get("issue_codes", []) for case in required)
    assert seen_subjects["inbox"] == ["sub-902"]
    assert seen_subjects["archive"] == ["sub-902"]
    assert seen_subjects["history"] == ["sub-902"]

    # Unscoped build_identity_cases detects both subjects while skipping protocol/coverage.
    monkeypatch.setattr(pydicom, "dcmread", real_dcmread)
    all_cases = build_identity_cases(project)
    assert {case["subject"] for case in all_cases} >= {"sub-902", "sub-903"}

    # Missing job_id under identity_only skips full scans and name context cleanly.
    monkeypatch.setattr(isum, "_identity_name_context", _forbid)
    missing_summary = build_ingest_summary(
        project, job_id="missing-job-id", identity_only=True
    )
    assert missing_summary["issues"] == []


def test_vanished_escalated_or_confirmed_case_does_not_create_phantom_blocker(temp_project):
    from utils.identity_cases import required_identity_cases

    project = _project(temp_project)
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_uid": "uid-902-clean",
                        "series_number": 6,
                        "description": "t1_mprage",
                        "identity_hash": "hash-902",
                        "identity_hash_version": "2",
                        "mapping": {
                            "action": "include",
                            "label": "T1w",
                            "suffix": "T1w",
                            "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (job / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (job / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "reason": "Verify the stored identity key.",
                "best_score": 1.25,
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    (job / "identity_comparison.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "issues": [
                    {
                        "code": "identity_dicom_key_mismatch",
                        "severity": "warn",
                        "message": "DICOM key differs from ses-02.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    cases = [
        case for case in build_identity_cases(project, job_id=job.name)
        if case["job_id"] == job.name
    ]
    dicom_case = next(
        case for case in cases if "identity_dicom_key_mismatch" in case["issue_codes"]
    )
    stored_case = next(
        case for case in cases if "identity_stored_key_mismatch" in case["issue_codes"]
    )
    record_case_decision(
        project,
        dicom_case,
        "escalate",
        "Escalated before upstream reference refresh",
        {"username": "ra1", "role": "ra"},
    )
    record_case_decision(
        project,
        stored_case,
        "confirmed_same",
        "Confirmed stored key mismatch before update",
        {"username": "admin1", "role": "admin"},
    )

    # Underlying issues are legitimately resolved and evidence_sha changes.
    (job / "identity_comparison.json").write_text(
        json.dumps({"status": "pass", "issues": []}), encoding="utf-8"
    )
    (job / "t1_identity.json").write_text(
        json.dumps({"status": "pass", "code": "", "best_score": 1.25, "pairs": []}),
        encoding="utf-8",
    )
    assert required_identity_cases(project, job.name) == []
    assert assert_identity_gate(project, job.name, actor="ra1", is_admin=False) == []

    # Drift after set_aside must remain blocked.
    mixed = _mixed_job(project)
    mixed_case = next(
        case for case in build_identity_cases(project) if case["job_id"] == mixed.name
    )
    record_case_decision(
        project,
        mixed_case,
        "set_aside",
        "Foreign series set aside for review",
        {"username": "ra1", "role": "ra"},
    )
    payload_path = mixed / "series.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    payload["series"][1]["mapping"]["action"] = "include"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    assert required_identity_cases(project, mixed.name)
    with pytest.raises(CommitError, match="evidence has changed"):
        assert_identity_gate(project, mixed.name, actor="ra1", is_admin=False)


def test_identity_confirm_ra_still_cannot_bypass_unresolved_case_gate(temp_project):
    """Only administrators may override unresolved identity cases in commit_job."""

    from tests.ingest.test_commit import _make_job
    from utils.auth import create_user, set_permissions
    from utils.identity_cases import required_identity_cases
    from utils.projects import auth_settings

    project = _project(temp_project)
    auth = auth_settings()
    create_user(auth, "ra1", "gate-password-1", role="ra", projects=[project.id])
    set_permissions(auth, "ra1", ["identity_confirm"])
    job = _mixed_job(project)
    assert required_identity_cases(project, job.name)
    with pytest.raises(CommitError, match="identity case"):
        assert_identity_gate(
            project,
            job.name,
            actor="ra1",
            is_admin=False,
            override_reason="Attempted non-admin unresolved-case bypass.",
        )
    # Single-identity job with a failing DICOM PatientID check reaches assert_identity_gate.
    single, _ = _make_job(project)
    (single / "data_checks.json").write_text(
        json.dumps(
            {
                "status": "fail",
                "subject_id_match": False,
                "failures": ["DICOM PatientID does not match the target subject ID."],
            }
        ),
        encoding="utf-8",
    )
    assert required_identity_cases(project, single.name)
    with pytest.raises(CommitError, match="identity case"):
        commit_job(
            project,
            single,
            "sub-902",
            "ses-01",
            "ra1",
            is_admin=False,
            can_override_identity=True,
            verify_account=True,
            override_reason="Attempted non-admin unresolved-case bypass.",
            data_override_reason="Attempted non-admin unresolved-case bypass.",
            identity_override_reason="Attempted non-admin unresolved-case bypass.",
        )
