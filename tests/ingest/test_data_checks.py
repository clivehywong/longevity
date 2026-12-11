"""Tests for DICOM identity and consistency checks."""

from __future__ import annotations

from utils.data_checks import evaluate_dicom_checks


def _series(**overrides):
    item = {
        "series_number": 6,
        "description": "t1_mprage",
        "identity_hash": "hash-a",
        "patient_id": "902",
        "study_uid": "study-a",
        "instance_numbers": [1, 2, 3],
    }
    item.update(overrides)
    return item


def test_consistent_patient_passes():
    result = evaluate_dicom_checks([_series()], "sub-902")
    assert result["status"] == "pass"
    assert result["subject_id_match"] is True
    assert result["identity_hashes"] == ["hash-a"]


def test_mixed_patient_identities_fail():
    result = evaluate_dicom_checks(
        [_series(), _series(series_number=10, identity_hash="hash-b")],
        "sub-902",
    )
    assert result["status"] == "fail"
    assert result["patient_identity_count"] == 2


def test_patient_id_mismatch_fails():
    result = evaluate_dicom_checks([_series(patient_id="903")], "sub-902")
    assert result["status"] == "fail"
    assert result["subject_id_match"] is False


def test_instance_gap_warns():
    result = evaluate_dicom_checks([_series(instance_numbers=[1, 2, 4])], "sub-902")
    assert result["status"] == "warn"
    assert result["instance_gaps"]
