"""Commit safety tests: no overwrite, idempotency, backups, QC flags."""

from __future__ import annotations

import json
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from utils.bids_commit import CommitError, commit_job
from utils.ingest_jobs import create_job, update_job
from utils.session_keys import SessionKey


def _make_job(project, subject="sub-902", session="ses-01", action="include", suffix="T1w"):
    job = create_job(project, subject, session, "tester", "inbox")
    update_job(job, status="review_ready")
    nii = job / "nifti" / "series.nii.gz"
    nii.parent.mkdir(parents=True, exist_ok=True)
    data = np.arange(4 * 5 * 6, dtype=np.float32).reshape(4, 5, 6)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(nii))
    sidecar = job / "nifti" / "series.json"
    sidecar.write_text('{"SeriesDescription": "t1_mprage"}\n', encoding="utf-8")
    target = f"{subject}/{session}/anat/{subject}_{session}_run-01_T1w"
    series = {
        "series": [
            {
                "series_uid": "series-1",
                "series_number": 6,
                "description": "t1_mprage",
                "primary_output": {"nifti": str(nii), "json": str(sidecar)},
                "mapping": {
                    "action": action,
                    "target_path": target,
                    "target": Path(target).name,
                    "suffix": suffix,
                    "task": "",
                    "entities": {"run": "01"},
                    "reason": "bad image" if action != "include" else "",
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(series), encoding="utf-8")
    return job, nii


def test_commit_creates_files_and_participant(temp_project):
    job, nii = _make_job(temp_project)
    manifest = commit_job(
        temp_project, job, "sub-902", "ses-01", "tester",
        is_admin=True, allow_new_subject=True,
    )
    target = temp_project.bids_dir / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"
    assert target.exists()
    assert (target.parent / "sub-902_ses-01_run-01_T1w.json").exists()
    assert "sub-902" in (temp_project.bids_dir / "participants.tsv").read_text()
    assert len(manifest["targets"]) == 1
    assert manifest["targets"][0]["target_sha256"]


def test_idempotent_recommit(temp_project):
    job, _ = _make_job(temp_project)
    commit_job(temp_project, job, "sub-902", "ses-01", "tester", is_admin=True)
    manifest = commit_job(temp_project, job, "sub-902", "ses-01", "tester", is_admin=True)
    assert len(manifest["targets"]) == 1
    assert not manifest["participants_changed"]


def test_existing_target_is_not_overwritten(temp_project):
    job, _ = _make_job(temp_project)
    target = temp_project.bids_dir / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"existing important data")
    with pytest.raises(CommitError):
        commit_job(temp_project, job, "sub-902", "ses-01", "tester", is_admin=True)
    assert target.read_bytes() == b"existing important data"


def test_admin_replace_backs_up(temp_project):
    job, _ = _make_job(temp_project)
    target = temp_project.bids_dir / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old data")
    commit_job(
        temp_project, job, "sub-902", "ses-01", "tester",
        is_admin=True, allow_replace=True,
    )
    assert target.read_bytes() != b"old data"
    backups = list((temp_project.root / ".neuconn" / "backups").rglob("sub-902_ses-01_run-01_T1w.nii.gz"))
    assert backups and backups[-1].read_bytes() == b"old data"


def test_flag_fail_writes_qc_status(temp_project):
    job, _ = _make_job(temp_project, action="flag_fail")
    commit_job(temp_project, job, "sub-902", "ses-01", "tester", is_admin=True)
    qc_path = temp_project.bids_dir.parent / "derivatives" / "qc" / "qc_status.json"
    assert qc_path.exists()
    data = json.loads(qc_path.read_text())
    entry = data["sub-902_ses-01_run-01_T1w"]
    assert "Fail" in entry["status"]
    assert entry["reviewer"] == "tester"


def test_t1_fail_blocks_non_admin(temp_project):
    job, _ = _make_job(temp_project)
    with pytest.raises(CommitError):
        commit_job(
            temp_project, job, "sub-902", "ses-01", "tester",
            is_admin=False, t1_identity={"status": "fail"}, allow_new_subject=True,
        )
    assert not (temp_project.bids_dir / "sub-902").exists()


def test_t1_fail_allows_admin_override(temp_project):
    job, _ = _make_job(temp_project)
    manifest = commit_job(
        temp_project, job, "sub-902", "ses-01", "admin",
        is_admin=True, t1_identity={"status": "fail"}, allow_new_subject=True,
    )
    assert manifest["targets"]


def test_target_override_cannot_escape_subject(temp_project):
    job, _ = _make_job(temp_project)
    path = job / "series.json"
    payload = json.loads(path.read_text())
    payload["series"][0]["mapping"]["target_path"] = (
        "sub-999/ses-01/anat/sub-999_ses-01_run-01_T1w"
    )
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(CommitError):
        commit_job(
            temp_project, job, "sub-902", "ses-01", "tester",
            is_admin=True, allow_new_subject=True,
        )


def test_ra_can_replace_with_backup(temp_project):
    job, _ = _make_job(temp_project)
    target = temp_project.bids_dir / "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w.nii.gz"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old RA data")
    manifest = commit_job(
        temp_project, job, "sub-902", "ses-01", "ra1",
        is_admin=False, allow_replace=True, allow_new_subject=True,
    )
    assert target.read_bytes() != b"old RA data"
    assert manifest["allow_replace"] is True
    backups = list(
        (temp_project.root / ".neuconn" / "backups").rglob(
            "sub-902_ses-01_run-01_T1w.nii.gz"
        )
    )
    assert backups and backups[-1].read_bytes() == b"old RA data"


def test_commit_never_auto_creates_participant(temp_project):
    job, _ = _make_job(temp_project)
    (temp_project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-903\n", encoding="utf-8"
    )
    with pytest.raises(CommitError, match="not registered"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "admin",
            is_admin=True,
            allow_new_subject=True,
        )
    assert "sub-902" not in (
        temp_project.bids_dir / "participants.tsv"
    ).read_text(encoding="utf-8")


def test_commit_session_key_guard_rejects_mismatch_and_accepts_owner(temp_project):
    job, _ = _make_job(temp_project)
    with pytest.raises(CommitError, match="does not match the commit target"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "admin",
            is_admin=True,
            session_key=SessionKey(temp_project.id, "sub-903", "ses-01"),
        )
    assert not (temp_project.bids_dir / "sub-902" / "ses-01").exists()

    with pytest.raises(CommitError, match="active project"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "admin",
            is_admin=True,
            session_key=SessionKey("loneliness", "sub-902", "ses-01"),
        )

    manifest = commit_job(
        temp_project,
        job,
        "sub-902",
        "ses-01",
        "admin",
        is_admin=True,
        session_key=SessionKey(temp_project.id, "sub-902", "ses-01"),
    )
    assert manifest["targets"]


def _setup_override_accounts(temp_project):
    from utils.auth import create_user, set_disabled, set_permissions, set_projects
    from utils.projects import auth_settings

    auth = auth_settings()
    create_user(auth, "ra1", "override-password-1", role="ra", projects=[temp_project.id])
    set_permissions(auth, "ra1", ["identity_confirm"])
    create_user(auth, "ra_plain", "override-password-1", role="ra", projects=[temp_project.id])
    create_user(
        auth, "analyst_plain", "override-password-1", role="analyst", projects=[temp_project.id]
    )
    create_user(auth, "ra_disabled", "override-password-1", role="ra", projects=[temp_project.id])
    set_permissions(auth, "ra_disabled", ["identity_confirm"])
    set_disabled(auth, "ra_disabled", True)
    create_user(auth, "ra_other_proj", "override-password-1", role="ra", projects=["other"])
    set_permissions(auth, "ra_other_proj", ["identity_confirm"])
    create_user(auth, "admin1", "override-password-1", role="admin", projects=[temp_project.id])
    return auth


def _override_audit_entries(project):
    path = project.audit_dir / "commit_overrides.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize(
    ("identity", "data_checks", "t1_reason", "data_reason"),
    [
        (
            {"status": "fail", "code": "identity_duplicate_session", "best_score": 2.0},
            {"status": "pass"},
            "Verified scan acquisition and metadata for duplicate override.",
            "",
        ),
        (
            {"status": "fail", "code": "identity_t1_low", "best_score": 1.01},
            {"status": "pass"},
            "Inspected T1 overlay manually and verified participant match.",
            "",
        ),
        (
            {"status": "unavailable", "code": "identity_t1_unavailable"},
            {"status": "pass"},
            "Registration tool unavailable; verified metadata manually.",
            "",
        ),
        (
            {"status": "pass", "code": ""},
            {
                "status": "fail",
                "subject_id_match": False,
                "failures": ["DICOM PatientID does not match the target subject ID."],
            },
            "",
            "Scanner entry typo verified against study records.",
        ),
        (
            {"status": "fail", "code": "identity_t1_low", "best_score": 1.01},
            {
                "status": "fail",
                "subject_id_match": False,
                "failures": ["DICOM PatientID does not match the target subject ID."],
            },
            "Inspected T1 overlay manually and verified participant match.",
            "Scanner entry typo verified against study records.",
        ),
    ],
)
def test_identity_confirm_override_commit_and_audit(
    temp_project, identity, data_checks, t1_reason, data_reason
):
    _setup_override_accounts(temp_project)
    job, _ = _make_job(temp_project)
    (job / "data_checks.json").write_text(json.dumps(data_checks), encoding="utf-8")
    (job / "t1_identity.json").write_text(json.dumps(identity), encoding="utf-8")

    # Resolve any open identity case generated by the failing checks first.
    from utils.identity_cases import build_identity_cases, record_case_decision

    for case in build_identity_cases(temp_project, job_id=job.name):
        if case.get("job_id") == job.name and case.get("status") in ("open", "escalated"):
            record_case_decision(
                temp_project,
                case,
                "confirmed_same",
                "Verified image anatomy and acquisition metadata are consistent.",
                {"username": "ra1", "role": "ra", "permissions": ["identity_confirm"]},
            )

    manifest = commit_job(
        temp_project,
        job,
        "sub-902",
        "ses-01",
        "ra1",
        is_admin=False,
        can_override_identity=True,
        verify_account=True,
        t1_identity=identity,
        override_reason=t1_reason,
        data_override_reason=data_reason,
    )
    assert manifest["targets"]
    assert manifest["reviewer"] == "ra1"
    assert manifest["reviewer_role"] == "ra"
    assert manifest["t1_override_reason"] == t1_reason
    assert manifest["data_override_reason"] == data_reason
    entries = _override_audit_entries(temp_project)
    assert len(entries) == 1
    assert entries[0]["actor"] == "ra1"
    assert entries[0]["role"] == "ra"
    assert entries[0]["t1_override_reason"] == t1_reason
    assert entries[0]["data_override_reason"] == data_reason


def test_commit_override_rejects_missing_reason_phi_and_unauthorized_accounts(temp_project):
    from utils.auth import load_users, save_users
    from utils.t1_identity import load_identity_registry, save_identity_registry

    auth = _setup_override_accounts(temp_project)
    job, _ = _make_job(temp_project)
    identity = {"status": "fail", "code": "identity_t1_low", "best_score": 1.01}
    checks = {
        "status": "fail",
        "subject_id_match": False,
        "failures": ["DICOM PatientID does not match the target subject ID."],
    }
    (job / "t1_identity.json").write_text(json.dumps(identity), encoding="utf-8")
    (job / "data_checks.json").write_text(json.dumps(checks), encoding="utf-8")

    # Non-admin with both T1 and DICOM failures must supply both reasons.
    with pytest.raises(CommitError, match="override reason is required"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "ra1",
            is_admin=False,
            can_override_identity=True,
            t1_identity=identity,
            override_reason="",
            data_override_reason="DICOM typo reviewed.",
        )
    with pytest.raises(CommitError, match="override reason is required"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "ra1",
            is_admin=False,
            can_override_identity=True,
            t1_identity=identity,
            override_reason="T1 overlay reviewed.",
            data_override_reason="",
        )

    # PHI in override reason is rejected before any BIDS write.
    with pytest.raises(ValueError, match="numeric identifiers|birth dates"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "ra1",
            is_admin=False,
            can_override_identity=True,
            t1_identity=identity,
            override_reason="Checked 1950-01-01 manually.",
            data_override_reason="DICOM typo reviewed.",
        )

    # Plain RA, plain analyst, disabled, wrong project, and nonexistent user fail closed.
    for actor in ("ra_plain", "analyst_plain", "ra_disabled", "ra_other_proj", "ghost"):
        with pytest.raises(CommitError):
            commit_job(
                temp_project,
                job,
                "sub-902",
                "ses-01",
                actor,
                is_admin=False,
                can_override_identity=True,
                t1_identity=identity,
                override_reason="T1 overlay reviewed.",
                data_override_reason="DICOM typo reviewed.",
            )

    # Demoted admin passing is_admin=True fails closed when users.yaml exists.
    users = load_users(auth)
    users["admin1"]["role"] = "ra"
    users["admin1"]["permissions"] = ["identity_confirm"]
    save_users(auth, users)
    with pytest.raises(CommitError, match="active administrator"):
        commit_job(
            temp_project,
            job,
            "sub-902",
            "ses-01",
            "admin1",
            is_admin=True,
            t1_identity=identity,
            override_reason="T1 overlay reviewed.",
            data_override_reason="DICOM typo reviewed.",
        )

    assert not (temp_project.bids_dir / "sub-902").exists()
    assert _override_audit_entries(temp_project) == []

    # Backend save_identity_registry enforces identity_confirm and project scope.
    registry = temp_project.identity_dir / "sub-902.json"
    for actor in ("ra_plain", "analyst_plain", "ra_disabled", "ra_other_proj", "ghost"):
        with pytest.raises(PermissionError):
            save_identity_registry(
                registry,
                "sub-902",
                "new-hash",
                actor=actor,
                project_id=temp_project.id,
                require_identity_confirm=True,
            )
    assert load_identity_registry(registry) == {}
    save_identity_registry(
        registry,
        "sub-902",
        "new-hash",
        actor="ra1",
        project_id=temp_project.id,
        require_identity_confirm=True,
    )
    assert load_identity_registry(registry) == {"sub-902": "new-hash"}
