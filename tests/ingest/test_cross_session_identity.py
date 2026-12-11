"""Historical all-pairs cross-session T1 checks."""

from __future__ import annotations

import nibabel as nib
import numpy as np

from utils import cross_session_identity
from utils.t1_identity import IdentityPair
from utils.cross_session_identity import evaluate_cross_session_t1


def test_cross_session_compares_all_run_combinations(monkeypatch, tmp_path):
    for session in ("ses-01", "ses-02"):
        anat = tmp_path / "sub-902" / session / "anat"
        anat.mkdir(parents=True)
        for run in ("01", "02"):
            path = anat / f"sub-902_{session}_run-{run}_T1w.nii.gz"
            nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), str(path))
    monkeypatch.setattr(
        cross_session_identity,
        "compare_t1",
        lambda new, ref, work, **kwargs: IdentityPair(
            new_t1=str(new), reference_t1=str(ref), score=1.31, status="computed"
        ),
    )
    result = evaluate_cross_session_t1(tmp_path, "sub-902", tmp_path / "work", "/tmp/fsl")
    assert result["status"] == "pass"
    assert len(result["session_pairs"]) == 1
    assert len(result["session_pairs"][0]["pairs"]) == 4
    assert result["session_pairs"][0]["best_score"] == 1.31
