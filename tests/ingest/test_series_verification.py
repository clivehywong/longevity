"""Volume preparation for interactive series identity verification."""

from __future__ import annotations

import nibabel as nib
import numpy as np

from utils.series_verification import prepare_verification_volume


def _save_4d(path, values):
    data = np.zeros((2, 2, 2, len(values)), dtype=np.float32)
    for index, value in enumerate(values):
        data[:, :, :, index] = value
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))


def test_bold_uses_mean_timeseries(tmp_path):
    path = tmp_path / "bold.nii.gz"
    _save_4d(path, [1, 3, 5, 7])
    output = prepare_verification_volume(path, tmp_path / "work")
    data = np.asarray(nib.load(output).dataobj)
    assert data.shape == (2, 2, 2)
    assert np.allclose(data, 4.0)
    assert "mean.nii.gz" in output.name


def test_dwi_uses_only_b0_volumes(tmp_path):
    path = tmp_path / "dwi.nii.gz"
    _save_4d(path, [1, 100, 5, 200])
    path.with_suffix("").with_suffix(".bval").write_text(
        "0 1000 0 2000\n", encoding="utf-8"
    )
    output = prepare_verification_volume(path, tmp_path / "work")
    data = np.asarray(nib.load(output).dataobj)
    assert np.allclose(data, 3.0)
    assert "mean-b0.nii.gz" in output.name


def test_3d_file_is_used_directly(tmp_path):
    path = tmp_path / "anat.nii.gz"
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), str(path))
    output = prepare_verification_volume(path, tmp_path / "work")
    assert output == path
