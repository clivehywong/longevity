"""Committed BIDS session recovery and subsequent guarded migration tests."""

from __future__ import annotations

import json

import nibabel as nib
import numpy as np
import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from utils.auth import create_user
from utils.bids_commit import commit_job
from utils.bids_recovery import RecoveryError, apply_bids_recovery, plan_bids_recovery
from utils.ingest_jobs import load_job
from utils.projects import auth_settings
from utils.session_keys import SessionKey
from utils.subject_admin import reassign_job_subject
from utils.uncommit import apply_uncommit, plan_uncommit


def _write_dicom(path, patient_id="903", patient_name="RECOVERED PATIENT"):
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("test", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientID = patient_id
    ds.PatientName = patient_name
    ds.PatientBirthDate = "19500101"
    ds.StudyInstanceUID = "1.2.826.0.1.3680043.8.498.1"
    ds.SeriesInstanceUID = ds.StudyInstanceUID + ".6"
    ds.SOPInstanceUID = ds.SeriesInstanceUID + ".1"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
    ds.Modality = "MR"
    ds.SeriesNumber = 6
    ds.SeriesDescription = "t1_mprage"
    ds.InstanceNumber = 1
    ds.save_as(str(path), enforce_file_format=True)


def _committed_session(project):
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    nifti = anat / "sub-902_ses-01_run-01_T1w.nii.gz"
    data = np.arange(24, dtype=np.float32).reshape(2, 3, 4)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(nifti))
    sidecar = anat / "sub-902_ses-01_run-01_T1w.json"
    sidecar.write_text(
        json.dumps({"SeriesNumber": 6, "SeriesDescription": "t1_mprage"}),
        encoding="utf-8",
    )
    dicom_dir = project.dicom_dir / "sub-902" / "ses-01" / "1006-t1_mprage"
    dicom_dir.mkdir(parents=True)
    _write_dicom(dicom_dir / "one.dcm")
    return nifti, dicom_dir / "one.dcm"


def test_recover_uncommit_reassign_and_recommit(temp_project):
    create_user(
        auth_settings(), "admin", "recovery-password-1", role="admin", projects=[]
    )
    nifti, dicom = _committed_session(temp_project)
    original_nifti = nifti.read_bytes()
    original_dicom = dicom.read_bytes()

    plan = plan_bids_recovery(temp_project, "sub-902", "ses-01")
    assert plan["nifti_count"] == 1
    assert plan["dicom_source"].endswith("sub-902/ses-01")
    with pytest.raises(RecoveryError, match="Administrator"):
        apply_bids_recovery(temp_project, plan, "ra1", is_admin=False)

    record = apply_bids_recovery(temp_project, plan, "admin", is_admin=True)
    job_dir = temp_project.job_dir(record["job_id"])
    assert load_job(job_dir)["status"] == "committed"
    payload = json.loads((job_dir / "series.json").read_text())
    entry = payload["series"][0]
    assert entry["patient_name"] == "RECOVERED PATIENT"
    assert entry["mapping"]["target_path"].endswith(
        "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w"
    )
    assert entry["primary_output"]["nifti"]
    assert nifti.read_bytes() == original_nifti
    assert dicom.read_bytes() == original_dicom

    uncommit_plan = plan_uncommit(temp_project, record["job_id"])
    assert uncommit_plan["can_apply"]
    apply_uncommit(temp_project, uncommit_plan, "admin")
    assert load_job(job_dir)["status"] == "review_ready"
    reassign_job_subject(temp_project, job_dir, "sub-903", "ses-01", "admin")
    manifest = commit_job(
        temp_project,
        job_dir,
        "sub-903",
        "ses-01",
        "admin",
        is_admin=True,
        override_reason="Recovery workflow test",
        identity_override_reason="Recovery workflow test",
    )
    assert manifest["targets"]
    target = (
        temp_project.bids_dir / "sub-903" / "ses-01" / "anat" /
        "sub-903_ses-01_run-01_T1w.nii.gz"
    )
    assert target.exists()
    assert dicom.read_bytes() == original_dicom
    assert (temp_project.audit_dir / "bids_recovery.jsonl").exists()


def test_recovery_rejects_session_with_existing_job(temp_project):
    _committed_session(temp_project)
    plan = plan_bids_recovery(temp_project, "sub-902", "ses-01")
    apply_bids_recovery(temp_project, plan, "admin", is_admin=True)
    with pytest.raises(RecoveryError, match="already exists"):
        plan_bids_recovery(temp_project, "sub-902", "ses-01")


def test_recovery_rechecks_withdrawal_after_preview(temp_project):
    from utils.ingest_jobs import list_jobs
    from utils.session_status import set_session_override

    _committed_session(temp_project)
    plan = plan_bids_recovery(temp_project, "sub-902", "ses-01")
    set_session_override(
        temp_project,
        "sub-902",
        "ses-01",
        "withdrawn",
        "Withdrawn after the recovery preview",
        "admin",
        is_admin=True,
    )
    with pytest.raises(RecoveryError, match="marked withdrawn"):
        apply_bids_recovery(temp_project, plan, "admin", is_admin=True)
    with pytest.raises(RecoveryError, match="marked withdrawn"):
        plan_bids_recovery(temp_project, "sub-902", "ses-01")
    assert list_jobs(temp_project, limit=1000) == []


def test_recovery_rejects_mismatched_session_key_without_creating_job(temp_project):
    from utils.ingest_jobs import list_jobs

    _committed_session(temp_project)
    plan = plan_bids_recovery(temp_project, "sub-902", "ses-01")
    with pytest.raises(RecoveryError, match="does not match the recovery plan"):
        apply_bids_recovery(
            temp_project,
            plan,
            "admin",
            is_admin=True,
            session_key=SessionKey(temp_project.id, "sub-903", "ses-01"),
        )
    assert list_jobs(temp_project, limit=1000) == []
