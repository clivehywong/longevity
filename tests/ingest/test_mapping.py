"""Unit tests for BIDS mapping rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from utils.bids_mapping import Ruleset, apply_non_bids_exclusions, map_series


REPO_ROOT = Path(__file__).resolve().parents[2]
RULES = REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml"


def _series(number, description, uid, image_type=None, pe=None):
    return {
        "series_uid": uid,
        "series_number": number,
        "description": description,
        "protocol": description,
        "modality": "MR",
        "image_type": image_type or ["ORIGINAL", "MAGNITUDE"],
        "dicom_count": 1,
        "outputs": [
            {
                "nifti": f"/tmp/{uid}.nii.gz",
                "json": "",
                "sidecar": {"PhaseEncodingDirection": pe} if pe else {},
            }
        ],
    }


@pytest.fixture(scope="module")
def ruleset():
    return Ruleset.load(RULES)


def test_longevity_mapping_targets(ruleset, tmp_path):
    series = [
        _series(6, "t1_mprage_sag_p4_0.9iso", "t1a"),
        _series(10, "t1_mprage_sag_p4_0.9iso", "t1b"),
        _series(14, "t2_space_sag_iso_p4_2X2", "t2"),
        _series(17, "ep2d_bold_s6_Rest_Video", "bold", ["ORIGINAL", "FMRI"]),
        _series(19, "DistortionMap_AP", "ap", pe="i-"),
        _series(20, "DistortionMap_PA", "pa", pe="j"),
        _series(21, "ep2d_diff_acc6_4sh_1.7_PA", "dwi4", ["ORIGINAL", "DIFFUSION"]),
        _series(29, "ep2d_diff_acc6_3sh_1.7_PA", "dwi3", ["ORIGINAL", "DIFFUSION"]),
        _series(39, "ep2d_diff_acc6_2sh_1.7_PA", "dwi2", ["ORIGINAL", "DIFFUSION"]),
        _series(47, "ep2d_diff_acc6_1sh_1.7_PA", "dwi1", ["ORIGINAL", "DIFFUSION"]),
        _series(37, "ep2d_diff_acc6_6b0_1.7_AP", "b0", ["ORIGINAL", "DIFFUSION"]),
        _series(5, "SAG TRUFISP", "loc"),
    ]
    result = map_series(series, ruleset, "sub-933", "ses-01", tmp_path)
    by_uid = {item["series_uid"]: item for item in result["series"]}

    assert by_uid["t1a"]["target_path"].endswith("run-01_T1w")
    assert by_uid["t1b"]["target_path"].endswith("run-02_T1w")
    assert by_uid["t2"]["target_path"].endswith("_T2w")
    assert by_uid["bold"]["target_path"].endswith("task-rest_bold")
    assert by_uid["ap"]["target_path"].endswith("dir-AP_epi")
    assert by_uid["pa"]["target_path"].endswith("dir-PA_epi")
    # Run label must follow shell count, not series order.
    assert by_uid["dwi4"]["target_path"].endswith("run-04_dwi")
    assert by_uid["dwi3"]["target_path"].endswith("run-03_dwi")
    assert by_uid["dwi2"]["target_path"].endswith("run-02_dwi")
    assert by_uid["dwi1"]["target_path"].endswith("run-01_dwi")
    assert by_uid["b0"]["target_path"].endswith("run-b0PA_dwi")
    assert by_uid["loc"]["action"] == "exclude"
    assert result["expected_ok"] is True


def test_duplicate_target_is_flagged(ruleset, tmp_path):
    series = [
        _series(14, "t2_space_sag_iso_p4_2X2", "t2a"),
        _series(15, "t2_space_sag_iso_p4_2X2", "t2b"),
    ]
    result = map_series(series, ruleset, "sub-902", "ses-01", tmp_path)
    actions = [item["action"] for item in result["series"]]
    assert "review" in actions
    assert any("Duplicate BIDS target" in item.get("reason", "") for item in result["series"])


def test_scanner_reports_and_derived_dwi_are_excluded(ruleset, tmp_path):
    series = [
        _series(90, "PhoenixZIPReport", "report"),
        _series(91, "AAHead_Scout_64ch-head-coil", "scout"),
        _series(92, "ep2d_diff_acc6_4sh_1.7_PA_ADC", "adc"),
        _series(93, "ep2d_diff_acc6_4sh_1.7_PA_TENSOR", "tensor"),
    ]
    result = map_series(series, ruleset, "sub-902", "ses-01", tmp_path)
    assert all(item["action"] == "exclude" for item in result["series"])


def test_derived_b0_rule_does_not_exclude_raw_b0(ruleset, tmp_path):
    series = [
        _series(94, "ep2d_diff_acc6_4sh_1.7_PA_B0", "derived_b0"),
        _series(95, "ep2d_diff_acc6_6b0_1.7_AP", "raw_b0"),
    ]
    result = map_series(series, ruleset, "sub-902", "ses-01", tmp_path)
    by_uid = {item["series_uid"]: item for item in result["series"]}
    assert by_uid["derived_b0"]["action"] == "exclude"
    assert by_uid["raw_b0"]["action"] == "include"


def test_existing_pending_exclusions_do_not_override_ra_decisions(ruleset):
    derived = _series(92, "ep2d_diff_acc6_4sh_1.7_PA_FA", "fa")
    derived["mapping"] = {"action": "review"}
    intentional = _series(93, "PhoenixZIPReport", "report")
    intentional["mapping"] = {"action": "include"}
    raw = _series(94, "ep2d_diff_acc6_4sh_1.7_PA", "raw")
    raw["mapping"] = {"action": "review"}
    changed = apply_non_bids_exclusions([derived, intentional, raw], ruleset)
    assert changed == 1
    assert derived["mapping"]["action"] == "exclude"
    assert intentional["mapping"]["action"] == "include"
    assert raw["mapping"]["action"] == "review"


def test_unknown_series_requires_review(ruleset, tmp_path):
    series = [_series(99, "something_unknown", "x")]
    result = map_series(series, ruleset, "sub-902", "ses-01", tmp_path)
    assert result["series"][0]["action"] == "review"
