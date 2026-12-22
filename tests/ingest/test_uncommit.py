"""Guarded uncommit tests.

Every mutation requires a current, active account resolved from the users file
and a project assignment for non-admin roles. The audit trail carries an
``uncommit_intent`` record before the first domain mutation and keeps the
existing ``action='uncommit'`` success record shape.

Only synthetic accounts and synthetic subject labels are used here.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from utils import uncommit as uncommit_module
from utils.auth import create_user, load_users, save_users, set_disabled, set_projects
from utils.bids_commit import commit_job
from utils.ingest_jobs import create_job, load_job, update_job
from utils.paths import file_lock
from utils.projects import auth_settings
from utils.session_keys import SessionKey
from utils.t1_identity import save_identity_registry
from utils.uncommit import UncommitError, apply_uncommit, plan_uncommit


PASSWORD = "uncommit-password-1"


def _account(username: str, role: str = "ra", projects=("longevity",)):
    """Create a real synthetic account in the isolated test users file."""

    auth = auth_settings()
    create_user(auth, username, PASSWORD, role=role, projects=list(projects))
    return auth


def _committed_job(project):
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    nifti = job / "nifti" / "series.nii.gz"
    nifti.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), str(nifti))
    sidecar = job / "nifti" / "series.json"
    sidecar.write_text("{}", encoding="utf-8")
    payload = {
        "series": [
            {
                "series_uid": "series-1",
                "identity_hash": "main-identity",
                "patient_name": "TEST PERSON",
                "primary_output": {"nifti": str(nifti), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "suffix": "T1w",
                    "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    commit_job(project, job, "sub-902", "ses-01", "admin1", is_admin=True)
    update_job(job, status="committed")
    return job


def _audit(project):
    path = project.audit_dir / "uncommit.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _assert_nothing_changed(project, job) -> None:
    assert load_job(job)["status"] == "committed"
    assert (project.bids_dir / "sub-902" / "ses-01").is_dir()
    assert (job / "manifest.json").exists()
    assert not any(project.backup_dir.glob("*"))


def test_uncommit_moves_bids_to_backup_and_restores_job(temp_project):
    _account("admin1", role="admin")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    assert plan["can_apply"]
    result = apply_uncommit(temp_project, plan, "admin1")
    assert load_job(job)["status"] == "review_ready"
    assert not (temp_project.bids_dir / "sub-902" / "ses-01").exists()
    backup = Path(result["backup"])
    assert (backup / "anat" / "sub-902_ses-01_run-01_T1w.nii.gz").exists()
    assert (backup.parent.parent / "manifest.json").exists()
    assert not (job / "manifest.json").exists()
    assert "sub-902" in (temp_project.bids_dir / "participants.tsv").read_text()
    history = json.loads(
        (temp_project.identity_dir / "sub-902_sessions.json").read_text()
    )
    assert "ses-01" not in history["sessions"]


@pytest.mark.parametrize("actor,role", [("ra1", "ra"), ("admin1", "admin")])
def test_uncommit_blocks_derivatives_for_ra_and_admin(temp_project, actor, role):
    _account(actor, role=role)
    job = _committed_job(temp_project)
    derivative = (
        temp_project.root
        / "derivatives/preprocessing/qsiprep/sub-902/ses-01/dwi/result.nii.gz"
    )
    derivative.parent.mkdir(parents=True)
    derivative.write_bytes(b"derivative")
    plan = plan_uncommit(temp_project, job.name)
    assert not plan["can_apply"]
    with pytest.raises(UncommitError, match="blocked"):
        apply_uncommit(temp_project, plan, actor)
    assert load_job(job)["status"] == "committed"
    # A safety refusal never writes an intent record.
    assert _audit(temp_project) == []


def test_uncommit_rechecks_hpc_workflow_after_preview(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    assert plan["can_apply"]
    workflow = (
        Path(temp_project.bids_dir).parent / ".neuconn" / "hpc_workflow_state.json"
    )
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text(
        json.dumps({"subjects": {"sub-902": {"ses-01": {"status": "running"}}}}),
        encoding="utf-8",
    )

    with pytest.raises(UncommitError, match="HPC workflow appeared"):
        apply_uncommit(temp_project, plan, "ra1")
    assert load_job(job)["status"] == "committed"
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()
    assert _audit(temp_project) == []


def test_ra_can_uncommit_with_backup_and_audit(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    result = apply_uncommit(temp_project, plan, "ra1")

    assert load_job(job)["status"] == "review_ready"
    assert not (temp_project.bids_dir / "sub-902" / "ses-01").exists()
    assert Path(result["backup"]).is_dir()
    audit = _audit(temp_project)
    assert audit[-1]["actor"] == "ra1"
    assert audit[-1]["role"] == "ra"
    assert audit[-1]["action"] == "uncommit"


def test_uncommit_rechecks_session_key_after_preview(temp_project):
    _account("admin1", role="admin")
    job = _committed_job(temp_project)
    key = SessionKey(temp_project.id, "sub-902", "ses-01")
    plan = plan_uncommit(temp_project, job.name, session_key=key)
    assert plan["session_key"] == key
    with pytest.raises(UncommitError, match="does not belong"):
        plan_uncommit(
            temp_project,
            job.name,
            session_key=SessionKey(temp_project.id, "sub-903", "ses-01"),
        )

    update_job(job, subject="sub-903")
    with pytest.raises(UncommitError, match="does not belong"):
        apply_uncommit(temp_project, plan, "admin1")
    assert (temp_project.bids_dir / "sub-902" / "ses-01").exists()


# ---------------------------------------------------------------------------
# Authorization: a fresh, valid, project-assigned account is required
# ---------------------------------------------------------------------------


def test_uncommit_denies_an_unknown_actor_without_mutating(temp_project):
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    assert plan["can_apply"]

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ghost1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_denies_a_disabled_account_without_mutating(temp_project):
    auth = _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    set_disabled(auth, "ra1", True)

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ra1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_denies_a_deleted_account_without_mutating(temp_project):
    auth = _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    users = load_users(auth)
    users.pop("ra1")
    save_users(auth, users)

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ra1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_denies_a_revoked_project_assignment_without_mutating(temp_project):
    auth = _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    set_projects(auth, "ra1", [])

    with pytest.raises(UncommitError, match="not assigned to project"):
        apply_uncommit(temp_project, plan, "ra1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_denies_an_unknown_stored_role_without_mutating(temp_project):
    auth = _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    users = load_users(auth)
    users["ra1"]["role"] = "viewer"
    save_users(auth, users)

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ra1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_denies_a_missing_stored_role_without_mutating(temp_project):
    auth = _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    users = load_users(auth)
    users["ra1"].pop("role", None)
    save_users(auth, users)

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ra1")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_admin_keeps_global_access_without_a_project_assignment(temp_project):
    _account("admin1", role="admin", projects=())
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    result = apply_uncommit(temp_project, plan, "admin1")
    assert result["role"] == "admin"
    assert load_job(job)["status"] == "review_ready"


# ---------------------------------------------------------------------------
# Spoofed attribution is rejected, never trusted
# ---------------------------------------------------------------------------


def test_uncommit_rejects_a_spoofed_administrator_flag(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    with pytest.raises(UncommitError, match="administrator flag"):
        apply_uncommit(temp_project, plan, "ra1", is_admin=True)
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_uncommit_rejects_a_spoofed_role(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    with pytest.raises(UncommitError, match="supplied role"):
        apply_uncommit(temp_project, plan, "ra1", role="admin")
    _assert_nothing_changed(temp_project, job)
    assert _audit(temp_project) == []


def test_matching_attribution_is_accepted_and_audited_from_the_account(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    result = apply_uncommit(temp_project, plan, "ra1", is_admin=False, role="ra")
    assert result["role"] == "ra"
    assert _audit(temp_project)[-1]["role"] == "ra"


# ---------------------------------------------------------------------------
# Intent audit: written before the first mutation, and fatal when it fails
# ---------------------------------------------------------------------------


def test_intent_audit_precedes_the_final_success_record(temp_project):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    result = apply_uncommit(temp_project, plan, "ra1")
    audit = _audit(temp_project)
    assert [row["action"] for row in audit] == ["uncommit_intent", "uncommit"]
    intent, final = audit
    assert intent["actor"] == final["actor"] == "ra1"
    assert intent["role"] == final["role"] == "ra"
    assert intent["job_id"] == final["job_id"] == job.name
    assert intent["subject"] == final["subject"] == "sub-902"
    assert intent["session"] == final["session"] == "ses-01"
    assert intent["backup"] == final["backup"] == result["backup"]
    assert intent["file_count"] == final["file_count"]
    # The final record keeps its existing shape.
    assert set(final) == {
        "timestamp",
        "actor",
        "role",
        "action",
        "job_id",
        "subject",
        "session",
        "backup",
        "file_count",
    }


def test_uncommit_aborts_when_the_intent_audit_cannot_be_written(
    temp_project, monkeypatch
):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    def fail(record):
        raise OSError("synthetic audit failure")

    monkeypatch.setattr(uncommit_module, "_audit", fail)
    with pytest.raises(UncommitError, match="audit intent could not be recorded"):
        apply_uncommit(temp_project, plan, "ra1")

    _assert_nothing_changed(temp_project, job)
    assert not Path(plan["backup_session"]).exists()


def test_uncommit_rolls_back_files_when_a_later_mutation_fails(
    temp_project, monkeypatch
):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic mutation failure")

    monkeypatch.setattr(uncommit_module, "update_job", fail)
    with pytest.raises(RuntimeError, match="synthetic mutation failure"):
        apply_uncommit(temp_project, plan, "ra1")

    assert load_job(job)["status"] == "committed"
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()
    assert (job / "manifest.json").exists()
    # The intent and the failure record survive so the attempt stays traceable.
    assert [row["action"] for row in _audit(temp_project)] == [
        "uncommit_intent",
        "uncommit_failed",
    ]


def test_apply_uncommit_exposes_no_authority_override():
    """A caller must not be able to substitute its own users file."""

    import inspect

    assert "auth" not in inspect.signature(apply_uncommit).parameters


def _fail_only_on_success_audit(monkeypatch):
    real_audit = uncommit_module._audit

    def _audit(project, record):
        if record.get("action") == "uncommit":
            raise OSError("synthetic success-audit failure")
        return real_audit(project, record)

    monkeypatch.setattr(uncommit_module, "_audit", _audit)


def test_final_audit_failure_rolls_the_mutation_back(temp_project, monkeypatch):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    _fail_only_on_success_audit(monkeypatch)

    with pytest.raises(OSError, match="synthetic success-audit failure"):
        apply_uncommit(temp_project, plan, "ra1")

    # Nothing of the mutation survives: no unaudited action is left behind.
    assert load_job(job)["status"] == "committed"
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()
    assert (job / "manifest.json").exists()
    assert not Path(plan["backup_session"]).exists()
    assert [row["action"] for row in _audit(temp_project)] == [
        "uncommit_intent",
        "uncommit_failed",
    ]


def test_rollback_failure_is_reported_without_hiding_recovery_state(
    temp_project, monkeypatch
):
    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    _fail_only_on_success_audit(monkeypatch)

    real_os = uncommit_module.os
    calls = {"n": 0}

    class _Os:
        def __getattr__(self, name):
            return getattr(real_os, name)

        def rename(self, src, dst):
            calls["n"] += 1
            if calls["n"] == 3:  # the rollback of the BIDS session
                raise OSError("synthetic rollback rename failure")
            return real_os.rename(src, dst)

    monkeypatch.setattr(uncommit_module, "os", _Os())

    with pytest.raises(UncommitError, match="rollback did not complete") as excinfo:
        apply_uncommit(temp_project, plan, "ra1")

    # The original failure is preserved as the cause.
    assert isinstance(excinfo.value.__cause__, OSError)
    assert "synthetic success-audit failure" in repr(excinfo.value.__cause__)
    assert [row["action"] for row in _audit(temp_project)] == [
        "uncommit_intent",
        "uncommit_rollback_failed",
    ]
    record = _audit(temp_project)[-1]
    assert record["rollback_errors"]
    # Recovery state is not hidden: the moved session is still on disk.
    assert Path(plan["backup_session"]).exists()


# ---------------------------------------------------------------------------
# Bounded audit lock and mode-preserving registry rollback
# ---------------------------------------------------------------------------


def test_audit_lock_timeout_aborts_before_any_mutation(temp_project, monkeypatch):
    """A stuck audit writer must fail the intent write, not hang or mutate."""

    _account("ra1")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    monkeypatch.setattr(uncommit_module, "AUDIT_LOCK_TIMEOUT_SECONDS", 0.05)

    lock_path = Path(temp_project.audit_dir) / "uncommit.lock"
    with file_lock(lock_path):
        with pytest.raises(UncommitError, match="audit intent could not be recorded"):
            apply_uncommit(temp_project, plan, "ra1")

    _assert_nothing_changed(temp_project, job)
    assert not Path(plan["backup_session"]).exists()
    assert _audit(temp_project) == []


def test_audit_lock_timeout_is_bounded_like_the_auth_audit_lock():
    from utils.auth import DEFAULT_AUDIT_LOCK_TIMEOUT

    assert uncommit_module.AUDIT_LOCK_TIMEOUT_SECONDS == DEFAULT_AUDIT_LOCK_TIMEOUT
    assert uncommit_module.AUDIT_LOCK_TIMEOUT_SECONDS > 0


def test_rollback_restores_the_identity_registry_bytes_and_mode(
    temp_project, monkeypatch
):
    _account("ra1")
    job = _committed_job(temp_project)
    registry = Path(temp_project.identity_dir) / "sub-902.json"
    save_identity_registry(registry, "sub-902", "stored-identity")
    os.chmod(registry, 0o640)
    before = registry.read_bytes()

    plan = plan_uncommit(temp_project, job.name)
    _fail_only_on_success_audit(monkeypatch)

    with pytest.raises(OSError, match="synthetic success-audit failure"):
        apply_uncommit(temp_project, plan, "ra1")

    # The transaction really did unlink the registry (it left its own backup),
    # and the rollback must bring it back byte-for-byte with its original mode.
    assert (Path(plan["backup_root"]) / "identity_registry.json").exists()
    assert registry.exists()
    assert registry.read_bytes() == before
    assert stat.S_IMODE(registry.stat().st_mode) == 0o640
