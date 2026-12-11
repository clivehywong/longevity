"""Tests for brain-extracted interactive identity overlays."""

from __future__ import annotations

import shutil
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from utils.interactive_identity import (
    InteractiveOverlayError,
    derive_t1_windowing,
    prepare_brain_overlay,
)


def _inputs(tmp_path):
    reference = tmp_path / "reference.nii.gz"
    candidate = tmp_path / "candidate.nii.gz"
    data = np.ones((4, 5, 6), dtype=np.float32)
    nib.save(nib.Nifti1Image(data, np.eye(4)), reference)
    nib.save(nib.Nifti1Image(data * 2, np.eye(4)), candidate)
    registered = tmp_path / "result_reg.nii.gz"
    registered.write_bytes(b"placeholder")
    transform = tmp_path / "result.mat"
    transform.write_text("mock transform")
    fsl_bin = tmp_path / "fsl" / "bin"
    fsl_bin.mkdir(parents=True)
    (fsl_bin / "bet").write_text("mock")
    (fsl_bin / "flirt").write_text("mock")
    return reference, candidate, {"registered": str(registered)}


def test_brain_overlay_uses_neck_cleanup_and_registered_mask(tmp_path, monkeypatch):
    reference, candidate, pair = _inputs(tmp_path)
    original = candidate.read_bytes()
    calls = []
    mask_data = np.zeros((4, 5, 6), dtype=np.uint8)
    mask_data[:2] = 1

    def fake_run(command, timeout):
        calls.append(command)
        if command[0].endswith("/bet"):
            shutil.copy2(candidate, Path(command[2]))
            mask_path = Path(command[2]).with_name("candidate_brain_mask.nii.gz")
            nib.save(nib.Nifti1Image(mask_data, np.eye(4)), mask_path)
        elif command[0].endswith("/flirt"):
            shutil.copy2(
                Path(command[command.index("-in") + 1]),
                Path(command[command.index("-out") + 1]),
            )

    monkeypatch.setattr("utils.interactive_identity._run", fake_run)
    result = prepare_brain_overlay(
        reference,
        candidate,
        pair,
        tmp_path / "overlay",
        fsl_dir=str(tmp_path / "fsl"),
    )
    assert result["status"] == "ready"
    assert result["nonzero_voxels"] == int(mask_data.sum())
    assert Path(result["registered_brain"]).exists()
    assert [Path(call[0]).name for call in calls] == ["bet", "flirt", "flirt"]
    assert "-B" in calls[0]
    assert calls[1][calls[1].index("-interp") + 1] == "trilinear"
    assert calls[2][calls[2].index("-interp") + 1] == "nearestneighbour"
    registered = np.asarray(nib.load(result["registered_brain"]).dataobj)
    assert np.count_nonzero(registered[~mask_data.astype(bool)]) == 0
    assert "neck cleanup" in result["method"]
    assert candidate.read_bytes() == original


def test_deepbet_is_preferred_and_does_not_require_bet(tmp_path, monkeypatch):
    reference, candidate, pair = _inputs(tmp_path)
    deepbet = tmp_path / "deepbet-cli"
    deepbet.write_text("mock")
    deepbet.chmod(0o755)
    (tmp_path / "fsl" / "bin" / "bet").unlink()
    calls = []

    def fake_run(command, timeout):
        calls.append(command)
        if command[0] == str(deepbet):
            shutil.copy2(candidate, Path(command[command.index("-o") + 1]))
            mask = np.ones((4, 5, 6), dtype=np.uint8)
            nib.save(
                nib.Nifti1Image(mask, np.eye(4)),
                Path(command[command.index("-m") + 1]),
            )
        elif command[0].endswith("/flirt"):
            shutil.copy2(
                Path(command[command.index("-in") + 1]),
                Path(command[command.index("-out") + 1]),
            )

    monkeypatch.setattr("utils.interactive_identity._run", fake_run)
    result = prepare_brain_overlay(
        reference,
        candidate,
        pair,
        tmp_path / "overlay",
        fsl_dir=str(tmp_path / "fsl"),
        deepbet_cli=str(deepbet),
    )
    assert result["extractor"] == "deepbet"
    assert result["nonzero_voxels"] > 0
    assert "deepbet" in Path(result["registered_brain"]).name
    assert [Path(call[0]).name for call in calls] == ["deepbet-cli", "flirt", "flirt"]
    assert "--no_gpu" in calls[0]
    assert "--no-skip_broken" in calls[0]
    assert "DeepBet" in result["method"]


def test_elastix_overlay_uses_saved_transform_without_flirt(tmp_path, monkeypatch):
    reference, candidate, pair = _inputs(tmp_path)
    pair.update({"engine": "elastix", "transform": str(tmp_path / "result.mat")})
    (tmp_path / "fsl" / "bin" / "flirt").unlink()
    deepbet = tmp_path / "deepbet-cli"
    deepbet.write_text("mock")
    deepbet.chmod(0o755)
    interpolation = []

    def fake_deepbet(command, timeout):
        shutil.copy2(candidate, Path(command[command.index("-o") + 1]))
        mask = np.ones((4, 5, 6), dtype=np.uint8)
        nib.save(
            nib.Nifti1Image(mask, np.eye(4)),
            Path(command[command.index("-m") + 1]),
        )

    def fake_apply(python, reference, moving, transform, output, method, timeout):
        interpolation.append(method)
        shutil.copy2(moving, output)

    monkeypatch.setattr("utils.interactive_identity._run", fake_deepbet)
    monkeypatch.setattr("utils.interactive_identity._elastix_apply", fake_apply)
    result = prepare_brain_overlay(
        reference,
        candidate,
        pair,
        tmp_path / "overlay",
        fsl_dir=str(tmp_path / "fsl"),
        deepbet_cli=str(deepbet),
        elastix_python="unused",
    )
    assert result["registration_engine"] == "elastix"
    assert interpolation == ["linear", "nearest"]
    assert "elastix" in result["method"]
    assert result["nonzero_voxels"] > 0


def test_brain_overlay_requires_existing_transform(tmp_path):
    reference, candidate, pair = _inputs(tmp_path)
    (tmp_path / "result.mat").unlink()
    with pytest.raises(InteractiveOverlayError, match="transform is missing"):
        prepare_brain_overlay(
            reference,
            candidate,
            pair,
            tmp_path / "overlay",
            fsl_dir=str(tmp_path / "fsl"),
        )


def test_brain_overlay_rejects_missing_bet_mask(tmp_path, monkeypatch):
    reference, candidate, pair = _inputs(tmp_path)
    work = tmp_path / "overlay"
    work.mkdir()
    (work / "candidate_brain_mask.nii.gz").write_bytes(b"stale mask")

    def fake_run(command, timeout):
        shutil.copy2(candidate, Path(command[2]))

    monkeypatch.setattr("utils.interactive_identity._run", fake_run)
    with pytest.raises(InteractiveOverlayError, match="brain image and its mask"):
        prepare_brain_overlay(
            reference,
            candidate,
            pair,
            work,
            fsl_dir=str(tmp_path / "fsl"),
        )


def test_t1_windowing_uses_full_head_p99_and_otsu(tmp_path):
    reference = tmp_path / "reference.nii.gz"
    candidate = tmp_path / "candidate.nii.gz"
    registered = tmp_path / "registered.nii.gz"
    mask_path = tmp_path / "mask.nii.gz"
    reference_data = np.zeros((16, 16, 16), dtype=np.float32)
    reference_data[:, :, :] = np.arange(1, 4097, dtype=np.float32).reshape(16, 16, 16)
    reference_data.flat[-1] = 10000  # Sparse outlier must not determine the window.
    candidate_data = reference_data * 2
    nib.save(nib.Nifti1Image(reference_data, np.eye(4)), reference)
    nib.save(nib.Nifti1Image(candidate_data, np.eye(4)), candidate)
    brain_data = np.zeros((16, 16, 16), dtype=np.float32)
    brain_data[:8] = 100
    brain_data[8:] = 300
    mask = np.ones((16, 16, 16), dtype=np.uint8)
    nib.save(nib.Nifti1Image(brain_data, np.eye(4)), registered)
    nib.save(nib.Nifti1Image(mask, np.eye(4)), mask_path)

    result = derive_t1_windowing(reference, candidate, registered, mask_path)
    assert result["background_min"] == 0
    assert result["background_max"] == pytest.approx(
        float(np.percentile(reference_data[reference_data > 0], 99))
    )
    assert result["overlay_max"] == pytest.approx(
        float(np.percentile(candidate_data[candidate_data > 0], 99))
    )
    assert 100 < result["overlay_min"] < 300
    assert "Otsu" in result["method"]
