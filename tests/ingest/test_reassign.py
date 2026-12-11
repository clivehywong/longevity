"""Tests for pending-job subject reassignment."""

from __future__ import annotations

import json
import nibabel as nib
import numpy as np
import pytest

from utils.ingest_jobs import create_job, load_job, update_job
from utils.subject_admin import ReassignError, reassign_job_subject


def _job(project):
    job = create_job(project, "sub-902", "ses-01", "tester", "browser")
    nii = job / "nifti" / "series.nii.gz"
    nii.parent.mkdir(parents=True, exist_ok=True)
    nib.save(
        nib.Nifti1Image(np.zeros((4, 5, 6), dtype=np.float32), np.eye(4)),
        str(nii),
    )
    sidecar = job / "nifti" / "series.json"
    sidecar.write_text("{}\n", encoding="utf-8")
    target = "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w"
    payload = {
        "series": [
            {
                "series_uid": "s1",
                "series_number": 6,
                "description": "t1_mprage",
                "primary_output": {"nifti": str(nii), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "target_path": target,
                    "target": "sub-902_ses-01_run-01_T1w",
                    "suffix": "T1w",
                    "task": "",
                    "entities": {"sub": "902", "ses": "01", "run": "01"},
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    return job


def test_reassign_pending_job(temp_project):
    job = _job(temp_project)
    update_job(job, status="review_ready")
    result = reassign_job_subject(
        temp_project, job, "sub-903", "ses-01", "ra1"
    )
    assert result["changed"] is True
    assert load_job(job)["subject"] == "sub-903"
    payload = json.loads((job / "series.json").read_text())
    target = payload["series"][0]["mapping"]["target_path"]
    assert target.startswith("sub-903/ses-01/")
    assert "sub-903_ses-01_" in target
    assert (job / "data_checks.json").exists()


def test_committed_job_cannot_be_reassigned(temp_project):
    job = _job(temp_project)
    update_job(job, status="committed")
    with pytest.raises(ReassignError):
        reassign_job_subject(temp_project, job, "sub-903", "ses-01", "ra1")


def test_reassign_rejects_unregistered_subject_and_undefined_session(temp_project):
    job = _job(temp_project)
    update_job(job, status="review_ready")
    with pytest.raises(ReassignError, match="not registered"):
        reassign_job_subject(temp_project, job, "sub-999", "ses-01", "ra1")
    with pytest.raises(ReassignError, match="not configured"):
        reassign_job_subject(temp_project, job, "sub-903", "ses-03", "ra1")
    assert load_job(job)["subject"] == "sub-902"
    assert load_job(job)["session"] == "ses-01"
