"""Sequence-level protocol checks for pending and committed sessions."""

from __future__ import annotations

import json
from pathlib import Path

import nibabel as nib
import numpy as np

from utils.bids_mapping import Ruleset
from utils.protocol_checks import (
    evaluate_bids_protocol,
    evaluate_job_protocol,
    protocol_summary_rows,
)


def _ruleset(protocol=None):
    return Ruleset(
        version=1,
        default_task="rest",
        phase_encoding_policy="warn",
        strict_expected=False,
        expected={"task-rest_bold": 1},
        rules=[],
        protocol=protocol or {"sequences": {"task-rest_bold": {"volumes": 750}}},
    )


def _job_payload(volumes=750):
    return {
        "mapping_summary": {"missing": {}, "extra": {}},
        "series": [
            {
                "description": "ep2d_bold_s6_REST FIXATION",
                "mapping": {
                    "action": "include",
                    "label": "task-rest_bold",
                    "target_path": "sub-902/ses-01/func/sub-902_ses-01_task-rest_bold",
                    "primary_output": {
                        "info": {"volumes": volumes, "shape": [90, 90, 60, volumes]},
                        "sidecar": {},
                    },
                },
            }
        ],
    }


def test_project_protocol_pages_reflect_different_sequences():
    root = Path(__file__).resolve().parents[2]
    longevity = protocol_summary_rows(
        Ruleset.load(root / "neuconn_app/config/ingest_rules_longevity.yaml")
    )
    loneliness = protocol_summary_rows(
        Ruleset.load(root / "neuconn_app/config/ingest_rules_loneliness.yaml")
    )
    longevity_labels = {row["BIDS label"] for row in longevity}
    loneliness_labels = {row["BIDS label"] for row in loneliness}
    assert "dwi" in longevity_labels
    assert "task-task_bold" not in longevity_labels
    assert "task-task_bold" in loneliness_labels
    assert "dwi" not in loneliness_labels
    assert any(row["Required runs"] == 5 for row in longevity if row["BIDS label"] == "dwi")
    assert any("750 volumes" in row["Checks"] for row in loneliness)


def test_matching_job_protocol_passes():
    result = evaluate_job_protocol(_job_payload(), _ruleset())
    assert result["status"] == "pass"
    assert result["issues"] == []


def test_job_volume_mismatch_has_structured_code():
    result = evaluate_job_protocol(_job_payload(volumes=746), _ruleset())
    issue = next(i for i in result["issues"] if i["code"] == "sequence_volume_mismatch")
    assert issue["severity"] == "fail"
    assert issue["expected"] == 750
    assert issue["observed"] == 746


def test_job_missing_and_extra_series_are_categorized():
    payload = _job_payload()
    payload["mapping_summary"] = {"missing": {"T2w": 1}, "extra": {"task-task_bold": 1}}
    result = evaluate_job_protocol(payload, _ruleset())
    codes = {issue["code"] for issue in result["issues"]}
    assert "protocol_series_missing" in codes
    assert "protocol_series_extra" in codes


def test_bids_volume_and_gradient_checks(tmp_path):
    bids = tmp_path / "bids"
    func = bids / "sub-902" / "ses-01" / "func"
    func.mkdir(parents=True)
    data = np.zeros((2, 2, 2, 3), dtype=np.int16)
    bold = func / "sub-902_ses-01_task-rest_bold.nii.gz"
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(bold))
    bold.with_suffix("").with_suffix(".json").write_text("{}", encoding="utf-8")

    rules = _ruleset({"sequences": {"task-rest_bold": {"volumes": 3}}})
    result = evaluate_bids_protocol(bids, "sub-902", "ses-01", rules)
    assert result["status"] == "pass"


def test_bids_missing_dwi_gradients_fail(tmp_path):
    bids = tmp_path / "bids"
    dwi_dir = bids / "sub-902" / "ses-01" / "dwi"
    dwi_dir.mkdir(parents=True)
    data = np.zeros((2, 2, 2, 3), dtype=np.int16)
    path = dwi_dir / "sub-902_ses-01_run-01_dwi.nii.gz"
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))
    path.with_suffix("").with_suffix(".json").write_text("{}", encoding="utf-8")
    rules = Ruleset(
        version=1,
        default_task="rest",
        phase_encoding_policy="warn",
        strict_expected=False,
        expected={},
        rules=[],
        protocol={"dwi": {"require_gradients": True}},
    )
    result = evaluate_bids_protocol(bids, "sub-902", "ses-01", rules)
    codes = [issue["code"] for issue in result["issues"]]
    assert codes.count("dwi_gradient_missing") == 2
    assert result["status"] == "fail"


def test_bids_matching_dwi_gradients_pass(tmp_path):
    bids = tmp_path / "bids"
    dwi_dir = bids / "sub-902" / "ses-01" / "dwi"
    dwi_dir.mkdir(parents=True)
    data = np.zeros((2, 2, 2, 3), dtype=np.int16)
    path = dwi_dir / "sub-902_ses-01_run-01_dwi.nii.gz"
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))
    path.with_suffix("").with_suffix(".json").write_text("{}", encoding="utf-8")
    path.with_suffix("").with_suffix(".bval").write_text("0 1000 2000\n", encoding="utf-8")
    path.with_suffix("").with_suffix(".bvec").write_text(
        "0 1 0\n1 0 0\n0 0 1\n", encoding="utf-8"
    )
    rules = Ruleset(
        version=1,
        default_task="rest",
        phase_encoding_policy="warn",
        strict_expected=False,
        expected={},
        rules=[],
        protocol={"dwi": {"require_gradients": True}},
    )
    result = evaluate_bids_protocol(bids, "sub-902", "ses-01", rules)
    assert result["status"] == "pass"
