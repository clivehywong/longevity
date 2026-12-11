"""Calibration test for T1 identity.

The two calibration tests below are **real-data integration tests** and are
strictly opt-in: they skip unless the operator points them at a data root and
the tooling explicitly. No real path, home directory, or study subject ID is
hardcoded here.

    NEUCONN_TEST_REAL_DATA_ROOT      project root containing bids/
    NEUCONN_TEST_REAL_SAMPLE_SUBJECT BIDS label of the "same subject" scan
    NEUCONN_TEST_REAL_SAMPLE_SESSION first session of the "same subject" pair (default ses-01)
    NEUCONN_TEST_REAL_OTHER_SESSION  second session of the "same subject" pair (default ses-02)
    NEUCONN_TEST_REAL_OTHER_SUBJECT  BIDS label of the "different subject" scan
    NEUCONN_TEST_FSL_DIR             FSL installation used by compare_t1
    NEUCONN_TEST_ELASTIX_PYTHON      ITK-Elastix interpreter used by compare_t1
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pytest

from tests.ingest.conftest import (
    require_real_elastix_python,
    require_real_fsl_dir,
    require_real_t1_pair,
)
from utils.t1_identity import compare_t1


@pytest.mark.slow
def test_t1_identity_separates_subjects(tmp_path):
    bids, same_subject, first_session, second_session, other_subject = (
        require_real_t1_pair()
    )
    fsl_dir = require_real_fsl_dir()
    if not bids.exists():
        pytest.skip("real BIDS data is not available")
    same_new = bids / f"{same_subject}/{first_session}/anat/{same_subject}_{first_session}_run-01_T1w.nii.gz"
    same_ref = bids / f"{same_subject}/{second_session}/anat/{same_subject}_{second_session}_run-01_T1w.nii.gz"
    diff_ref = bids / f"{other_subject}/{first_session}/anat/{other_subject}_{first_session}_run-01_T1w.nii.gz"
    if not (same_new.exists() and same_ref.exists() and diff_ref.exists()):
        pytest.skip("T1 fixtures are missing")

    same = compare_t1(same_new, same_ref, tmp_path / "same", fsl_dir=fsl_dir)
    diff = compare_t1(same_new, diff_ref, tmp_path / "diff", fsl_dir=fsl_dir)
    assert same.score is not None and diff.score is not None
    assert same.score >= 1.12, f"same-subject NMI too low: {same.score}"
    assert diff.score < 1.08, f"different-subject NMI too high: {diff.score}"


@pytest.mark.slow
def test_elastix_identity_separates_subjects_and_saves_transform(tmp_path):
    bids, same_subject, first_session, second_session, other_subject = (
        require_real_t1_pair()
    )
    fsl_dir = require_real_fsl_dir()
    python = Path(require_real_elastix_python())
    if not python.exists() or not bids.exists():
        pytest.skip("real BIDS data or ITK-Elastix is not available")
    same_new = bids / f"{same_subject}/{first_session}/anat/{same_subject}_{first_session}_run-01_T1w.nii.gz"
    same_ref = bids / f"{same_subject}/{second_session}/anat/{same_subject}_{second_session}_run-01_T1w.nii.gz"
    diff_ref = bids / f"{other_subject}/{first_session}/anat/{other_subject}_{first_session}_run-01_T1w.nii.gz"
    if not (same_new.exists() and same_ref.exists() and diff_ref.exists()):
        pytest.skip("T1 fixtures are missing")

    same = compare_t1(
        same_new,
        same_ref,
        tmp_path / "same-elastix",
        fsl_dir=fsl_dir,
        registration_engine="elastix",
        elastix_python=str(python),
    )
    diff = compare_t1(
        same_new,
        diff_ref,
        tmp_path / "diff-elastix",
        fsl_dir=fsl_dir,
        registration_engine="elastix",
        elastix_python=str(python),
    )
    assert same.score is not None and same.score >= 1.12
    assert diff.score is not None and diff.score < 1.08
    assert same.engine == "elastix" and diff.engine == "elastix"
    assert Path(same.transform).exists()
    assert "elastix" in same.transform


def test_elastix_failure_uses_reported_flirt_fallback(tmp_path, monkeypatch):
    reference = tmp_path / "reference.nii.gz"
    candidate = tmp_path / "candidate.nii.gz"
    data = np.arange(8 * 9 * 10, dtype=np.float32).reshape(8, 9, 10)
    nib.save(nib.Nifti1Image(data, np.eye(4)), reference)
    nib.save(nib.Nifti1Image(data, np.eye(4)), candidate)
    flirt = tmp_path / "fsl" / "bin" / "flirt"
    flirt.parent.mkdir(parents=True)
    flirt.write_text("mock")

    monkeypatch.setattr(
        "utils.t1_identity._elastix_registration",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("mock Elastix failure")),
    )

    def fake_run(command, **kwargs):
        output = Path(command[command.index("-out") + 1])
        shutil.copy2(Path(command[command.index("-in") + 1]), output)
        if "-omat" in command:
            Path(command[command.index("-omat") + 1]).write_text("mock transform")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("utils.t1_identity.subprocess.run", fake_run)
    result = compare_t1(
        candidate,
        reference,
        tmp_path / "work",
        fsl_dir=str(tmp_path / "fsl"),
        registration_engine="elastix",
        elastix_python="unused",
    )
    assert result.status == "computed"
    assert result.engine == "flirt"
    assert "used FLIRT fallback" in result.warning
    assert Path(result.transform).exists()


def test_full_resolution_elastix_skips_flirt_resampling(tmp_path, monkeypatch):
    reference = tmp_path / "reference.nii.gz"
    candidate = tmp_path / "candidate.nii.gz"
    data = np.arange(8 * 9 * 10, dtype=np.float32).reshape(8, 9, 10)
    nib.save(nib.Nifti1Image(data, np.eye(4)), reference)
    nib.save(nib.Nifti1Image(data, np.eye(4)), candidate)

    def fake_elastix(new_input, ref_input, reg, transform, python, timeout):
        assert Path(new_input) == candidate
        assert Path(ref_input) == reference
        shutil.copy2(new_input, reg)
        Path(transform).write_text("mock transform")

    monkeypatch.setattr("utils.t1_identity._elastix_registration", fake_elastix)
    result = compare_t1(
        candidate,
        reference,
        tmp_path / "work",
        fsl_dir=str(tmp_path / "missing-fsl"),
        downsample_mm=0.0,
        registration_engine="elastix",
        elastix_python="unused",
    )
    assert result.status == "computed"
    assert result.engine == "elastix"
    assert result.registration_resolution == "full"
    assert Path(result.transform).exists()
