"""Duplicate-session detection for the T1 identity gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from utils import t1_identity
from utils.t1_identity import IdentityPair, _session_from_reference, evaluate_identity


def _pair(score: float, reference: Path) -> IdentityPair:
    return IdentityPair(
        new_t1="/tmp/new_t1.nii.gz",
        reference_t1=str(reference),
        score=score,
        status="computed",
    )


def test_session_from_reference_reads_bids_filename():
    reference = Path("bids/sub-921/ses-02/anat/sub-921_ses-02_run-01_T1w.nii.gz")
    assert _session_from_reference(reference) == "ses-02"


def test_session_from_reference_reads_job_directory(tmp_path):
    job_dir = tmp_path / "jobs" / "20261121-000000-abcdef"
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_text(json.dumps({"session": "ses-01"}), encoding="utf-8")
    reference = job_dir / "nifti" / "series-002" / "t1_mprage.nii.gz"
    assert _session_from_reference(reference) == "ses-01"


def test_session_from_reference_returns_empty_when_unknown(tmp_path):
    assert _session_from_reference(tmp_path / "unknown.nii.gz") == ""


def _evaluate(monkeypatch, score, reference, target_session):
    monkeypatch.setattr(t1_identity, "find_existing_t1", lambda *a, **k: [reference])
    monkeypatch.setattr(
        t1_identity, "compare_t1", lambda *a, **k: _pair(score, reference)
    )
    return evaluate_identity(
        [Path("/tmp/new_t1.nii.gz")],
        Path("/tmp/bids"),
        "sub-921",
        Path("/tmp/work"),
        fsl_dir="/tmp/fsl",
        target_session=target_session,
    )


def test_identical_t1_from_other_session_fails(monkeypatch):
    reference = Path("/tmp/bids/sub-921/ses-01/anat/sub-921_ses-01_run-01_T1w.nii.gz")
    result = _evaluate(monkeypatch, 2.0, reference, "ses-02")
    assert result.status == "fail"
    assert "duplicate" in result.reason.lower()
    assert "ses-01" in result.reason


def test_identical_t1_within_same_session_is_not_duplicate(monkeypatch):
    reference = Path("/tmp/bids/sub-921/ses-02/anat/sub-921_ses-02_run-01_T1w.nii.gz")
    result = _evaluate(monkeypatch, 2.0, reference, "ses-02")
    assert result.status == "pass"


def test_normal_longitudinal_score_still_passes(monkeypatch):
    reference = Path("/tmp/bids/sub-921/ses-01/anat/sub-921_ses-01_run-01_T1w.nii.gz")
    result = _evaluate(monkeypatch, 1.31, reference, "ses-02")
    assert result.status == "pass"
