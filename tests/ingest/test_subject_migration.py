"""Tests for committed BIDS subject migration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from utils.subject_admin import (
    ReassignError,
    apply_subject_migration,
    plan_subject_migration,
)


def _make_bids(project):
    src = project.bids_dir / "sub-902/ses-01/anat"
    src.mkdir(parents=True)
    nii = src / "sub-902_ses-01_run-01_T1w.nii.gz"
    nii.write_bytes(b"nifti")
    sidecar = src / "sub-902_ses-01_run-01_T1w.json"
    sidecar.write_text(json.dumps({"Subject": "sub-902"}), encoding="utf-8")
    participants = project.bids_dir / "participants.tsv"
    participants.write_text("participant_id\tAge\nsub-902\t70\n", encoding="utf-8")
    qc = project.bids_dir.parent / "derivatives/qc/qc_status.json"
    qc.parent.mkdir(parents=True)
    qc.write_text(
        json.dumps({"sub-902_ses-01_run-01_T1w": {"status": "Pass"}}),
        encoding="utf-8",
    )
    identity = project.identity_dir / "sub-902.json"
    identity.parent.mkdir(parents=True, exist_ok=True)
    identity.write_text('{"sub-902": "hash"}', encoding="utf-8")
    return nii


def test_migration_dry_run_then_apply(temp_project):
    _make_bids(temp_project)
    plan = plan_subject_migration(temp_project, "sub-902", "sub-903")
    assert plan["files"]
    assert (temp_project.bids_dir / "sub-902").exists()
    assert not (temp_project.bids_dir / "sub-903").exists()

    manifest = apply_subject_migration(temp_project, "sub-902", "sub-903", "tester")
    assert not (temp_project.bids_dir / "sub-902").exists()
    target = temp_project.bids_dir / "sub-903/ses-01/anat/sub-903_ses-01_run-01_T1w.nii.gz"
    assert target.exists()
    sidecar = target.parent / "sub-903_ses-01_run-01_T1w.json"
    assert "sub-903" in sidecar.read_text()
    assert "sub-903" in (temp_project.bids_dir / "participants.tsv").read_text()
    assert "sub-902" not in (temp_project.bids_dir / "participants.tsv").read_text()
    qc = json.loads(
        (temp_project.bids_dir.parent / "derivatives/qc/qc_status.json").read_text()
    )
    assert "sub-903_ses-01_run-01_T1w" in qc
    assert (temp_project.identity_dir / "sub-903.json").exists()
    assert Path(manifest["backup"]).exists()


def test_migration_blocked_by_derivatives(temp_project):
    _make_bids(temp_project)
    deriv = temp_project.root / "derivatives/fmriprep/sub-902.html"
    deriv.parent.mkdir(parents=True)
    deriv.write_text("report", encoding="utf-8")
    with pytest.raises(ReassignError):
        apply_subject_migration(temp_project, "sub-902", "sub-903", "tester")
    assert (temp_project.bids_dir / "sub-902").exists()
    assert not (temp_project.bids_dir / "sub-903").exists()
