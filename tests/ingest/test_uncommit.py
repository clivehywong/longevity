"""Guarded uncommit tests."""

from __future__ import annotations

import json
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from utils.bids_commit import commit_job
from utils.ingest_jobs import create_job, load_job, update_job
from utils.session_keys import SessionKey
from utils.uncommit import UncommitError, apply_uncommit, plan_uncommit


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


def test_uncommit_moves_bids_to_backup_and_restores_job(temp_project):
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    assert plan["can_apply"]
    result = apply_uncommit(temp_project, plan, "admin1", is_admin=True)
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


@pytest.mark.parametrize("is_admin", [False, True])
def test_uncommit_blocks_derivatives_for_ra_and_admin(temp_project, is_admin):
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
        actor = "admin1" if is_admin else "ra1"
        apply_uncommit(temp_project, plan, actor, is_admin=is_admin)
    assert load_job(job)["status"] == "committed"


def test_uncommit_rechecks_hpc_workflow_after_preview(temp_project):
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
        apply_uncommit(temp_project, plan, "ra1", is_admin=False)
    assert load_job(job)["status"] == "committed"
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()


def test_ra_can_uncommit_with_backup_and_audit(temp_project):
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    result = apply_uncommit(temp_project, plan, "ra1", is_admin=False)

    assert load_job(job)["status"] == "review_ready"
    assert not (temp_project.bids_dir / "sub-902" / "ses-01").exists()
    assert Path(result["backup"]).is_dir()
    audit = [
        json.loads(line)
        for line in (temp_project.audit_dir / "uncommit.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    assert audit[-1]["actor"] == "ra1"
    assert audit[-1]["role"] == "ra"


def test_uncommit_rechecks_session_key_after_preview(temp_project):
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
        apply_uncommit(temp_project, plan, "admin1", is_admin=True)
    assert (temp_project.bids_dir / "sub-902" / "ses-01").exists()
