"""Within-session pre-commit similarity planning and results."""

from __future__ import annotations

from utils import within_session_identity
from utils.t1_identity import IdentityPair
from utils.within_session_identity import (
    build_within_session_plan,
    evaluate_within_session_similarity,
)


def _entry(number, suffix, task=""):
    return {
        "series_number": number,
        "description": f"{suffix}-{number}",
        "primary_output": {"nifti": f"/tmp/{suffix}-{number}.nii.gz"},
        "mapping": {
            "action": "include",
            "suffix": suffix,
            "task": task,
            "target_path": f"sub-902/ses-01/{suffix}-{number}",
        },
    }


def test_similarity_interpretation_labels():
    from utils.within_session_identity import interpret_similarity

    assert "Supports same participant" in interpret_similarity(1.2, modality="T1w")
    assert "Borderline" in interpret_similarity(1.1, modality="T1w")
    assert "Low" in interpret_similarity(1.05, modality="T1w")
    assert "duplicate" in interpret_similarity(2.0, modality="T1w")
    assert "not yet calibrated" in interpret_similarity(
        1.5, modality="b0", kind="same_modality"
    )
    assert "no threshold" in interpret_similarity(
        1.04, modality="b0-T1w", kind="cross_modality"
    )


def test_bids_series_reconstruction(tmp_path):
    from utils.within_session_identity import series_from_bids_session
    import nibabel as nib
    import numpy as np
    import json

    func = tmp_path / "sub-902" / "ses-01" / "func"
    func.mkdir(parents=True)
    path = func / "sub-902_ses-01_task-rest_bold.nii.gz"
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2, 2)), np.eye(4)), str(path))
    path.with_suffix("").with_suffix(".json").write_text(
        json.dumps({"SeriesDescription": "ep2d_bold_Rest", "SeriesNumber": 12})
    )
    series = series_from_bids_session(tmp_path, "sub-902", "ses-01")
    assert len(series) == 1
    assert series[0]["mapping"]["suffix"] == "bold"
    assert series[0]["mapping"]["task"] == "rest"


def test_plan_prioritizes_same_modality_and_representative_cross_modality():
    series = [
        _entry(1, "T1w"), _entry(2, "T1w"), _entry(3, "T2w"),
        _entry(4, "bold", "rest"), _entry(5, "bold", "rest"),
        _entry(6, "dwi"), _entry(7, "dwi"), _entry(8, "dwi"),
    ]
    plan = build_within_session_plan(series)
    same = [item for item in plan if item["kind"] == "same_modality"]
    cross = [item for item in plan if item["kind"] == "cross_modality"]
    assert len(same) == 4  # T1 pair, one BOLD pair, two DWI pairs
    assert len(cross) == 3  # T2, representative BOLD, representative b0
    assert {item["modality"] for item in same} == {"T1w", "BOLD-rest", "b0"}


def test_evaluation_records_scores_without_hard_fail(monkeypatch, tmp_path):
    series = [_entry(1, "T1w"), _entry(2, "T1w")]
    monkeypatch.setattr(
        within_session_identity,
        "prepare_verification_volume",
        lambda path, work: path,
    )
    monkeypatch.setattr(
        within_session_identity,
        "compare_t1",
        lambda new, ref, work, **kwargs: IdentityPair(
            new_t1=str(new), reference_t1=str(ref), score=1.55, status="computed"
        ),
    )
    result = evaluate_within_session_similarity(series, tmp_path, "/tmp/fsl")
    assert result["status"] == "computed"
    assert result["computed_pairs"] == 1
    assert result["pairs"][0]["score"] == 1.55
    assert "No hard-fail threshold" in result["interpretation"]
