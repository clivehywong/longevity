"""Focused tests for the read-only custom-run discovery and panel (Stage 3).

Synthetic run directories only.  The tests prove that contrast names are
discovered from the run itself (never hardcoded), that the statistic / df /
group counts / failure counts / correction scope are read from the run
metadata, and that a legacy randomise / LMM directory is never reported as a
custom run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_custom_run_results import (  # noqa: E402
    discover_custom_runs,
    load_run_summary,
    render_custom_run_panel,
)
from neuconn_app.utils.group_voxel_run import RUN_LAYOUT_VERSION  # noqa: E402


def write_run(
    root: Path,
    name: str,
    *,
    contrasts: tuple[str, ...] = ("walking_vs_control",),
    estimator: str = "mixedlm",
    statistic: str = "wald_ratio_df_corrected",
    layout: str = RUN_LAYOUT_VERSION,
    status: str | None = "ok",
    inference: str | None = None,
    inference_status: str | None = None,
    inference_failure_reason: str | None = None,
    execution_summary: dict | None = None,
) -> Path:
    run_dir = root / name
    run_dir.mkdir(parents=True, exist_ok=True)
    status_payload: dict = {
        "run_layout_version": layout,
        "model_hash": "model-hash",
        "n_valid": 100,
        "n_invalid": 4,
    }
    if status is not None:
        status_payload["status"] = status
    if inference is not None:
        status_payload["inference"] = inference
    if inference_status is not None:
        status_payload["inference_status"] = inference_status
    if inference_failure_reason is not None:
        status_payload["inference_failure_reason"] = inference_failure_reason
    (run_dir / "status.json").write_text(
        json.dumps(status_payload),
        encoding="utf-8",
    )
    if execution_summary is not None:
        (run_dir / "execution_summary.json").write_text(
            json.dumps(execution_summary),
            encoding="utf-8",
        )
    (run_dir / "validation.json").write_text(
        json.dumps(
            {
                "run_layout_version": layout,
                "estimator": estimator,
                "response_unit": "session",
                "hashes": {"model_hash": "model-hash", "cohort_hash": "cohort-hash"},
                "cohort_counts": {"n_subjects": 8, "n_rows": 16},
                "diagnostics": {"rank": 3},
                "residual_df_policy": {
                    "residual_df": None,
                    "df_rule": "between_within_random_intercept",
                },
                "failure_counts": {"singular_fit": 3, "boundary_fit": 1},
                "n_voxels": 104,
                "n_valid_voxels": 100,
                "n_excluded_voxels": 4,
                "exclusion_fraction": 4 / 104,
                "calibration_status": "NOT CALIBRATED",
                "engine_metadata": {
                    "statistic": statistic,
                    "statistic_scope": (
                        "downstream: this is the statistic behind the Z map "
                        "handed to FDR / pTFCE"
                    ),
                    "retained_asymptotic_statistic": "wald_ratio_asymptotic",
                    "retained_asymptotic_scope": (
                        "retained for information only; never handed to inference"
                    ),
                    "approximation_labels": ["parametric/analytic"],
                    "n_subjects": 8,
                    "n_subjects_by_group": {"Control": 4, "Walking": 4},
                    "rows_per_subject": {"sub-901": 2},
                    "random_effects": {"kind": "subject_intercept"},
                    "large_sample_warning": "retained raw asymptotic Wald ratio",
                },
            }
        ),
        encoding="utf-8",
    )
    for contrast in contrasts:
        contrast_dir = run_dir / "model_outputs" / contrast
        contrast_dir.mkdir(parents=True, exist_ok=True)
        (contrast_dir / "contrast_metadata.json").write_text(
            json.dumps(
                {
                    "name": contrast,
                    "statistic_name": "wald_ratio_asymptotic",
                    "statistic_scope": (
                        "retained raw asymptotic reference; NOT the map handed "
                        "to inference"
                    ),
                    "corrected_statistic_name": "wald_ratio_df_corrected",
                    "z_map_statistic": "wald_ratio_df_corrected",
                    "z_map_is": (
                        "wald_ratio_df_corrected: the Wald ratio referenced to a "
                        "t distribution with this contrast's between-within "
                        "degrees of freedom, converted to Z. The retained raw "
                        "asymptotic Wald ratio (wald_ratio_asymptotic) is NOT "
                        "the map handed to pTFCE / FDR."
                    ),
                    "z_asymptotic_retained": True,
                    "df": 21,
                    "df_class": "interaction",
                    "df_rule": "min(df_between, df_within)",
                    "small_df_warning": False,
                    "n_valid": 100,
                    "n_invalid": 4,
                    "interpretation": f"{contrast} sign",
                    "estimator": estimator,
                    "residual_df": None,
                    "ptfce_compatible": True,
                    "ptfce_path": "voxelwise_mixedlm_wald_ratio_df_corrected",
                }
            ),
            encoding="utf-8",
        )
        (contrast_dir / "zstat.nii.gz").write_bytes(b"")
        (contrast_dir / "inference_metadata.json").write_text(
            json.dumps(
                {
                    "contrast": contrast,
                    "method": "pTFCE (analytic / parametric GRF, one-sided)",
                    "correction_scope": (
                        "analytic / parametric GRF FWER within this single map; "
                        "NOT an empirical / permutation correction"
                    ),
                    "effective_mask_voxel_count": 100,
                    "brain_mask_voxel_count": 104,
                    "excluded_voxel_count": 4,
                }
            ),
            encoding="utf-8",
        )
    ptfce = run_dir / "ptfce_outputs" / f"{contrasts[0]}-positive"
    ptfce.mkdir(parents=True, exist_ok=True)
    (ptfce / "metadata.json").write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    return run_dir


def test_discovery_reports_only_custom_runs(tmp_path: Path) -> None:
    derivatives = tmp_path / "derivatives"
    write_run(derivatives, "custom_run")
    # a legacy directory must never be reported
    legacy = derivatives / "group" / "seed" / "2x2_mixed" / "randomise_outputs"
    legacy.mkdir(parents=True)
    (legacy / "status.json").write_text(
        json.dumps({"status": "ok", "run_layout_version": "legacy/1"}), encoding="utf-8"
    )
    runs = discover_custom_runs(derivatives)
    assert len(runs) == 1
    assert runs[0]["estimator"] == "mixedlm"
    assert runs[0]["contrasts"] == ["walking_vs_control"]


def test_discovery_of_a_missing_root_is_empty(tmp_path: Path) -> None:
    assert discover_custom_runs(tmp_path / "nope") == []


def test_contrast_names_are_dynamic(tmp_path: Path) -> None:
    derivatives = tmp_path / "derivatives"
    write_run(derivatives, "run_a", contrasts=("alpha_vs_beta", "gamma_vs_delta"))
    write_run(derivatives, "run_b", contrasts=("post_vs_pre",))
    runs = {Path(run["run_dir"]).name: run["contrasts"] for run in discover_custom_runs(derivatives)}
    assert runs["run_a"] == ["alpha_vs_beta", "gamma_vs_delta"]
    assert runs["run_b"] == ["post_vs_pre"]


def test_summary_reads_statistic_df_counts_and_scope(tmp_path: Path) -> None:
    run_dir = write_run(tmp_path / "derivatives", "custom_run")
    summary = load_run_summary(run_dir)
    assert summary["statistic"] == "wald_ratio_df_corrected"
    assert (
        summary["residual_df_policy"]["df_rule"]
        == "between_within_random_intercept"
    )
    assert summary["calibration_status"] == "NOT CALIBRATED"
    assert (
        summary["retained_asymptotic_statistic"] == "wald_ratio_asymptotic"
    )
    assert summary["n_subjects_by_group"] == {"Control": 4, "Walking": 4}
    assert summary["failure_counts"] == {"singular_fit": 3, "boundary_fit": 1}
    assert summary["n_valid_voxels"] == 100
    assert summary["n_excluded_voxels"] == 4
    assert summary["exclusion_fraction"] == pytest.approx(4 / 104)
    assert summary["large_sample_warning"]

    contrast = summary["contrasts"][0]
    assert contrast["name"] == "walking_vs_control"
    assert contrast["statistic_name"] == "wald_ratio_asymptotic"
    assert contrast["corrected_statistic_name"] == "wald_ratio_df_corrected"
    assert contrast["z_map_statistic"] == "wald_ratio_df_corrected"
    assert contrast["ptfce_compatible"] is True
    assert "NOT an empirical / permutation correction" in (
        contrast["inference"]["correction_scope"]
    )
    assert summary["ptfce_dirs"]


def test_summary_of_an_empty_run_is_safe(tmp_path: Path) -> None:
    run_dir = tmp_path / "derivatives" / "empty"
    run_dir.mkdir(parents=True)
    summary = load_run_summary(run_dir)
    assert summary["contrasts"] == []
    assert summary["ptfce_dirs"] == []
    assert summary["hashes"] == {}


def test_panel_is_read_only_and_renders(tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    derivatives = tmp_path / "derivatives"
    write_run(derivatives, "custom_run", contrasts=("dyn_one", "dyn_two"))

    def script(project_root: str, repo_root: str) -> None:
        import sys as _sys

        _sys.path.insert(0, repo_root)
        import streamlit as st

        from neuconn_app.utils.group_custom_run_results import (
            render_custom_run_panel as panel,
        )

        panel(project_root)

    at = AppTest.from_function(
        script, kwargs={"project_root": str(tmp_path), "repo_root": str(REPO_ROOT)}
    )
    at.run(timeout=60)
    assert not at.exception, at.exception
    # nothing was written by the panel
    assert sorted(p.name for p in derivatives.iterdir()) == ["custom_run"]
    assert not any(p.name.endswith(".tmp") for p in derivatives.rglob("*"))


def test_panel_reports_when_no_run_exists(tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    def script(project_root: str, repo_root: str) -> None:
        import sys as _sys

        _sys.path.insert(0, repo_root)
        from neuconn_app.utils.group_custom_run_results import (
            render_custom_run_panel as panel,
        )

        panel(project_root)

    at = AppTest.from_function(
        script, kwargs={"project_root": str(tmp_path), "repo_root": str(REPO_ROOT)}
    )
    at.run(timeout=60)
    assert not at.exception, at.exception


# ---------------------------------------------------------------------------
# Run status is read and rendered (ok / partial)
# ---------------------------------------------------------------------------


def test_summary_exposes_an_ok_run_status(tmp_path: Path) -> None:
    run_dir = write_run(
        tmp_path / "derivatives",
        "ok_run",
        status="ok",
        inference="fdr",
        inference_status="ok",
    )
    summary = load_run_summary(run_dir)
    assert summary["status"]["status"] == "ok"
    assert summary["status"]["inference"] == "fdr"
    assert summary["status"]["inference_status"] == "ok"
    assert "inference_failure_reason" not in summary["status"]


def test_summary_exposes_a_partial_failed_run_status(tmp_path: Path) -> None:
    run_dir = write_run(
        tmp_path / "derivatives",
        "failed_run",
        status="partial",
        inference="ptfce",
        inference_status="failed",
        inference_failure_reason="smoothest failed (exit 1)",
    )
    summary = load_run_summary(run_dir)
    assert summary["status"]["status"] == "partial"
    assert summary["status"]["inference_status"] == "failed"
    assert summary["status"]["inference_failure_reason"] == "smoothest failed (exit 1)"
    # a partial run is still discoverable: it must be visible, never hidden
    runs = discover_custom_runs(tmp_path / "derivatives")
    assert [Path(run["run_dir"]).name for run in runs] == ["failed_run"]


def test_summary_exposes_a_refused_inference_status(tmp_path: Path) -> None:
    run_dir = write_run(
        tmp_path / "derivatives",
        "refused_run",
        status="partial",
        inference="fdr",
        inference_status="refused",
        inference_failure_reason="0.3333 of the in-mask voxels failed to fit",
    )
    summary = load_run_summary(run_dir)
    assert summary["status"]["status"] == "partial"
    assert summary["status"]["inference_status"] == "refused"


def _panel_app(tmp_path: Path):
    from streamlit.testing.v1 import AppTest

    def script(project_root: str, repo_root: str) -> None:
        import sys as _sys

        _sys.path.insert(0, repo_root)
        from neuconn_app.utils.group_custom_run_results import (
            render_custom_run_panel as panel,
        )

        panel(project_root)

    at = AppTest.from_function(
        script, kwargs={"project_root": str(tmp_path), "repo_root": str(REPO_ROOT)}
    )
    at.run(timeout=60)
    return at


def _rendered_text(at) -> str:
    parts: list[str] = []
    for name in ("markdown", "warning", "json", "text", "caption", "info", "error"):
        for element in getattr(at, name, []):
            value = getattr(element, "value", None)
            if value is not None:
                parts.append(str(value))
    return "\n".join(parts)


def test_panel_renders_the_status_of_a_completed_run(tmp_path: Path) -> None:
    write_run(
        tmp_path / "derivatives",
        "ok_run",
        status="ok",
        inference="fdr",
        inference_status="ok",
        execution_summary={"pipeline_version": "group-voxel-pipeline/2", "contrasts": []},
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    rendered = _rendered_text(at)
    assert '"status": "ok"' in rendered
    assert '"inference_status": "ok"' in rendered
    warnings = [str(item.value) for item in at.warning]
    # a run with an execution summary AND a recorded inference status raises
    # neither the incompleteness nor the ambiguity warning
    assert not any("did not complete" in text for text in warnings)
    assert not any("cannot be confirmed" in text for text in warnings)


def test_panel_renders_a_failed_inference_and_its_reason(tmp_path: Path) -> None:
    write_run(
        tmp_path / "derivatives",
        "failed_run",
        status="partial",
        inference="ptfce",
        inference_status="failed",
        inference_failure_reason="smoothest failed (exit 1)",
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    rendered = _rendered_text(at)
    assert '"status": "partial"' in rendered
    assert '"inference_status": "failed"' in rendered
    assert "smoothest failed (exit 1)" in rendered
    assert any("did not complete" in str(w.value) for w in at.warning)


def test_panel_renders_a_refused_inference(tmp_path: Path) -> None:
    write_run(
        tmp_path / "derivatives",
        "refused_run",
        status="partial",
        inference="fdr",
        inference_status="refused",
        inference_failure_reason="0.3333 of the in-mask voxels failed to fit",
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    rendered = _rendered_text(at)
    assert '"inference_status": "refused"' in rendered
    assert "0.3333 of the in-mask voxels failed to fit" in rendered
    assert any("did not complete" in str(w.value) for w in at.warning)


def test_panel_stays_read_only_when_rendering_a_partial_run(tmp_path: Path) -> None:
    derivatives = tmp_path / "derivatives"
    run_dir = write_run(
        derivatives,
        "partial_run",
        status="partial",
        inference="ptfce",
        inference_status="failed",
        inference_failure_reason="pTFCE failed (exit 2)",
    )
    before = sorted(str(p.relative_to(derivatives)) for p in derivatives.rglob("*"))
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    after = sorted(str(p.relative_to(derivatives)) for p in derivatives.rglob("*"))
    assert before == after
    assert not any(p.name.endswith(".tmp") for p in derivatives.rglob("*"))
    assert (run_dir / "status.json").exists()


# ---------------------------------------------------------------------------
# Ambiguous completion: `status = "ok"` without the completion records
# ---------------------------------------------------------------------------


def _warnings(at) -> list[str]:
    return [str(item.value) for item in at.warning]


def test_panel_warns_when_an_ok_run_has_no_execution_summary(tmp_path: Path) -> None:
    """The hard-kill / status-write signature must be visible, not silent."""
    write_run(
        tmp_path / "derivatives",
        "ambiguous_run",
        status="ok",
        inference="fdr",
        inference_status="ok",
        # no execution_summary.json at all
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    warnings = _warnings(at)
    ambiguous = [text for text in warnings if "cannot be confirmed" in text]
    assert len(ambiguous) == 1, warnings
    assert "execution_summary.json" in ambiguous[0]
    # the ambiguity warning must not claim the run failed
    assert "did not complete" not in ambiguous[0]
    assert "not a statement that the run failed" in ambiguous[0]


def test_panel_warns_when_an_ok_run_never_recorded_an_inference_status(
    tmp_path: Path,
) -> None:
    write_run(
        tmp_path / "derivatives",
        "unrecorded_run",
        status="ok",
        inference="fdr",
        execution_summary={"pipeline_version": "group-voxel-pipeline/2"},
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    warnings = _warnings(at)
    ambiguous = [text for text in warnings if "cannot be confirmed" in text]
    assert len(ambiguous) == 1, warnings
    assert "inference status was never recorded" in ambiguous[0]
    assert "did not complete" not in ambiguous[0]


def test_panel_names_both_missing_completion_records(tmp_path: Path) -> None:
    write_run(tmp_path / "derivatives", "bare_run", status="ok")
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    ambiguous = [text for text in _warnings(at) if "cannot be confirmed" in text]
    assert len(ambiguous) == 1
    assert "execution_summary.json" in ambiguous[0]
    assert "inference status was never recorded" in ambiguous[0]


def test_a_partial_run_keeps_its_incompleteness_warning_only(tmp_path: Path) -> None:
    write_run(
        tmp_path / "derivatives",
        "partial_run",
        status="partial",
        inference="ptfce",
        inference_status="failed",
        inference_failure_reason="pTFCE failed (exit 2)",
    )
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    warnings = _warnings(at)
    assert any("did not complete" in text for text in warnings)
    # the ambiguity warning belongs to `status = "ok"` runs only
    assert not any("cannot be confirmed" in text for text in warnings)


def test_a_run_without_a_status_key_is_not_warned_about(tmp_path: Path) -> None:
    """A status.json without `status` carries no completion claim to doubt."""
    write_run(tmp_path / "derivatives", "legacy_run", status=None)
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    warnings = _warnings(at)
    assert not any("cannot be confirmed" in text for text in warnings)
    assert not any("did not complete" in text for text in warnings)


def test_the_ambiguity_warning_is_read_only(tmp_path: Path) -> None:
    derivatives = tmp_path / "derivatives"
    write_run(derivatives, "ambiguous_run", status="ok")
    before = sorted(str(p.relative_to(derivatives)) for p in derivatives.rglob("*"))
    at = _panel_app(tmp_path)
    assert not at.exception, at.exception
    after = sorted(str(p.relative_to(derivatives)) for p in derivatives.rglob("*"))
    assert before == after
    assert not any(p.name.endswith(".tmp") for p in derivatives.rglob("*"))
