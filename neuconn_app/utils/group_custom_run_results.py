"""Read-only discovery and display of custom voxelwise group-model runs.

This is a **dedicated read-only panel**, not a migration of the legacy viewer:
custom model outputs are never forced into the legacy ``randomise_outputs`` /
``lmm_outputs`` trees and are never rendered as a fake randomise ``corrp``
report.  Everything shown here is read from the run's own metadata:

* the contrast names are discovered from ``model_outputs/`` (never hardcoded);
* the statistic type (``wald_ratio_df_corrected`` / ``ols_t`` / ``pooled_t``),
  the reference distribution and the degrees of freedom come from the run
  metadata;
* the panel states explicitly **which statistic produced the Z map that
  reached inference** (``z_map_statistic``) and that the retained raw
  asymptotic Wald ratio is never the map handed to FDR / pTFCE;
* the per-group subject counts, the excluded-voxel counts and the correction
  scope come from ``validation.json`` / ``inference_metadata.json``;
* the run status (``status``, ``inference``, ``inference_status`` and, when the
  inference step failed or was refused, ``inference_failure_reason``) is read
  from the run's own ``status.json`` and rendered whenever it is present, so a
  ``partial`` run can never read back as a completed one;
* a run whose ``status.json`` says ``ok`` but which has **no**
  ``execution_summary.json`` or **no** recorded ``inference_status`` is shown
  with an explicit "completion cannot be confirmed" warning.  That is the
  detectable signature of an interrupted run or of a status write that did not
  complete; the panel states the ambiguity and never claims the run failed.

Nothing here writes, deletes or re-runs anything.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .group_voxel_run import MODEL_OUTPUTS_DIR, PTFCE_OUTPUTS_DIR, RUN_LAYOUT_VERSION

__all__ = [
    "discover_custom_runs",
    "load_run_summary",
    "render_custom_run_panel",
]

_STATUS_NAME = "status.json"
_VALIDATION_NAME = "validation.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def discover_custom_runs(derivatives_root: str | Path) -> list[dict[str, Any]]:
    """Find every custom voxel run below ``derivatives_root``.

    A directory counts only when its ``status.json`` declares the custom run
    layout version; a legacy randomise / LMM output directory is never
    reported here.
    """
    root = Path(str(derivatives_root)).expanduser()
    if not root.exists():
        return []
    runs: list[dict[str, Any]] = []
    for status_path in sorted(root.rglob(_STATUS_NAME)):
        status = _read_json(status_path)
        if not isinstance(status, dict):
            continue
        if status.get("run_layout_version") != RUN_LAYOUT_VERSION:
            continue
        run_dir = status_path.parent
        validation = _read_json(run_dir / _VALIDATION_NAME) or {}
        runs.append(
            {
                "run_dir": str(run_dir),
                "estimator": validation.get("estimator"),
                "response_unit": validation.get("response_unit"),
                "model_hash": status.get("model_hash"),
                "n_valid": status.get("n_valid"),
                "n_invalid": status.get("n_invalid"),
                "contrasts": _contrast_names(run_dir, validation),
            }
        )
    return runs


def _contrast_names(run_dir: Path, validation: dict[str, Any]) -> list[str]:
    """Contrast names discovered from the run itself (never hardcoded)."""
    model_outputs = run_dir / MODEL_OUTPUTS_DIR
    if model_outputs.is_dir():
        return sorted(
            entry.name for entry in model_outputs.iterdir() if entry.is_dir()
        )
    written = validation.get("model_output_dirs") or []
    names: list[str] = []
    for relative in written:
        parts = Path(str(relative)).parts
        if parts:
            names.append(parts[-1])
    return sorted(set(names))


def load_run_summary(run_dir: str | Path) -> dict[str, Any]:
    """Read every metadata file of one run into a single read-only summary."""
    path = Path(str(run_dir)).expanduser()
    validation = _read_json(path / _VALIDATION_NAME) or {}
    status = _read_json(path / _STATUS_NAME) or {}
    execution = _read_json(path / "execution_summary.json") or {}

    contrasts: list[dict[str, Any]] = []
    model_outputs = path / MODEL_OUTPUTS_DIR
    if model_outputs.is_dir():
        for entry in sorted(model_outputs.iterdir()):
            if not entry.is_dir():
                continue
            metadata = _read_json(entry / "contrast_metadata.json") or {}
            inference = _read_json(entry / "inference_metadata.json") or {}
            contrasts.append(
                {
                    "name": entry.name,
                    "dir": str(entry),
                    "statistic_name": metadata.get("statistic_name"),
                    "statistic_scope": metadata.get("statistic_scope"),
                    "corrected_statistic_name": metadata.get(
                        "corrected_statistic_name"
                    ),
                    "z_map_statistic": metadata.get("z_map_statistic"),
                    "z_map_is": metadata.get("z_map_is"),
                    "df": metadata.get("df"),
                    "df_class": metadata.get("df_class"),
                    "df_rule": metadata.get("df_rule"),
                    "small_df_warning": metadata.get("small_df_warning"),
                    "z_asymptotic_retained": metadata.get(
                        "z_asymptotic_retained"
                    ),
                    "n_valid": metadata.get("n_valid"),
                    "n_invalid": metadata.get("n_invalid"),
                    "interpretation": metadata.get("interpretation"),
                    "estimator": metadata.get("estimator"),
                    "residual_df": metadata.get("residual_df"),
                    "ptfce_compatible": metadata.get("ptfce_compatible"),
                    "ptfce_path": metadata.get("ptfce_path"),
                    "inference": inference,
                    "files": sorted(
                        item.name for item in entry.iterdir() if item.is_file()
                    ),
                }
            )

    ptfce_dirs: list[str] = []
    ptfce_root = path / PTFCE_OUTPUTS_DIR
    if ptfce_root.is_dir():
        ptfce_dirs = sorted(
            str(entry) for entry in ptfce_root.iterdir() if entry.is_dir()
        )

    engine_metadata = validation.get("engine_metadata") or {}
    return {
        "run_dir": str(path),
        "run_layout_version": validation.get("run_layout_version"),
        "estimator": validation.get("estimator"),
        "response_unit": validation.get("response_unit"),
        "hashes": validation.get("hashes") or {},
        "cohort_counts": validation.get("cohort_counts") or {},
        "diagnostics": validation.get("diagnostics") or {},
        "residual_df_policy": validation.get("residual_df_policy") or {},
        "failure_counts": validation.get("failure_counts") or {},
        "n_voxels": validation.get("n_voxels"),
        "n_valid_voxels": validation.get("n_valid_voxels"),
        "n_excluded_voxels": validation.get("n_excluded_voxels"),
        "exclusion_fraction": validation.get("exclusion_fraction"),
        "statistic": engine_metadata.get("statistic"),
        "statistic_scope": engine_metadata.get("statistic_scope"),
        "retained_asymptotic_statistic": engine_metadata.get(
            "retained_asymptotic_statistic"
        ),
        "retained_asymptotic_scope": engine_metadata.get(
            "retained_asymptotic_scope"
        ),
        "calibration_status": validation.get("calibration_status"),
        "approximation_labels": engine_metadata.get("approximation_labels") or [],
        "n_subjects_by_group": engine_metadata.get("n_subjects_by_group"),
        "n_subjects": engine_metadata.get("n_subjects"),
        "rows_per_subject": engine_metadata.get("rows_per_subject"),
        "random_effects": engine_metadata.get("random_effects"),
        "large_sample_warning": engine_metadata.get("large_sample_warning"),
        "contrasts": contrasts,
        "ptfce_dirs": ptfce_dirs,
        "status": status,
        "execution": execution,
        "inference": (execution.get("inference") or validation.get("inference") or {}),
    }


def render_custom_run_panel(bids_root: str | Path) -> None:
    """Render the read-only custom-run panel (no writes, no re-runs)."""
    import streamlit as st

    from . import ui_help

    root = Path(str(bids_root)).expanduser()
    derivatives = root / "derivatives"
    runs = discover_custom_runs(derivatives)

    with st.expander("Custom voxel model runs (read-only)", expanded=False):
        if not runs:
            st.caption(
                "No custom voxel model run was found under "
                f"`{derivatives}`. Custom runs are written to their own run "
                "directory and are never mixed into the legacy randomise / LMM "
                "output trees."
            )
            return

        labels = {
            run["run_dir"]: f"{Path(run['run_dir']).name} — {run['estimator']}"
            for run in runs
        }
        selected = st.selectbox(
            "Custom run",
            list(labels),
            format_func=lambda value: labels[value],
            key="custom_run_select",
            help=ui_help.resolve_tooltip("control.select_analysis_item"),
        )
        summary = load_run_summary(selected)

        st.markdown("**Run**")
        run_block = {
            "run_dir": summary["run_dir"],
            "estimator": summary["estimator"],
            "response_unit": summary["response_unit"],
            "statistic": summary["statistic"],
            "statistic_scope": summary["statistic_scope"],
            "retained_asymptotic_statistic": summary[
                "retained_asymptotic_statistic"
            ],
            "retained_asymptotic_scope": summary["retained_asymptotic_scope"],
            "calibration_status": summary["calibration_status"],
            "approximation_labels": summary["approximation_labels"],
            "residual_df": (summary["residual_df_policy"] or {}).get("residual_df"),
            "df_rule": (summary["residual_df_policy"] or {}).get("df_rule"),
            "random_effects": summary["random_effects"],
            "n_subjects": summary["n_subjects"],
            "n_subjects_by_group": summary["n_subjects_by_group"],
        }
        # Run status: shown whenever the run recorded it.  A run whose
        # inference step failed or was refused is `partial` and must never read
        # back as a completed run.
        status = summary.get("status") or {}
        for key in ("status", "inference", "inference_status"):
            value = status.get(key)
            if value not in (None, ""):
                run_block[key] = value
        failure_reason = status.get("inference_failure_reason")
        if failure_reason not in (None, ""):
            run_block["inference_failure_reason"] = failure_reason
        st.write(run_block)
        run_status = status.get("status")
        if run_status not in (None, "", "ok"):
            st.warning(
                f"This run did not complete: status `{run_status}`"
                + (
                    f", inference `{status.get('inference_status')}`"
                    if status.get("inference_status")
                    else ""
                )
                + ". The model outputs may be present, but the inference step "
                "did not finish; do not read this run as a completed result."
            )
        elif run_status == "ok":
            # A run that records `status = "ok"` **and** an execution summary
            # **and** `inference_status` has demonstrably finished.  When one of
            # the two completion records is missing, the run's completion
            # cannot be confirmed from its own metadata: that is the signature
            # of a run interrupted before the inference step finished
            # recording, or of a status write that did not complete.  The panel
            # says exactly that -- it does **not** claim the run failed.
            missing: list[str] = []
            if not (summary.get("execution") or {}):
                missing.append(
                    "the execution summary (`execution_summary.json`) is missing"
                )
            if not status.get("inference_status"):
                missing.append(
                    "the inference status was never recorded in `status.json`"
                )
            if missing:
                st.warning(
                    "This run's completion cannot be confirmed from its own "
                    "metadata: `status.json` says `ok`, but "
                    + "; ".join(missing)
                    + ". That is the signature of a run that was interrupted "
                    "before the inference step finished recording, or of a "
                    "status write that did not finish. This is not a "
                    "statement that the run failed -- read the outputs and the "
                    "per-contrast metadata before using it."
                )
        if summary["large_sample_warning"]:
            st.warning(summary["large_sample_warning"])

        st.markdown("**Voxel coverage**")
        st.write(
            {
                "n_voxels": summary["n_voxels"],
                "n_valid_voxels": summary["n_valid_voxels"],
                "n_excluded_voxels": summary["n_excluded_voxels"],
                "exclusion_fraction": summary["exclusion_fraction"],
                "failure_counts": summary["failure_counts"],
            }
        )

        st.markdown("**Contrasts**")
        for contrast in summary["contrasts"]:
            st.write(
                {
                    "name": contrast["name"],
                    "statistic": contrast["statistic_name"],
                    "statistic_scope": contrast["statistic_scope"],
                    "z_map_statistic": contrast["z_map_statistic"],
                    "df": contrast["df"],
                    "df_class": contrast["df_class"],
                    "df_rule": contrast["df_rule"],
                    "small_df_warning": contrast["small_df_warning"],
                    "residual_df": contrast["residual_df"],
                    "n_valid": contrast["n_valid"],
                    "n_invalid": contrast["n_invalid"],
                    "sign": contrast["interpretation"],
                    "ptfce_compatible": contrast["ptfce_compatible"],
                    "files": contrast["files"],
                }
            )
            if contrast.get("z_map_is"):
                st.caption(contrast["z_map_is"])
            inference = contrast.get("inference") or {}
            if inference:
                st.caption(
                    f"{inference.get('method', inference.get('method_label', ''))} — "
                    f"{inference.get('correction_scope', '')} — Z map statistic: "
                    f"{inference.get('z_map_statistic', contrast.get('z_map_statistic'))}"
                )

        if summary["ptfce_dirs"]:
            st.markdown("**pTFCE directories**")
            st.write(summary["ptfce_dirs"])

        st.markdown("**Identity**")
        st.write(summary["hashes"])
