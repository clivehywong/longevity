"""Golden round-trip: sample DICOM -> temp BIDS must match existing conventions.

This is a **real-data integration test** and is strictly opt-in. It skips unless
the operator points it at a data root explicitly:

    NEUCONN_TEST_REAL_DATA_ROOT        project root containing bids/ and dicom/
    NEUCONN_TEST_REAL_SAMPLE_SUBJECT   BIDS label of the sample subject
    NEUCONN_TEST_REAL_SAMPLE_SESSION   session label (default "ses-01")
    NEUCONN_TEST_REAL_SAMPLE_DICOM_DIR DICOM session directory, relative to the root

No real path, home directory, or study subject ID is hardcoded here; every
label is read from the environment, so this file stays safe to publish.
"""

from __future__ import annotations

import json

import pytest

from neuconn_app.ingest_worker import run_job
from tests.ingest.conftest import require_real_sample
from utils.bids_commit import commit_job
from utils.ingest_jobs import create_job, stage_inbox_item


@pytest.mark.slow
def test_golden_roundtrip_ses01(temp_project, sample_dicom_ses01):
    real_root, subject, session, _dicom_dir = require_real_sample()
    real_bids = real_root / "bids"

    job = create_job(temp_project, subject, session, "tester", "inbox")
    stage_inbox_item(sample_dicom_ses01, job)
    result = run_job(job)
    assert result["status"] == "review_ready", result.get("error")

    manifest = commit_job(
        temp_project, job, subject, session, "tester",
        is_admin=True, allow_new_subject=True,
    )
    assert manifest["targets"], "no files were committed"

    expected = [
        f"{subject}/{session}/anat/{subject}_{session}_run-01_T1w.nii.gz",
        f"{subject}/{session}/anat/{subject}_{session}_run-02_T1w.nii.gz",
        f"{subject}/{session}/anat/{subject}_{session}_T2w.nii.gz",
        f"{subject}/{session}/func/{subject}_{session}_task-rest_bold.nii.gz",
        f"{subject}/{session}/fmap/{subject}_{session}_dir-AP_epi.nii.gz",
        f"{subject}/{session}/fmap/{subject}_{session}_dir-PA_epi.nii.gz",
        f"{subject}/{session}/dwi/{subject}_{session}_run-01_dwi.nii.gz",
        f"{subject}/{session}/dwi/{subject}_{session}_run-02_dwi.nii.gz",
        f"{subject}/{session}/dwi/{subject}_{session}_run-03_dwi.nii.gz",
        f"{subject}/{session}/dwi/{subject}_{session}_run-04_dwi.nii.gz",
        f"{subject}/{session}/dwi/{subject}_{session}_run-b0PA_dwi.nii.gz",
    ]
    for rel in expected:
        assert (temp_project.bids_dir / rel).exists(), f"missing {rel}"

    # DWI run labels must be bound to the same shell as the existing dataset.
    for run in ("run-01", "run-02", "run-03", "run-04", "run-b0PA"):
        new_bval = (
            temp_project.bids_dir
            / f"{subject}/{session}/dwi/{subject}_{session}_{run}_dwi.bval"
        )
        real_bval = (
            real_bids
            / f"{subject}/{session}/dwi/{subject}_{session}_{run}_dwi.bval"
        )
        assert new_bval.exists() and real_bval.exists()
        assert new_bval.read_text().split() == real_bval.read_text().split(), run

    # BOLD sidecar must carry TaskName.
    bold_json = (
        temp_project.bids_dir
        / f"{subject}/{session}/func/{subject}_{session}_task-rest_bold.json"
    )
    bold_data = json.loads(bold_json.read_text())
    assert bold_data.get("TaskName") == "rest"

    # fmap must point at the BOLD target.
    fmap_json = (
        temp_project.bids_dir
        / f"{subject}/{session}/fmap/{subject}_{session}_dir-AP_epi.json"
    )
    fmap_data = json.loads(fmap_json.read_text())
    assert fmap_data.get("IntendedFor") == [
        f"{session}/func/{subject}_{session}_task-rest_bold.nii.gz"
    ]
