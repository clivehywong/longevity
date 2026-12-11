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
