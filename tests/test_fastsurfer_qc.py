"""Stage-2a tests for the FastSurfer QC verdict.

Everything is synthetic; no real subject directory, stats file or cluster is
touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_qc as qc  # noqa: E402


def _codes(exc) -> set:
    return set(exc.codes)


def _stats(cortex="450000.0", thickness="2.5", unit="mm^3", thickness_unit="mm"):
    return (
        f"# Measure CortexVol, CortexVol, {cortex}, {unit}\n"
        f"# Measure MeanThickness, MeanThickness, {thickness}, {thickness_unit}\n"
    )


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------


def test_qc_passes_for_an_in_range_final_output():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats()},
        surf_complete=True,
    )
    assert report.status == qc.QC_PASS
    assert report.act_hsvs_ready is True


def test_qc_missing_file_fails():
    present = [name for name in qc.HSVS_FINAL_FILES if name != "surf/lh.white"]
    report = qc.evaluate_fastsurfer_qc(
        stage="final", present_files=present, surf_complete=True
    )
    assert report.status == qc.QC_FAIL
    assert report.act_hsvs_ready is False
    assert "surf/lh.white" in report.missing_files


def test_qc_parse_failure_fails():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": "# Measure CortexVol, x\n"},
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL
    assert any(finding.code == "qc_parse_failed" for finding in report.findings)


def test_qc_non_finite_value_fails():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(cortex="nan")},
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL
    assert any(finding.code == "qc_non_finite" for finding in report.findings)


def test_qc_missing_unit_fails():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={
            "stats/lh.aparc.DKTatlas.mapped.stats": _stats(unit="")
        },
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL
    assert any(finding.code == "qc_unit_missing" for finding in report.findings)


def test_qc_missing_thickness_unit_fails():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={
            "stats/lh.aparc.DKTatlas.mapped.stats": _stats(thickness_unit="")
        },
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL
    assert any(finding.code == "qc_unit_missing" for finding in report.findings)


def test_qc_cortex_volume_out_of_range_is_review_only():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(cortex="900000.0")},
        surf_complete=True,
    )
    assert report.status == qc.QC_REVIEW
    finding = next(
        item for item in report.findings if item.code == "qc_cortex_volume_out_of_range"
    )
    assert finding.severity == qc.QC_REVIEW
    assert report.act_hsvs_ready is True


def test_qc_low_cortex_volume_is_review_only():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(cortex="100000.0")},
        surf_complete=True,
    )
    assert report.status == qc.QC_REVIEW


def test_qc_mean_thickness_out_of_range_is_review_only():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(thickness="4.2")},
        surf_complete=True,
    )
    assert report.status == qc.QC_REVIEW
    assert any(
        item.code == "qc_mean_thickness_out_of_range" for item in report.findings
    )


def test_qc_unexpected_unit_fails():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(unit="cm^3")},
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL
    assert any(item.code == "qc_unit_unexpected" for item in report.findings)


def test_qc_is_not_act_hsvs_ready_before_the_surface_stage():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats()},
        surf_complete=False,
    )
    assert report.status == qc.QC_PASS
    assert report.act_hsvs_ready is False


def test_qc_seg_stage_uses_the_intermediate_set():
    report = qc.evaluate_fastsurfer_qc(
        stage="seg", present_files=qc.SEG_INTERMEDIATE_FILES
    )
    assert report.status == qc.QC_PASS
    assert report.required_files == qc.SEG_INTERMEDIATE_FILES
    assert report.act_hsvs_ready is False


def test_qc_caller_may_add_required_files():
    extra = tuple(qc.HSVS_FINAL_FILES) + ("scripts/recon-all.log",)
    report = qc.evaluate_fastsurfer_qc(
        stage="final", present_files=extra, required_files=extra, surf_complete=True
    )
    assert report.status == qc.QC_PASS
    assert report.act_hsvs_ready is True


def test_qc_refuses_a_shrunk_required_set():
    shrunk = tuple(qc.HSVS_FINAL_FILES[:-1])
    with pytest.raises(qc.WorkflowRefused) as excinfo:
        qc.evaluate_fastsurfer_qc(
            stage="final", present_files=qc.HSVS_FINAL_FILES, required_files=shrunk
        )
    assert "qc_required_files_reduced" in _codes(excinfo.value)


def test_qc_act_hsvs_ready_always_needs_the_default_set():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=[name for name in qc.HSVS_FINAL_FILES if name != "surf/rh.pial"],
        surf_complete=True,
    )
    assert report.act_hsvs_ready is False


def test_qc_accepts_numeric_stats_values():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_values={"CortexVol": 450000.0, "MeanThickness": 2.5},
        surf_complete=True,
    )
    assert report.status == qc.QC_PASS


def test_qc_rejects_a_non_numeric_stats_value():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_values={"CortexVol": "not-a-number"},
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL


def test_qc_rejects_a_non_finite_stats_value():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_values={"MeanThickness": float("inf")},
        surf_complete=True,
    )
    assert report.status == qc.QC_FAIL


def test_qc_review_never_excludes_a_subject():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_texts={"stats/lh.aparc.DKTatlas.mapped.stats": _stats(thickness="9.9")},
        surf_complete=True,
    )
    assert report.status == qc.QC_REVIEW
    assert all(finding.severity != qc.QC_FAIL for finding in report.findings)


def test_qc_ranges_are_documented_as_operational():
    assert qc.CORTEX_VOLUME_RANGE_ML == (200.0, 650.0)
    assert qc.MEAN_THICKNESS_RANGE_MM == (1.5, 3.5)
    doc = (REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_qc.py").read_text(
        encoding="utf-8"
    )
    assert "operational review range" in doc
    assert "not a biological cut-off" in doc.lower() or "NOT a biological cut-off" in doc
    assert "OUTPUT_FILES.html" in doc


def test_qc_docstring_states_the_missing_local_cross_check():
    doc = (REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_qc.py").read_text(
        encoding="utf-8"
    )
    assert "was **not** available" in doc or "was not available" in doc


# ---------------------------------------------------------------------------
# Stats parsing
# ---------------------------------------------------------------------------


def test_parse_stats_measures_reads_name_value_unit():
    measures = qc.parse_stats_measures("# Measure CortexVol, CortexVol, 450000.0, mm^3\n")
    assert measures["CortexVol"]["value"] == 450000.0
    assert measures["CortexVol"]["unit"] == "mm^3"


def test_parse_stats_measures_refuses_a_malformed_line():
    with pytest.raises(qc.WorkflowRefused) as excinfo:
        qc.parse_stats_measures("# Measure CortexVol, CortexVol, , \n")
    assert "qc_parse_failed" in _codes(excinfo.value) or (
        "qc_unit_missing" in _codes(excinfo.value)
    )


def test_parse_stats_measures_refuses_a_missing_unit():
    with pytest.raises(qc.WorkflowRefused) as excinfo:
        qc.parse_stats_measures("# Measure CortexVol, CortexVol, 1.0,\n")
    assert "qc_unit_missing" in _codes(excinfo.value)


def test_parse_stats_measures_refuses_a_non_finite_value():
    with pytest.raises(qc.WorkflowRefused) as excinfo:
        qc.parse_stats_measures("# Measure CortexVol, CortexVol, inf, mm^3\n")
    assert "qc_non_finite" in _codes(excinfo.value)


def test_parse_stats_measures_ignores_non_measure_lines():
    measures = qc.parse_stats_measures(
        "# Hemisphere lh\n# Table of per cortical parcellation statistics\n"
    )
    assert measures == {}


# ---------------------------------------------------------------------------
# Local helpers
# ---------------------------------------------------------------------------


def test_local_qc_helpers_read_a_subject_directory(tmp_path):
    for name in qc.HSVS_FINAL_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_stats() if name.startswith("stats/") else "x", encoding="utf-8")
    assert "surf/lh.white" in qc.list_subject_files(tmp_path)
    texts = qc.read_subject_stats(tmp_path)
    assert "stats/aseg.stats" in texts


def test_local_qc_helpers_refuse_a_missing_directory(tmp_path):
    with pytest.raises(qc.WorkflowRefused) as excinfo:
        qc.list_subject_files(tmp_path / "absent")
    assert "qc_missing_file" in _codes(excinfo.value)


def test_qc_ignores_a_measure_it_does_not_evaluate():
    report = qc.evaluate_fastsurfer_qc(
        stage="final",
        present_files=qc.HSVS_FINAL_FILES,
        stats_values={"SomethingElse": 1.0},
        surf_complete=True,
    )
    assert report.status == qc.QC_PASS
    assert report.findings == ()
