"""Submit group-level statistics (XCP-D backend).

Supports three top-level kinds:
  Voxel  — alff / reho / seed-<id> maps via GRF / TFCE / FDR
  Matrix — network or seed correlation matrices via paired_t_fdr / nbs / tfnbs
  Mixed-Design — Paired pre/post × 2-group mixed ANOVA: seed FC, ALFF, or ReHo

Uses ConnectivityWorkflowManager.build_group_level_command() for Voxel/Matrix.
For Mixed-Design, uses MixedDesignBuilder + SubjectDataValidator + group_mixed_design_stats.py.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import streamlit as st
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import ui_help
from utils.config import load_config
from utils.connectivity_workflow import ConnectivityWorkflowManager
from utils.xcpd_outputs import KNOWN_PIPELINES, discover_atlas_ids
from utils.seed_catalog import SeedCatalog, Seed
from utils.seed_viz import make_seed_preview_png, cli_token_to_seed_dir_name
from utils.group_stats_design import MixedDesignBuilder
from utils.group_stats_validation import SubjectDataValidator
from utils.group_covariates import (
    COVARIATE_LABELS as _COVARIATE_LABELS,
    SUPPORTED_COVARIATES as _SUPPORTED_COVARIATES,
    build_delta_ancova_design as _build_delta_ancova_design,
    canonical_covariate_slug as _canonical_covariate_slug,
    parse_covariates as _parse_covariates,
)
from utils.group_matrix_results import (
    SUPPORTED_CONTRASTS as _MATRIX_SUPPORTED_CONTRASTS,
    canonical_run_relpath as _canonical_matrix_run_relpath,
)

STATE_PREFIX = "submit_group_"

_DEFAULT_OUT_ROOT = "derivatives/connectivity/group/"


def _get_config() -> dict:
    return st.session_state.get("config") or load_config()


def _default_participants_path(bids_root: str) -> str:
    participants_tsv = Path(bids_root) / "bids" / "participants.tsv"
    legacy_group_csv = Path(bids_root) / "group.csv"
    return str(
        participants_tsv if participants_tsv.exists() or not legacy_group_csv.exists()
        else legacy_group_csv
    )


def _read_subject_table(csv_path: str) -> Any:
    import csv as _csv
    import pandas as pd

    path = Path(csv_path)
    sep = "\t" if path.suffix.lower() == ".tsv" else ","
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        header = next(_csv.reader(fh, delimiter=sep), [])
    safe_cols = {
        "row_index",
        "subject",
        "subject_id",
        "participant_id",
        "session",
        "group",
        "age",
        "gender",
        "sex",
    }
    usecols = [c for c in header if c.strip().lower() in safe_cols]
    df = pd.read_csv(path, sep=sep, usecols=usecols) if usecols else pd.DataFrame()

    if "subject_id" in df.columns and "participant_id" not in df.columns:
        df = df.rename(columns={"subject_id": "participant_id"})
    if "subject" in df.columns and "participant_id" not in df.columns:
        df = df.copy()
        df["participant_id"] = df["subject"].apply(_format_participant_id)

    return df


def _format_participant_id(value: Any) -> str:
    subject = str(value).strip()
    if subject.startswith("sub-"):
        return subject
    digits = "".join(ch for ch in subject if ch.isdigit())
    if digits:
        return f"sub-{int(digits):03d}"
    return subject


def _scan_seed_ids(bids_root: str, pipeline: str) -> list[str]:
    """Scan derivatives/connectivity/<pipeline>/sub-*/ses-*/seed/ for seed IDs."""
    base = Path(bids_root) / "derivatives" / "connectivity" / pipeline
    seed_ids: set[str] = set()
    for p in base.glob("sub-*/ses-*/seed/*/"):
        if p.is_dir():
            seed_ids.add(p.name)
    return sorted(seed_ids)


@st.cache_data(ttl=60, show_spinner=False)
def _discover_atlas_ids(bids_root: str, pipeline: str) -> list[str]:
    """Atlas IDs available for *pipeline*.

    Includes XCP-D ``mean_timeseries`` atlases plus staged 2 mm
    ``MNI152NLin6Asym`` volumetric atlases (e.g., ``Shen268``) when denoised
    BOLD outputs exist.  Empty when nothing is on disk.
    """
    return discover_atlas_ids(
        Path(bids_root), pipeline, include_custom_volumetric=True
    )


def _read_group_csv_columns(csv_path: str) -> list[str]:
    """Return metadata column names for the contrast builder."""
    try:
        return list(_read_subject_table(csv_path).columns)
    except Exception:
        return []


def _build_contrast_options(csv_path: str) -> list[str]:
    opts = ["ses-02_minus_ses-01", "group-walking_minus_control"]
    for col in _read_group_csv_columns(csv_path):
        if col not in ("subject", "subject_id", "participant_id", "session", "group"):
            opts.append(f"correlation_{col}")
    return opts


def _load_seed_catalog(bids_root: str, pipeline: str) -> SeedCatalog | None:
    """Load seed catalog from local XCP-D outputs."""
    try:
        return SeedCatalog(Path(bids_root), xcpd_pipeline=pipeline)
    except Exception:
        return None


def _list_computed_seeds(bids_root: str, pipeline: str) -> list[str]:
    """List seeds with subject-level outputs as CLI tokens.

    Scans derivatives/connectivity/{pipeline}/sub-*/ses-*/seed/ and converts
    dir names back to CLI tokens using the canonical mapping.
    """
    base = Path(bids_root) / "derivatives" / "connectivity" / pipeline
    seed_dirs: set[str] = set()
    for p in base.glob("sub-*/ses-*/seed/*/"):
        if p.is_dir():
            seed_dirs.add(p.name)
    return sorted(_dir_name_to_cli_token(d) for d in seed_dirs)


def _dir_name_to_cli_token(dir_name: str) -> str:
    """Convert on-disk seed dir name back to CLI token format."""
    import re  # noqa: PLC0415
    # sphere-{x}_{y}_{z}_r{r}  →  sphere:{x},{y},{z},r={r}
    m = re.match(r"sphere-([-\d]+)_([-\d]+)_([-\d]+)_r([\d]+)$", dir_name)
    if m:
        return f"sphere:{m.group(1)},{m.group(2)},{m.group(3)},r={m.group(4)}"
    # atlas-{atlas}_parcel-{label}  →  atlas-{atlas}:{label}
    m = re.match(r"(atlas-[^_]+)_parcel-(.+)$", dir_name)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    # custom-{name}  →  keep as-is
    return dir_name


def _seed_token_display(token: str) -> str:
    """Human-readable label for a CLI seed token."""
    import re  # noqa: PLC0415
    if token.startswith("sphere:"):
        m = re.match(r"sphere:([-\d.]+),([-\d.]+),([-\d.]+),r=([\d.]+)(?:,name=(.+))?", token)
        if m:
            name = m.group(5) or f"({m.group(1)}, {m.group(2)}, {m.group(3)})"
            return f"🔵 {name}  r={m.group(4)} mm"
    if token.startswith("atlas-"):
        m = re.match(r"atlas-([^:]+):(.+)$", token)
        if m:
            return f"🟠 {m.group(2)}  [{m.group(1)}]"
    return token


@st.cache_data(show_spinner=False, ttl=3600)
def _cached_seed_preview(token: str, bids_root_str: str) -> bytes | None:
    return make_seed_preview_png(token, bids_root_str)


def _seed_to_cli_format(seed_str: str) -> str:
    """Convert seed UI string to CLI format."""
    if ":" in seed_str or seed_str.startswith("nifti:"):
        return seed_str
    return f"atlas-4S256Parcels:{seed_str}"


def _build_subject_selection_df(validation_df: pd.DataFrame, fd_cutoff: float = 0.5) -> pd.DataFrame:
    """Build a subject-level selection DF (one row per subject) from session-level validation.

    A subject is included by default only if:
    - All sessions have a valid zmap (fully complete)
    - max mean FD across sessions does not exceed fd_cutoff (or FD is unknown)
    """
    rows = []
    for subject, grp in validation_df.groupby("subject", sort=False):
        group = grp["group"].iloc[0]
        valid_mask = grp["exists"] & grp["error"].isna()
        n_valid = int(valid_mask.sum())
        n_total = len(grp)
        failure_stages = grp.loc[~valid_mask, "error"].dropna().unique().tolist()
        failure_stage = failure_stages[0] if failure_stages else ""
        if n_valid == n_total:
            status = "✅ complete"
        elif n_valid > 0:
            status = "⚠️ partial"
        else:
            status = "❌ none"
        # FD: max mean-FD across sessions (NaN if not available)
        fd_vals = grp["mean_fd"].dropna() if "mean_fd" in grp.columns else pd.Series(dtype=float)
        max_fd = float(fd_vals.max()) if len(fd_vals) > 0 else float("nan")
        fd_ok = pd.isna(max_fd) or max_fd <= fd_cutoff
        rows.append({
            "include": n_valid == n_total and fd_ok,
            "subject": subject,
            "group": group,
            "complete": f"{n_valid}/{n_total} sessions",
            "max_fd": round(max_fd, 3) if not pd.isna(max_fd) else None,
            "status": status,
            "failure_stage": failure_stage,
        })
    return pd.DataFrame(rows)


def _preview_design(
    control: list[str],
    walking: list[str],
    *,
    is_delta: bool = False,
    covariates: list[str] | tuple[str, ...] = (),
    bids_root: str | None = None,
    pipeline: str = "fc",
    participants_tsv: str | None = None,
) -> None:
    """Display design matrix preview for the given subject lists."""
    if not control and not walking:
        st.warning("No subjects selected.")
        return
    if not control:
        st.error("No control subjects selected.")
        return
    if not walking:
        st.error("No walking subjects selected.")
        return
    if is_delta:
        all_subs = sorted(walking) + sorted(control)
        all_grps = ["walking"] * len(walking) + ["control"] * len(control)
        design = _build_delta_ancova_design(
            subjects=all_subs,
            groups=all_grps,
            covariates=covariates,
            bids_root=Path(bids_root or "."),
            pipeline=pipeline,
            participants_tsv=Path(participants_tsv) if participants_tsv else None,
            two_group=True,
        )
        cov_txt = ", ".join(design.covariates) if design.covariates else "none (unadjusted)"
        st.info(
            f"**Delta ANCOVA Design Matrix:** shape {design.design_matrix.shape}, "
            f"rank {int(np.linalg.matrix_rank(design.design_matrix))}, "
            f"residual df = {design.residual_df}  \n"
            f"Subjects: {design.n_walking} walking, {design.n_control} control · "
            f"Covariates (demeaned): {cov_txt}  \n"
            f"Contrasts: #1 Walking > Control `[1, -1, ...]` · #2 Control > Walking `[-1, 1, ...]`"
        )
        if design.excluded_missing_covariates:
            st.warning(
                f"{len(design.excluded_missing_covariates)} subject(s) excluded for missing covariate(s): "
                + ", ".join(
                    f"{row['subject_id']} ({'/'.join(row['missing'])})"
                    for row in design.excluded_missing_covariates
                )
            )
        with st.expander("View sample rows (first 6)"):
            st.dataframe(
                pd.DataFrame(design.design_matrix[:6], columns=design.design_columns),
                use_container_width=True,
            )
        return
    builder = MixedDesignBuilder.from_paired_two_group(control, walking)
    design_mat, _, _, _ = builder.build()
    st.info(
        f"**Design Matrix:** shape {design_mat.shape}, "
        f"rank {int(np.linalg.matrix_rank(design_mat))}  \n"
        f"Subjects: {len(control)} control, {len(walking)} walking · 2 sessions (pre/post)"
    )
    col_names = (
        ["Time (+1=pre, −1=post)", "Group (+1=ctrl, −1=walk)"]
        + [f"subj_{i + 1}" for i in range(len(control) + len(walking))]
    )
    with st.expander("View sample rows (first 6)"):
        st.dataframe(
            pd.DataFrame(design_mat[:6], columns=col_names[:design_mat.shape[1]]),
            use_container_width=True,
        )


def _write_filtered_canonical_tsv(
    validation_df: pd.DataFrame,
    selection_df: pd.DataFrame,
    seed_dir_name: str,
    bids_root: Any,
) -> str:
    """
    Write a filtered canonical TSV in expanded row_index/subject/session/group format
    for only the selected (included) subjects — both sessions per subject.

    Returns the path to the written TSV.
    """
    import time as _time
    included_subjects = set(selection_df[selection_df["include"]]["subject"].tolist())
    filtered = validation_df[validation_df["subject"].isin(included_subjects)].copy()
    filtered = filtered.sort_values(["group", "subject", "session"]).reset_index(drop=True)
    filtered["row_index"] = range(len(filtered))
    out_cols = ["row_index", "subject", "session", "group"]
    out_df = filtered[out_cols]

    out_dir = Path(bids_root) / "tmp" / "group_stats_subsets"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_seed = seed_dir_name.replace("/", "_").replace(":", "_")
    tsv_path = out_dir / f"{safe_seed}_{int(_time.time())}.tsv"
    out_df.to_csv(tsv_path, sep="\t", index=False)
    return str(tsv_path)


def _build_group_cmd(
    bids_root: Any,
    seed: str,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None,
    execution: str,
    hpc_remote_base: str | None = None,
) -> str:
    """Build the analysis command string for preview."""
    effective_bids = hpc_remote_base if execution == "HPC" and hpc_remote_base else str(bids_root)
    effective_csv = (
        canonical_csv.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and canonical_csv.startswith(str(bids_root))
        else canonical_csv
    )
    effective_mask = (
        mask.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and mask and mask.startswith(str(bids_root))
        else mask
    )

    if correction.upper() == "PARAMETRIC":
        parts = [
            "python ../script/group_lmm_stats.py",
            f"  --bids-root {effective_bids}",
            f"  --seed {seed}",
            f"  --pipeline {pipeline}",
            f"  --measure {measure}",
            f"  --canonical-csv {effective_csv}",
        ]
        if effective_mask:
            parts.append(f"  --mask-path {effective_mask}")
        return " \\\n".join(parts)

    parts = [
        "python neuconn_app/scripts/group_mixed_design_stats.py",
        f"  --bids-root {effective_bids}",
        f"  --seed {seed}",
        f"  --pipeline {pipeline}",
        f"  --measure {measure}",
        f"  --n-perms {n_perm}",
        f"  --correction {correction}",
        f"  --canonical-csv {effective_csv}",
    ]
    if effective_mask:
        parts.append(f"  --mask-path {effective_mask}")
    return " \\\n".join(parts)


def _render_mixed_design_section(config: dict, bids_root: str) -> None:
    """Render mixed-design TFCE workflow section."""
    
    st.subheader("🧬 Mixed-Design Group Analysis")
    
    st.markdown("""
    **Paired pre/post × 2-group mixed ANOVA** for longitudinal intervention studies.
    
    - **Input**: seed FC zmaps, ALFF, or ReHo maps (36 subjects × 2 sessions)
    - **Output**: FSL randomise results with TFCE / Cluster / FDR / Parametric correction
    - **Design**: Time effect, group effect, subject intercepts
    """)
    
    # ===== Section 1: Analysis Setup =====
    st.markdown("#### 📋 Section 1: Analysis Setup")
    
    col1, col2, col3 = st.columns(3)
    
    with col1:
        pipeline = st.selectbox(
            "Pipeline",
            KNOWN_PIPELINES,
            index=KNOWN_PIPELINES.index(
                st.session_state.get(f"{STATE_PREFIX}mixed_pipeline", "fc")
            ),
            key=f"{STATE_PREFIX}mixed_pipeline_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
        st.session_state[f"{STATE_PREFIX}mixed_pipeline"] = pipeline

    # ── Map type selector ─────────────────────────────────────────────────
    _map_type_opts = ["Seed FC", "ALFF", "ReHo"]
    map_type = st.radio(
        "Map type",
        _map_type_opts,
        horizontal=True,
        index=_map_type_opts.index(
            st.session_state.get(f"{STATE_PREFIX}mixed_map_type", "Seed FC")
        ),
        key=f"{STATE_PREFIX}mixed_map_type_widget",
        help=(
            ui_help.resolve_tooltip("control.select_view")       ),
    )
    st.session_state[f"{STATE_PREFIX}mixed_map_type"] = map_type

    with col2:
        if map_type == "Seed FC":
            measure = st.selectbox(
                "Measure",
                [
                    "pearson", "spearman", "partial_correlation",
                    "plv", "wpli", "coherence",
                    "amplitude_envelope_correlation", "mutual_information"
                ],
                index=0 if not st.session_state.get(f"{STATE_PREFIX}mixed_measure") else 0,
                key=f"{STATE_PREFIX}mixed_measure_widget",
                help=ui_help.resolve_tooltip("control.select_subject_session"),
)
            st.session_state[f"{STATE_PREFIX}mixed_measure"] = measure
        else:
            measure = map_type.lower()  # "alff" or "reho"
            st.session_state[f"{STATE_PREFIX}mixed_measure"] = measure
            st.info(f"ℹ️ Measure: **{map_type}** (from XCP-D, no FC measure needed)")
    
    with col3:
        st.write("")  # Spacer

    # ── Seed selection or ALFF/ReHo info ──────────────────────────────────
    if map_type == "Seed FC":
        st.markdown("**Seed selection**")
        catalog = _load_seed_catalog(str(bids_root), pipeline)

        seed_source = st.radio(
            "Seed source",
            ["Catalog (from computed subject-level outputs)", "Manual entry"],
            horizontal=True,
            key=f"{STATE_PREFIX}mixed_seed_source",
            help=ui_help.resolve_tooltip("control.select_view"),
)

        # Backward-compat migration: mixed_seed (str) → mixed_seeds (list)
        _old_seed = st.session_state.pop(f"{STATE_PREFIX}mixed_seed", None)
        _default_seeds: list[str] = st.session_state.get(
            f"{STATE_PREFIX}mixed_seeds",
            [_old_seed] if _old_seed else [],
        )

        if seed_source == "Catalog (from computed subject-level outputs)":
            if catalog is None or not catalog.get_seeds():
                st.warning("⚠️ No seeds in catalog — run subject-level seed connectivity first, or use Manual entry.")
                seed_inputs: list[str] = []
            else:
                computed_seeds = _list_computed_seeds(str(bids_root), pipeline)
                if computed_seeds:
                    valid_defaults = [s for s in _default_seeds if s in computed_seeds]
                    seed_inputs = st.multiselect(
                        "Select seeds",
                        computed_seeds,
                        default=valid_defaults,
                        key=f"{STATE_PREFIX}mixed_seeds_catalog_sel",
                        format_func=_seed_token_display,
                        help=ui_help.resolve_tooltip("control.filter_list"),
)
                else:
                    st.info("No subject-level seed outputs found. Showing full catalog.")
                    all_seeds = catalog.get_seeds(source="xcpd_atlas_parcel")[:100]
                    opts_keys = [
                        f"atlas-{s.atlas}:{s.parcel_label}" if s.source == "xcpd_atlas_parcel" else s.id
                        for s in all_seeds
                    ]
                    valid_defaults_full = [s for s in _default_seeds if s in opts_keys]
                    seed_inputs = st.multiselect(
                        "Select seeds", opts_keys,
                        default=valid_defaults_full,
                        key=f"{STATE_PREFIX}mixed_seeds_catalog_full",
                        format_func=_seed_token_display,
                        help=ui_help.resolve_tooltip("control.filter_list"),
)
        else:
            _manual_default = "\n".join(_default_seeds)
            manual_str = st.text_area(
                "Seed tokens (one per line, CLI format: atlas-4S256Parcels:LABEL or sphere:x,y,z,r=6,name=...)",
                value=_manual_default,
                key=f"{STATE_PREFIX}mixed_seeds_manual",
                help=ui_help.resolve_tooltip("control.enter_pattern"),
                height=100,
            )
            seed_inputs = [s.strip() for s in manual_str.splitlines() if s.strip()]

        st.session_state[f"{STATE_PREFIX}mixed_seeds"] = seed_inputs

        # Seed visualizer preview
        if seed_inputs:
            extra = f" (+{len(seed_inputs)-1} more)" if len(seed_inputs) > 1 else ""
            with st.expander(f"🔍 Preview first seed on MNI template{extra}", expanded=False):
                with st.spinner("Rendering seed preview..."):
                    png = _cached_seed_preview(seed_inputs[0], str(bids_root))
                if png:
                    st.image(png, use_container_width=True)
                    if len(seed_inputs) > 1:
                        st.caption(f"Showing: `{seed_inputs[0]}`")
                else:
                    st.warning(f"Could not render preview for: `{seed_inputs[0]}`")
    else:
        # ALFF or ReHo — no seed selection needed
        seed_inputs = []
        stat_label = map_type.lower()
        st.info(
            f"📍 {map_type} maps will be loaded from XCP-D outputs:  \n"
            f"`derivatives/preprocessing/xcpd/{{pipeline}}/sub-*/ses-*/func/*_stat-{stat_label}_boldmap.nii.gz`"
        )
    
    # ===== Section 2: FSL TFCE Parameters =====
    st.markdown("#### ⚙️ Section 2: Statistical Method & Parameters")

    _CORRECTION_OPTIONS = ["Delta", "TFCE", "Cluster", "FDR", "Parametric"]
    _CORRECTION_LEGACY = {"GRF": "Cluster"}
    _stored_correction = st.session_state.get(f"{STATE_PREFIX}mixed_correction", "TFCE")
    _stored_correction = _CORRECTION_LEGACY.get(_stored_correction, _stored_correction)
    if _stored_correction not in _CORRECTION_OPTIONS:
        _stored_correction = "TFCE"

    col1, col2 = st.columns(2)

    with col2:
        correction = st.radio(
            "Correction method",
            _CORRECTION_OPTIONS,
            index=_CORRECTION_OPTIONS.index(_stored_correction),
            horizontal=True,
            key=f"{STATE_PREFIX}mixed_correction_widget",
            help=(
                ui_help.resolve_tooltip("control.select_view")           ),
        )
        st.session_state[f"{STATE_PREFIX}mixed_correction"] = correction

    mixed_covariates: list[str] = []
    if correction == "Delta":
        st.info(
            "⚡ **Delta (Post−Pre)** approach selected.  \n"
            "Computes δᵢ = z_ses02 − z_ses01 per subject, then runs a two-sample t-test / ANCOVA "
            "(walking vs control) with FSL randomise + TFCE.  \n"
            "This **IS** the Group×Time interaction, and is ~20× faster than the full mixed ANOVA."
        )
        _valid_mixed_cov_default = [
            c for c in (st.session_state.get(f"{STATE_PREFIX}mixed_covariates") or [])
            if c in _SUPPORTED_COVARIATES
        ]
        mixed_covariates = st.multiselect(
            "Covariates (optional ANCOVA adjustment)",
            options=list(_SUPPORTED_COVARIATES),
            default=_valid_mixed_cov_default,
            format_func=lambda c: _COVARIATE_LABELS.get(c, c),
            key=f"{STATE_PREFIX}mixed_covariates_widget",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        st.session_state[f"{STATE_PREFIX}mixed_covariates"] = mixed_covariates
        if mixed_covariates:
            _slug = _canonical_covariate_slug(mixed_covariates)
            st.caption(
                f"Demeaned nuisance covariates: `{', '.join(sorted(mixed_covariates))}` · "
                f"Output folder: `delta_{_slug}/` (preserves unadjusted `delta/`)."
            )
    else:
        st.session_state[f"{STATE_PREFIX}mixed_covariates"] = []

    with col1:
        if correction == "Parametric":
            n_perm = 0
            st.info("⚡ Parametric t-tests — no permutations needed. Runs in seconds.", icon="⚡")
        else:
            n_perm = st.slider(
                "Number of permutations",
                min_value=100,
                max_value=10000,
                value=st.session_state.get(f"{STATE_PREFIX}mixed_n_perm", 5000),
                step=100,
                key=f"{STATE_PREFIX}mixed_n_perm_widget",
                help=ui_help.resolve_tooltip("control.enter_number"),
)
            st.session_state[f"{STATE_PREFIX}mixed_n_perm"] = n_perm

    mask_input = st.text_input(
        "Brain mask",
        value=st.session_state.get(
            f"{STATE_PREFIX}mixed_mask",
            str(Path(bids_root) / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"),
        ),
        key=f"{STATE_PREFIX}mixed_mask_widget",
        help=ui_help.resolve_tooltip("control.enter_path")
    )
    st.session_state[f"{STATE_PREFIX}mixed_mask"] = mask_input
    if not mask_input:
        st.warning("⚠️ No mask provided — scripts will auto-detect, but dilated mask is required.")
    elif not Path(mask_input).exists():
        st.warning(f"⚠️ Mask file not found on this machine: `{mask_input}`")

    if correction not in ("Parametric", "Delta") and n_perm < 1000:
        st.warning("⚠️ <1000 permutations gives unreliable p-values")

    # ===== Section 3: Execution Options =====
    st.markdown("#### 🚀 Section 3: Execution Options")

    if correction == "Parametric":
        execution = "Local"
        st.info("⚡ **Parametric** correction runs locally only (completes in seconds).")
    else:
        execution = st.radio(
            "Execution location",
            ["Local", "HPC"],
            index=["Local", "HPC"].index(
                st.session_state.get(f"{STATE_PREFIX}mixed_execution", "Local")
            ),
            horizontal=True,
            key=f"{STATE_PREFIX}mixed_execution_widget",
            help=ui_help.resolve_tooltip("control.select_view"),
)
        st.session_state[f"{STATE_PREFIX}mixed_execution"] = execution
    
    use_test_perms = False
    if correction != "Parametric":
        if execution == "Local":
            use_test_perms = st.checkbox(
                "Use reduced permutations for testing (100 instead of configured)",
                value=st.session_state.get(f"{STATE_PREFIX}mixed_test_mode", False),
                key=f"{STATE_PREFIX}mixed_test_mode_widget",
                help=ui_help.resolve_tooltip("control.toggle_display"),
)
            st.session_state[f"{STATE_PREFIX}mixed_test_mode"] = use_test_perms
        else:
            st.info("ℹ️ HPC: Will upload design files and submit SLURM job")
    
    # ===== Section 4: Validate & Select Subjects =====
    st.markdown("#### 👁️ Section 4: Validate & Select Subjects")

    col_val, col_prev = st.columns([1, 1])

    with col_val:
        if st.button("🔍 Validate Zmaps", key=f"{STATE_PREFIX}mixed_validate", help=ui_help.resolve_tooltip("control.validate_inputs")):
            canonical_csv = st.session_state.get(
                f"{STATE_PREFIX}mixed_canonical_csv",
                _default_participants_path(str(bids_root)),
            )
            fd_cutoff_cur = st.session_state.get(f"{STATE_PREFIX}mixed_fd_cutoff", 0.5)
            relaxed_mode = execution == "HPC" or correction in ("Parametric", "Delta")

            if map_type == "Seed FC":
                if not seed_inputs:
                    st.warning("Select at least one seed first.")
                else:
                    with st.spinner("Validating zmaps…"):
                        per_seed_results: dict = {}
                        per_seed_dfs: dict = {}

                        for seed_tok in seed_inputs:
                            try:
                                seed_dir_name = cli_token_to_seed_dir_name(seed_tok)
                                validator = SubjectDataValidator(
                                    bids_root=str(bids_root),
                                    canonical_order_csv=canonical_csv,
                                    pipeline=pipeline,
                                    measure=measure,
                                )
                                vdf = validator.validate_all_subjects(seed=seed_dir_name)
                                smry = validator.summarize_validation(vdf)
                                per_seed_results[seed_tok] = smry
                                per_seed_dfs[seed_tok] = vdf
                            except Exception as e:
                                per_seed_results[seed_tok] = {"error": str(e)}

                        # Use first seed as reference
                        first_tok = seed_inputs[0]
                        if first_tok in per_seed_dfs:
                            ref_validation_df = per_seed_dfs[first_tok]
                            ref_summary = per_seed_results[first_tok]
                            sel_df = _build_subject_selection_df(ref_validation_df, fd_cutoff=fd_cutoff_cur)
                            ctx_hash = f"{','.join(seed_inputs)}|{pipeline}|{measure}|{fd_cutoff_cur}"
                            st.session_state[f"{STATE_PREFIX}mixed_validation_result"] = ref_summary
                            st.session_state[f"{STATE_PREFIX}mixed_validation_df"] = ref_validation_df
                            st.session_state[f"{STATE_PREFIX}mixed_selection_df"] = sel_df
                            st.session_state[f"{STATE_PREFIX}mixed_selection_ctx"] = ctx_hash

                            valid_count = ref_summary.get("valid_count", 0)
                            st.session_state[f"{STATE_PREFIX}mixed_zmaps_valid"] = (
                                valid_count > 0 if relaxed_mode else ref_summary.get("error_count", 0) == 0
                            )
                        else:
                            st.session_state[f"{STATE_PREFIX}mixed_zmaps_valid"] = False

                        st.session_state[f"{STATE_PREFIX}mixed_per_seed_val_results"] = per_seed_results
                        st.session_state[f"{STATE_PREFIX}mixed_per_seed_val_dfs"] = per_seed_dfs
            else:
                # ALFF / ReHo branch
                stat_label = map_type.lower()
                with st.spinner(f"Validating {map_type} maps…"):
                    try:
                        validator = SubjectDataValidator(
                            bids_root=str(bids_root),
                            canonical_order_csv=canonical_csv,
                            pipeline=pipeline,
                            measure=stat_label,
                        )
                        val_df = validator.validate_alff_reho(stat=stat_label)
                        summary = validator.summarize_validation(val_df)
                        st.session_state[f"{STATE_PREFIX}mixed_per_seed_val_results"] = {stat_label: summary}
                        st.session_state[f"{STATE_PREFIX}mixed_per_seed_val_dfs"] = {stat_label: val_df}
                        st.session_state[f"{STATE_PREFIX}mixed_validation_df"] = val_df
                        st.session_state[f"{STATE_PREFIX}mixed_validation_result"] = summary
                        sel_df = _build_subject_selection_df(val_df, fd_cutoff=fd_cutoff_cur)
                        ctx_hash = f"{stat_label}|{pipeline}|{stat_label}|{fd_cutoff_cur}"
                        st.session_state[f"{STATE_PREFIX}mixed_selection_df"] = sel_df
                        st.session_state[f"{STATE_PREFIX}mixed_selection_ctx"] = ctx_hash
                        valid_count = summary.get("valid_count", 0)
                        error_count = summary.get("error_count", 0)
                        st.session_state[f"{STATE_PREFIX}mixed_zmaps_valid"] = (
                            valid_count > 0 if relaxed_mode else error_count == 0
                        )
                        if valid_count > 0:
                            msg = f"✓ {valid_count}/{summary.get('total_count', 0)} {map_type} maps found"
                            st.success(msg) if error_count == 0 else st.warning(msg + f" ({error_count} missing)")
                        else:
                            st.error(f"✗ No valid {map_type} maps found. Run XCP-D first.")
                    except Exception as e:
                        st.error(f"Validation failed: {e}")
                        st.session_state[f"{STATE_PREFIX}mixed_zmaps_valid"] = False

    with col_prev:
        if st.button("📊 Preview Design", key=f"{STATE_PREFIX}mixed_preview", help=ui_help.resolve_tooltip("control.preview")):
            sel_df_cur: pd.DataFrame | None = st.session_state.get(f"{STATE_PREFIX}mixed_selection_df")
            if sel_df_cur is None:
                st.warning("Run Validate Zmaps first.")
            else:
                with st.spinner("Building design preview…"):
                    try:
                        included = sel_df_cur[sel_df_cur["include"]]
                        control = sorted(included[included["group"] == "control"]["subject"].tolist())
                        walking = sorted(included[included["group"] == "walking"]["subject"].tolist())
                        _preview_design(
                            control,
                            walking,
                            is_delta=(correction == "Delta"),
                            covariates=mixed_covariates,
                            bids_root=str(bids_root),
                            pipeline=pipeline,
                            participants_tsv=st.session_state.get(
                                f"{STATE_PREFIX}mixed_canonical_csv",
                                _default_participants_path(str(bids_root)),
                            ),
                        )
                    except Exception as e:
                        st.error(f"Preview failed: {e}")

    # ── Per-seed validation summary table ─────────────────────────────────
    per_seed_val_results: dict = st.session_state.get(f"{STATE_PREFIX}mixed_per_seed_val_results", {})
    if per_seed_val_results:
        rows = []
        for tok, smry in per_seed_val_results.items():
            if "error" in smry:
                rows.append({"Seed": _seed_token_display(tok), "Valid": "—", "Missing": "—", "Total": "—", "Status": f"❌ {smry['error'][:60]}"})
            else:
                v = smry.get("valid_count", 0)
                t = smry.get("total_count", 0)
                rows.append({"Seed": _seed_token_display(tok), "Valid": v, "Missing": t - v, "Total": t,
                             "Status": "✅ all found" if v == t else f"⚠️ {t-v} missing"})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    # ── Summary metrics + failure-stage breakdown ──────────────────────────
    if st.session_state.get(f"{STATE_PREFIX}mixed_validation_result"):
        val_result = st.session_state[f"{STATE_PREFIX}mixed_validation_result"]
        c1, c2, c3 = st.columns(3)
        c1.metric("Valid zmaps", val_result.get("valid_count", 0))
        c2.metric("Missing", val_result.get("missing_count", 0))
        c3.metric("Total expected", val_result.get("total_count", 0))

        failure_stages = val_result.get("failure_stages", {})
        if failure_stages:
            from utils.group_stats_validation import SubjectDataValidator as _SDV
            st.markdown("**Missing sessions by failure stage:**")
            stage_order = [_SDV.STAGE_NO_BIDS, _SDV.STAGE_NO_FMRIPREP, _SDV.STAGE_NO_XCPD, _SDV.STAGE_NO_SEEDFC]
            stage_rows = [{"Stage": s, "Sessions": failure_stages[s]} for s in stage_order if s in failure_stages]
            st.dataframe(pd.DataFrame(stage_rows), use_container_width=True, hide_index=True)

    # ── FD cutoff widget ───────────────────────────────────────────────────
    val_df_exists = st.session_state.get(f"{STATE_PREFIX}mixed_validation_df") is not None
    st.caption(ui_help.inline_guidance("gating.auto_exclude_threshold"))
    fd_cutoff = st.number_input(
        "Mean FD cutoff (mm) — subjects with max session FD above this are auto-excluded",
        min_value=0.1,
        max_value=2.0,
        value=float(st.session_state.get(f"{STATE_PREFIX}mixed_fd_cutoff", 0.5)),
        step=0.05,
        format="%.2f",
        key=f"{STATE_PREFIX}mixed_fd_cutoff_widget",
        disabled=not val_df_exists,
        help=ui_help.resolve_tooltip("gating.auto_exclude_threshold"),
    )
    prev_cutoff = st.session_state.get(f"{STATE_PREFIX}mixed_fd_cutoff", 0.5)
    st.session_state[f"{STATE_PREFIX}mixed_fd_cutoff"] = fd_cutoff
    # Rebuild selection when cutoff changes (if validation data exists)
    if val_df_exists and abs(fd_cutoff - prev_cutoff) > 1e-6:
        _vdf = st.session_state[f"{STATE_PREFIX}mixed_validation_df"]
        _new_sel = _build_subject_selection_df(_vdf, fd_cutoff=fd_cutoff)
        st.session_state[f"{STATE_PREFIX}mixed_selection_df"] = _new_sel
        st.session_state[f"{STATE_PREFIX}mixed_selection_ctx"] = (
            f"{','.join(seed_inputs)}|{pipeline}|{measure}|{fd_cutoff}"
            if map_type == "Seed FC"
            else f"{map_type.lower()}|{pipeline}|{map_type.lower()}|{fd_cutoff}"
        )

    # ── Subject selection editor ───────────────────────────────────────────
    ctx_hash_cur = (
        f"{','.join(seed_inputs)}|{pipeline}|{measure}|{fd_cutoff}"
        if map_type == "Seed FC"
        else f"{map_type.lower()}|{pipeline}|{map_type.lower()}|{fd_cutoff}"
    )
    if st.session_state.get(f"{STATE_PREFIX}mixed_selection_ctx") != ctx_hash_cur:
        # Params changed — clear stale selection
        st.session_state.pop(f"{STATE_PREFIX}mixed_selection_df", None)
        st.session_state.pop(f"{STATE_PREFIX}mixed_per_seed_val_results", None)
        st.session_state.pop(f"{STATE_PREFIX}mixed_per_seed_val_dfs", None)
        st.session_state.pop(f"{STATE_PREFIX}mixed_zmaps_valid", None)

    sel_df_state: pd.DataFrame | None = st.session_state.get(f"{STATE_PREFIX}mixed_selection_df")
    if sel_df_state is not None:
        # Count auto-excluded by FD
        fd_excluded = int(
            (
                (~sel_df_state["include"])
                & sel_df_state["max_fd"].notna()
                & (sel_df_state["max_fd"] > fd_cutoff)
            ).sum()
        ) if "max_fd" in sel_df_state.columns else 0
        label = "**Subject selection** — toggle *Include* to add/remove subjects:"
        if fd_excluded:
            label += f" _(⚠️ {fd_excluded} auto-excluded by FD cutoff)_"
        st.markdown(label)
        # st.data_editor() rejects help= on Streamlit 1.51.0; canonical
        # guidance is an always-visible inline caption instead.
        st.caption(ui_help.inline_guidance("control.edit_table"))
        edited_sel = st.data_editor(
            sel_df_state,
            key=f"{STATE_PREFIX}mixed_selection_editor",
            column_config={
                "include": st.column_config.CheckboxColumn("Include", default=True),
                "subject": st.column_config.TextColumn("Subject", disabled=True),
                "group": st.column_config.TextColumn("Group", disabled=True),
                "complete": st.column_config.TextColumn("Sessions", disabled=True),
                "max_fd": st.column_config.NumberColumn(
                    "Max mean FD (mm)",
                    format="%.3f",
                    disabled=True,
                    help="Maximum mean framewise displacement across sessions. Subjects above cutoff are auto-excluded.",
                ),
                "status": st.column_config.TextColumn("Status", disabled=True),
                "failure_stage": st.column_config.TextColumn("Failure reason", disabled=True),
            },
            use_container_width=True,
            hide_index=True,
            num_rows="fixed",
        )
        # Persist edits (different key from widget)
        st.session_state[f"{STATE_PREFIX}mixed_selection_df"] = edited_sel

        # Composition summary
        included_rows = edited_sel[edited_sel["include"]]
        n_ctrl = (included_rows["group"] == "control").sum()
        n_walk = (included_rows["group"] == "walking").sum()
        n_total = len(included_rows)
        if n_total == 0:
            st.error("⛔ No subjects selected.")
        elif n_ctrl == 0 or n_walk == 0:
            st.error(f"⛔ Both groups must have subjects. Selected: {n_ctrl} control, {n_walk} walking.")
        elif n_ctrl < 2 or n_walk < 2:
            st.warning(f"⚠️ Fewer than 2 subjects per group ({n_ctrl} ctrl, {n_walk} walk). Results may be unreliable.")
        else:
            st.success(f"✅ {n_total} subjects selected: {n_ctrl} control + {n_walk} walking")

    # ── Per-subject session details ────────────────────────────────────────
    val_df: pd.DataFrame | None = st.session_state.get(f"{STATE_PREFIX}mixed_validation_df")
    if val_df is not None:
        valid_count = st.session_state.get(f"{STATE_PREFIX}mixed_validation_result", {}).get("valid_count", 0)
        total_count = st.session_state.get(f"{STATE_PREFIX}mixed_validation_result", {}).get("total_count", 0)
        with st.expander(f"📋 Per-session details ({valid_count} valid / {total_count} total)"):
            is_valid_row = val_df["exists"] & val_df["error"].isna()
            keep_cols = ["subject", "session", "group", "exists", "error"]
            if "mean_fd" in val_df.columns:
                keep_cols.append("mean_fd")
            display_df = val_df[keep_cols].copy()
            display_df["status"] = is_valid_row.map({True: "✅ valid", False: "❌ missing"})
            if "mean_fd" in display_df.columns:
                display_df["mean_fd"] = display_df["mean_fd"].map(
                    lambda v: f"{v:.3f}" if pd.notna(v) else "—"
                )
            display_df = display_df.rename(columns={"error": "failure reason", "mean_fd": "mean FD (mm)"}).drop(columns=["exists"])
            st.dataframe(
                display_df.style.apply(
                    lambda row: ["background-color: #ffeeba" if "❌" in str(row.get("status", "")) else "" for _ in row],
                    axis=1,
                ),
                use_container_width=True,
                hide_index=True,
            )

    # ===== Section 5: Submit =====
    st.markdown("#### 📤 Section 5: Submit Analysis")

    canonical_csv = st.session_state.get(
        f"{STATE_PREFIX}mixed_canonical_csv",
        _default_participants_path(str(bids_root)),
    )

    seed_input_ref = seed_inputs[0] if seed_inputs else ""
    seed_dir_name = cli_token_to_seed_dir_name(seed_input_ref) if seed_input_ref else ""
    if map_type == "Seed FC":
        expected_output = (
            Path(bids_root) / "derivatives" / "connectivity"
            / pipeline / "group" / "seed" / seed_dir_name / f"measure-{measure}"
            if seed_dir_name else None
        )
    else:
        expected_output = (
            Path(bids_root) / "derivatives" / "connectivity"
            / pipeline / "group" / map_type.lower()
        )

    # ── Script preview ─────────────────────────────────────────────────────
    canonical_csv_preview = st.session_state.get(
        f"{STATE_PREFIX}mixed_canonical_csv",
        _default_participants_path(str(bids_root)),
    )
    _hpc_remote_base = None
    if execution == "HPC":
        try:
            from utils.hpc import HPCConfig as _HPCCfgPrev
            _hpc_remote_base = _HPCCfgPrev.from_config(config).remote_base or None
        except Exception:
            pass
    effective_preview_n_perm = 100 if (use_test_perms and execution == "Local") else n_perm
    delta_model_subdir = (
        f"delta_{_canonical_covariate_slug(mixed_covariates)}"
        if mixed_covariates
        else "delta"
    )
    delta_cov_csv = ",".join(sorted(set(mixed_covariates))) if mixed_covariates else ""
    if correction == "Delta":
        if map_type == "Seed FC" and seed_input_ref:
            preview_cmd = _build_delta_cmd(
                bids_root=bids_root,
                seed=seed_input_ref,
                stat_map=None,
                pipeline=pipeline,
                measure=measure,
                canonical_csv=canonical_csv_preview,
                n_perm=effective_preview_n_perm,
                mask=mask_input or None,
                execution=execution,
                hpc_remote_base=_hpc_remote_base,
                covariates=delta_cov_csv,
                participants_tsv=canonical_csv_preview,
            )
            extra_seeds = f" (+{len(seed_inputs)-1} more)" if len(seed_inputs) > 1 else ""
            with st.expander(f"📋 Script preview — Delta (first seed{extra_seeds})", expanded=False):
                st.code(preview_cmd, language="bash")
                delta_out = (
                    expected_output / delta_model_subdir if expected_output else None
                )
                st.caption(
                    f"Output directory: `{delta_out}`  \n"
                    + (f"HPC remote base: `{_hpc_remote_base}`" if _hpc_remote_base else "Local execution")
                )
        elif map_type in ("ALFF", "ReHo"):
            preview_cmd = _build_delta_cmd(
                bids_root=bids_root,
                seed=None,
                stat_map=map_type.lower(),
                pipeline=pipeline,
                measure=measure,
                canonical_csv=canonical_csv_preview,
                n_perm=effective_preview_n_perm,
                mask=mask_input or None,
                execution=execution,
                hpc_remote_base=_hpc_remote_base,
                covariates=delta_cov_csv,
                participants_tsv=canonical_csv_preview,
            )
            with st.expander(f"📋 Script preview — Delta ({map_type})", expanded=False):
                st.code(preview_cmd, language="bash")
                st.caption(
                    f"Output directory: `{expected_output / delta_model_subdir if expected_output else '(unknown)'}`  \n"
                    + (f"HPC remote base: `{_hpc_remote_base}`" if _hpc_remote_base else "Local execution")
                )
    elif map_type == "Seed FC" and seed_input_ref:
        preview_cmd = _build_group_cmd(
            bids_root=bids_root,
            seed=seed_input_ref,
            pipeline=pipeline,
            measure=measure,
            canonical_csv=canonical_csv_preview,
            n_perm=effective_preview_n_perm,
            correction=correction,
            mask=mask_input or None,
            execution=execution,
            hpc_remote_base=_hpc_remote_base,
        )
        extra_seeds = f" (+{len(seed_inputs)-1} more)" if len(seed_inputs) > 1 else ""
        with st.expander(f"📋 Script preview (first seed{extra_seeds})", expanded=False):
            st.code(preview_cmd, language="bash")
            st.caption(
                f"Output directory: `{expected_output}`  \n"
                + (f"HPC remote base: `{_hpc_remote_base}`" if _hpc_remote_base else "Local execution")
            )
    elif map_type in ("ALFF", "ReHo"):
        preview_cmd = _build_alff_reho_cmd(
            bids_root=bids_root,
            stat=map_type.lower(),
            pipeline=pipeline,
            canonical_csv=canonical_csv_preview,
            n_perm=effective_preview_n_perm,
            correction=correction,
            mask=mask_input or None,
            execution=execution,
            hpc_remote_base=_hpc_remote_base,
        )
        with st.expander(f"📋 Script preview ({map_type})", expanded=False):
            st.code(preview_cmd, language="bash")
            st.caption(
                f"Output directory: `{expected_output}`  \n"
                + (f"HPC remote base: `{_hpc_remote_base}`" if _hpc_remote_base else "Local execution")
            )

    col_info, col_submit = st.columns([2, 1])

    with col_info:
        sel_df_submit: pd.DataFrame | None = st.session_state.get(f"{STATE_PREFIX}mixed_selection_df")
        n_selected = len(sel_df_submit[sel_df_submit["include"]]) if sel_df_submit is not None else "?"
        perm_display = "N/A (parametric)" if correction == "Parametric" else str(
            100 if use_test_perms and execution == "Local" else n_perm
        )
        if map_type == "Seed FC":
            if seed_inputs:
                seeds_short = ", ".join(cli_token_to_seed_dir_name(s) for s in seed_inputs[:3])
                if len(seed_inputs) > 3:
                    seeds_short += f" … +{len(seed_inputs)-3} more"
                map_display_line = f"**Seeds ({len(seed_inputs)}):** `{seeds_short}`"
            else:
                map_display_line = "**Seed:** _(none selected)_"
        else:
            map_display_line = f"**Map type:** {map_type}"
        st.info(
            f"**Execution:** {execution} · **Method:** {correction}  \n"
            f"{map_display_line} · **Subjects:** {n_selected} selected  \n"
            f"**Output:** `{expected_output or '(select a seed)'}`  \n"
            f"**N Permutations:** {perm_display}"
        )

    sel_df_submit = st.session_state.get(f"{STATE_PREFIX}mixed_selection_df")
    has_valid_selection = (
        sel_df_submit is not None
        and len(sel_df_submit[sel_df_submit["include"]]) > 0
        and (sel_df_submit[sel_df_submit["include"]]["group"] == "control").sum() >= 1
        and (sel_df_submit[sel_df_submit["include"]]["group"] == "walking").sum() >= 1
    )
    is_valid = (
        st.session_state.get(f"{STATE_PREFIX}mixed_zmaps_valid", False)
        and (len(seed_inputs) > 0 if map_type == "Seed FC" else True)
        and has_valid_selection
    )

    with col_submit:
        st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
        if st.button(
            "🚀 Submit",
            key=f"{STATE_PREFIX}mixed_submit",
            type="primary",
            disabled=not is_valid,
            help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
):
            if not is_valid:
                st.error("Validate zmaps, select seeds (or map type), and ensure both groups have subjects")
            else:
                effective_n_perm = 100 if (use_test_perms and execution == "Local") else n_perm
                val_df_submit: pd.DataFrame = st.session_state[f"{STATE_PREFIX}mixed_validation_df"]

                if correction == "Delta":
                    # Delta (Post−Pre) submission path
                    if map_type == "Seed FC":
                        with st.spinner(f"Submitting {len(seed_inputs)} seed(s) — Delta approach…"):
                            effective_csv = _write_filtered_canonical_tsv(
                                val_df_submit, sel_df_submit, "delta_batch", bids_root,
                            )
                            results = []
                            for i, seed_token in enumerate(seed_inputs):
                                seed_label = _seed_token_display(seed_token)
                                with st.expander(f"[{i+1}/{len(seed_inputs)}] {seed_label} (Delta)", expanded=True):
                                    try:
                                        if execution == "Local":
                                            _submit_delta_local(
                                                bids_root, seed=seed_token, stat_map=None,
                                                pipeline=pipeline, measure=measure,
                                                canonical_csv=effective_csv,
                                                n_perm=effective_n_perm, mask=mask_input or None,
                                                covariates=delta_cov_csv,
                                                participants_tsv=canonical_csv,
                                            )
                                        else:
                                            _submit_delta_hpc(
                                                config, bids_root, seed=seed_token, stat_map=None,
                                                pipeline=pipeline, measure=measure,
                                                canonical_csv=effective_csv, n_perm=n_perm,
                                                mask=mask_input or None,
                                                covariates=delta_cov_csv,
                                                participants_tsv=canonical_csv,
                                                _tsv_already_synced=(i > 0),
                                            )
                                        results.append((seed_token, "✅"))
                                    except Exception as e:
                                        st.error(f"Failed: {e}")
                                        results.append((seed_token, f"❌ {e}"))
                            succeeded = sum(1 for _, s in results if s == "✅")
                            if succeeded == len(seed_inputs):
                                st.success(f"✅ All {len(seed_inputs)} delta seeds submitted!")
                            else:
                                st.warning(f"⚠️ {succeeded}/{len(seed_inputs)} seeds submitted.")
                    else:
                        stat_label = map_type.lower()
                        with st.spinner(f"Submitting {map_type} — Delta approach…"):
                            effective_csv = _write_filtered_canonical_tsv(
                                val_df_submit, sel_df_submit, f"delta_{stat_label}", bids_root,
                            )
                            with st.expander(f"[1/1] {map_type} (Delta)", expanded=True):
                                try:
                                    if execution == "Local":
                                        _submit_delta_local(
                                            bids_root, seed=None, stat_map=stat_label,
                                            pipeline=pipeline, measure=measure,
                                            canonical_csv=effective_csv,
                                            n_perm=effective_n_perm, mask=mask_input or None,
                                            covariates=delta_cov_csv,
                                            participants_tsv=canonical_csv,
                                        )
                                    else:
                                        _submit_delta_hpc(
                                            config, bids_root, seed=None, stat_map=stat_label,
                                            pipeline=pipeline, measure=measure,
                                            canonical_csv=effective_csv, n_perm=n_perm,
                                            mask=mask_input or None,
                                            covariates=delta_cov_csv,
                                            participants_tsv=canonical_csv,
                                        )
                                    st.success(f"✅ {map_type} delta analysis submitted!")
                                except Exception as e:
                                    st.error(f"Failed: {e}")

                elif map_type == "Seed FC":
                    with st.spinner(f"Submitting {len(seed_inputs)} seed(s)…"):
                        # Write ONE filtered canonical TSV (same subjects for all seeds)
                        effective_csv = _write_filtered_canonical_tsv(
                            val_df_submit,
                            sel_df_submit,
                            "batch",
                            bids_root,
                        )

                        results = []
                        for i, seed_token in enumerate(seed_inputs):
                            seed_label = _seed_token_display(seed_token)
                            with st.expander(f"[{i+1}/{len(seed_inputs)}] {seed_label}", expanded=True):
                                try:
                                    if execution == "Local":
                                        _submit_mixed_design_local(
                                            bids_root,
                                            seed_token,
                                            pipeline,
                                            measure,
                                            effective_csv,
                                            effective_n_perm,
                                            correction,
                                            mask_input or None,
                                        )
                                        results.append((seed_token, "✅"))
                                    else:
                                        _submit_mixed_design_hpc(
                                            config,
                                            bids_root,
                                            seed_token,
                                            pipeline,
                                            measure,
                                            effective_csv,
                                            n_perm,
                                            correction,
                                            mask_input or None,
                                            _tsv_already_synced=(i > 0),
                                        )
                                        results.append((seed_token, "✅"))
                                except Exception as e:
                                    st.error(f"Failed: {e}")
                                    results.append((seed_token, f"❌ {e}"))

                        succeeded = sum(1 for _, s in results if s == "✅")
                        if succeeded == len(seed_inputs):
                            st.success(f"✅ All {len(seed_inputs)} seeds submitted successfully!")
                        else:
                            st.warning(f"⚠️ {succeeded}/{len(seed_inputs)} seeds submitted. See errors above.")
                else:
                    # ALFF / ReHo submit
                    stat_label = map_type.lower()
                    with st.spinner(f"Submitting {map_type} analysis…"):
                        effective_csv = _write_filtered_canonical_tsv(
                            val_df_submit,
                            sel_df_submit,
                            stat_label,
                            bids_root,
                        )
                        with st.expander(f"[1/1] {map_type}", expanded=True):
                            try:
                                if execution == "Local":
                                    _submit_alff_reho_local(
                                        bids_root,
                                        stat_label,
                                        pipeline,
                                        effective_csv,
                                        effective_n_perm,
                                        correction,
                                        mask_input or None,
                                    )
                                else:
                                    _submit_alff_reho_hpc(
                                        config,
                                        bids_root,
                                        stat_label,
                                        pipeline,
                                        effective_csv,
                                        n_perm,
                                        correction,
                                        mask_input or None,
                                    )
                                st.success(f"✅ {map_type} analysis submitted!")
                            except Exception as e:
                                st.error(f"Failed: {e}")


def _submit_mixed_design_local(
    bids_root: str,
    seed: str,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None = None,
) -> None:
    """Submit mixed-design analysis locally (output path resolved by backend)."""
    # Resolve script paths absolutely from this file's location
    _this_dir = Path(__file__).resolve().parent          # pages_connectivity_submit/
    _app_dir = _this_dir.parent                          # neuconn_app/
    _project_root = _app_dir.parent                      # project root

    seed_dir = cli_token_to_seed_dir_name(seed)
    out_base = (
        Path(bids_root) / "derivatives" / "connectivity"
        / pipeline / "group" / "seed" / seed_dir / f"measure-{measure}"
    )

    if correction.upper() == "PARAMETRIC":
        script = str(_project_root / "script" / "group_lmm_stats.py")
        cmd = [
            "python", script,
            "--bids-root", str(bids_root),
            "--seed", seed,
            "--pipeline", pipeline,
            "--measure", measure,
            "--canonical-csv", canonical_csv,
        ]
        if mask:
            cmd.extend(["--mask-path", mask])
        spinner_msg = "Running parametric analysis… (usually <30 seconds)"
        timeout_s = 300
        out_subdir = out_base / "2x2_mixed" / "lmm_outputs"
    else:
        script = str(_app_dir / "scripts" / "group_mixed_design_stats.py")
        cmd = [
            "python", script,
            "--bids-root", str(bids_root),
            "--seed", seed,
            "--pipeline", pipeline,
            "--measure", measure,
            "--n-perms", str(n_perm),
            "--correction", correction,
            "--canonical-csv", canonical_csv,
        ]
        if mask:
            cmd.extend(["--mask", mask])
        spinner_msg = "Running analysis… (this may take 10+ minutes for full permutations)"
        timeout_s = 3600
        out_subdir = out_base / "2x2_mixed" / "randomise_outputs"

    st.code(" ".join(cmd), language="bash")

    with st.spinner(spinner_msg):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)

            if result.returncode == 0:
                st.success("✅ Analysis completed!")
                st.info(f"Results saved to: `{out_subdir}`")
            else:
                st.error(f"Analysis failed (exit {result.returncode}):\n```\n{result.stderr[-2000:]}\n```")
        except subprocess.TimeoutExpired:
            st.error(f"Analysis timed out (>{timeout_s}s)")
        except Exception as e:
            st.error(f"Execution error: {e}")
            st.error(f"Execution error: {e}")


def _submit_mixed_design_hpc(
    config: dict,
    bids_root: str,
    seed: str,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None = None,
    _tsv_already_synced: bool = False,
) -> None:
    """Submit mixed-design analysis to HPC via ConnectivityWorkflowManager."""
    from utils.hpc import HPCConfig as _HPCCfg
    hpc_cfg = _HPCCfg.from_config(config)
    remote_bids_root = hpc_cfg.remote_base or str(bids_root)

    # Remap local paths to remote equivalents
    def _remap_path(local_path: str | None) -> str | None:
        if not local_path:
            return None
        lp = str(local_path)
        if lp.startswith(str(bids_root)):
            return lp.replace(str(bids_root), remote_bids_root, 1)
        return lp

    remote_mask = _remap_path(mask)
    remote_canonical_csv = _remap_path(canonical_csv)
    remote_log_dir = f"{remote_bids_root}/logs"

    # Rsync the filtered canonical TSV to HPC (it's in tmp/ which won't exist remotely)
    if not _tsv_already_synced and canonical_csv and Path(canonical_csv).exists():
        remote_tsv_dir = f"{remote_bids_root}/tmp/group_stats_subsets"
        rsync_cmd = [
            "rsync", "-a", "--mkpath",
            canonical_csv,
            "-e", f"ssh -p {hpc_cfg.port or 22}",
            f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_tsv_dir}/",
        ]
        try:
            result = subprocess.run(rsync_cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                st.warning(f"⚠️ Could not rsync subset TSV to HPC: {result.stderr[:200]}")
        except Exception as _e:
            st.warning(f"⚠️ rsync failed: {_e}")

    manager = ConnectivityWorkflowManager(config)
    opts: dict = {
        "bids_root": remote_bids_root,
        "seed": seed,
        "seeds": [seed],  # list form for download compatibility
        "pipeline": pipeline,
        "measure": measure,
        "n_perm": str(n_perm),
        "correction": correction,
        "canonical_order_csv": remote_canonical_csv or f"{remote_bids_root}/bids/participants.tsv",
        "kind": "mixed_design",
        "log_dir": remote_log_dir,
        "partition": hpc_cfg.partition or "shared_cpu",
        "account": hpc_cfg.account,
        "conda_env": hpc_cfg.conda_env,
    }
    if remote_mask:
        opts["mask_path"] = remote_mask

    with st.spinner("Submitting group analysis to HPC…"):
        try:
            sub_obj = manager.submit(
                "group_stats", opts, [], dry_run=False, execution_mode="hpc"
            )
            job_id = sub_obj.job_id if sub_obj else "unknown"
            if sub_obj and sub_obj.status == "failed":
                st.error(f"❌ HPC submission failed: {sub_obj.notes or 'unknown error'}")
            else:
                st.success(f"✅ Group analysis submitted to HPC! Job ID: **{job_id}**")
                st.info(
                    f"Monitor progress in the 📡 Monitor tab. "
                    f"Download results when the job completes."
                )
        except Exception as exc:
            st.error(f"HPC submission failed: {exc}")


def _build_alff_reho_cmd(
    bids_root: Any,
    stat: str,
    pipeline: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None,
    execution: str,
    hpc_remote_base: str | None = None,
) -> str:
    """Build the analysis command string for ALFF/ReHo preview."""
    effective_bids = hpc_remote_base if execution == "HPC" and hpc_remote_base else str(bids_root)
    effective_csv = (
        canonical_csv.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and canonical_csv.startswith(str(bids_root))
        else canonical_csv
    )
    effective_mask = (
        mask.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and mask and mask.startswith(str(bids_root))
        else mask
    )

    if correction.upper() == "PARAMETRIC":
        parts = [
            "python ../script/group_lmm_stats.py",
            f"  --bids-root {effective_bids}",
            f"  --stat-map {stat}",
            f"  --pipeline {pipeline}",
            f"  --canonical-csv {effective_csv}",
        ]
        if effective_mask:
            parts.append(f"  --mask-path {effective_mask}")
        return " \\\n".join(parts)

    parts = [
        "python neuconn_app/scripts/group_mixed_design_stats.py",
        f"  --bids-root {effective_bids}",
        f"  --stat-map {stat}",
        f"  --pipeline {pipeline}",
        f"  --n-perms {n_perm}",
        f"  --correction {correction}",
        f"  --canonical-csv {effective_csv}",
    ]
    if effective_mask:
        parts.append(f"  --mask-path {effective_mask}")
    return " \\\n".join(parts)


def _submit_alff_reho_local(
    bids_root: str,
    stat: str,
    pipeline: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None = None,
) -> None:
    """Submit ALFF/ReHo mixed-design analysis locally."""
    _this_dir = Path(__file__).resolve().parent
    _app_dir = _this_dir.parent
    _project_root = _app_dir.parent

    if correction.upper() == "PARAMETRIC":
        script = str(_project_root / "script" / "group_lmm_stats.py")
        cmd = [
            "python", script,
            "--bids-root", str(bids_root),
            "--stat-map", stat,
            "--pipeline", pipeline,
            "--canonical-csv", canonical_csv,
        ]
        if mask:
            cmd.extend(["--mask-path", mask])
        timeout_s = 300
        spinner_msg = f"Running parametric {stat.upper()} analysis…"
    else:
        script = str(_app_dir / "scripts" / "group_mixed_design_stats.py")
        cmd = [
            "python", script,
            "--bids-root", str(bids_root),
            "--stat-map", stat,
            "--pipeline", pipeline,
            "--n-perms", str(n_perm),
            "--correction", correction,
            "--canonical-csv", canonical_csv,
        ]
        if mask:
            cmd.extend(["--mask", mask])
        timeout_s = 3600
        spinner_msg = f"Running {stat.upper()} analysis… (may take 10+ minutes)"

    st.code(" ".join(cmd), language="bash")
    with st.spinner(spinner_msg):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
            if result.returncode == 0:
                st.success(f"✅ {stat.upper()} analysis completed!")
            else:
                st.error(f"Analysis failed (exit {result.returncode}):\n```\n{result.stderr[-2000:]}\n```")
        except subprocess.TimeoutExpired:
            st.error(f"Timed out (>{timeout_s}s)")
        except Exception as e:
            st.error(f"Execution error: {e}")


def _submit_alff_reho_hpc(
    config: dict,
    bids_root: str,
    stat: str,
    pipeline: str,
    canonical_csv: str,
    n_perm: int,
    correction: str,
    mask: str | None = None,
) -> None:
    """Submit ALFF/ReHo mixed-design analysis to HPC."""
    from utils.hpc import HPCConfig as _HPCCfg
    hpc_cfg = _HPCCfg.from_config(config)
    remote_bids_root = hpc_cfg.remote_base or str(bids_root)

    def _remap(p):
        if not p:
            return None
        return str(p).replace(str(bids_root), remote_bids_root, 1) if str(p).startswith(str(bids_root)) else str(p)

    remote_mask = _remap(mask)
    remote_csv = _remap(canonical_csv)

    # Rsync TSV to HPC
    if canonical_csv and Path(canonical_csv).exists():
        remote_tsv_dir = f"{remote_bids_root}/tmp/group_stats_subsets"
        subprocess.run(
            ["rsync", "-a", "--mkpath", canonical_csv,
             "-e", f"ssh -p {hpc_cfg.port or 22}",
             f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_tsv_dir}/"],
            capture_output=True, timeout=30,
        )

    manager = ConnectivityWorkflowManager(config)
    opts = {
        "bids_root": remote_bids_root,
        "stat_map": stat,
        "pipeline": pipeline,
        "n_perm": str(n_perm),
        "correction": correction,
        "canonical_order_csv": remote_csv or f"{remote_bids_root}/bids/participants.tsv",
        "kind": "mixed_design_voxelmap",
        "log_dir": f"{remote_bids_root}/logs",
        "partition": hpc_cfg.partition or "shared_cpu",
        "account": hpc_cfg.account,
        "conda_env": hpc_cfg.conda_env,
    }
    if remote_mask:
        opts["mask_path"] = remote_mask

    with st.spinner(f"Submitting {stat.upper()} analysis to HPC…"):
        try:
            sub_obj = manager.submit("group_stats", opts, [], dry_run=False, execution_mode="hpc")
            job_id = sub_obj.job_id if sub_obj else "unknown"
            if sub_obj and sub_obj.status == "failed":
                st.error(f"❌ HPC submission failed: {sub_obj.notes or 'unknown error'}")
            else:
                st.success(f"✅ {stat.upper()} submitted! Job ID: **{job_id}**")
        except Exception as exc:
            st.error(f"HPC submission failed: {exc}")


def _build_delta_cmd(
    bids_root: Any,
    seed: str | None,
    stat_map: str | None,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    mask: str | None,
    execution: str,
    hpc_remote_base: str | None = None,
    covariates: str = "",
    participants_tsv: str | None = None,
) -> str:
    """Build delta analysis command string for script preview."""
    effective_bids = hpc_remote_base if execution == "HPC" and hpc_remote_base else str(bids_root)
    effective_csv = (
        canonical_csv.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and canonical_csv.startswith(str(bids_root))
        else canonical_csv
    )
    effective_mask = (
        mask.replace(str(bids_root), hpc_remote_base, 1)
        if execution == "HPC" and hpc_remote_base and mask and mask.startswith(str(bids_root))
        else mask
    )

    import shlex as _shlex

    parts = [
        "python neuconn_app/scripts/group_delta_stats.py",
        f"  --bids-root {_shlex.quote(effective_bids)}",
        f"  --pipeline {_shlex.quote(pipeline)}",
        f"  --n-perms {n_perm}",
        "  --correction TFCE",
        f"  --canonical-csv {_shlex.quote(effective_csv)}",
    ]
    if seed is not None:
        parts.insert(2, f"  --seed {_shlex.quote(seed)}")
        parts.insert(3, f"  --measure {_shlex.quote(measure)}")
    elif stat_map is not None:
        parts.insert(2, f"  --stat-map {_shlex.quote(stat_map)}")
    if effective_mask:
        parts.append(f"  --mask {_shlex.quote(effective_mask)}")
    if covariates:
        parts.append(f"  --covariates {_shlex.quote(covariates)}")
    if participants_tsv:
        eff_demo = (
            participants_tsv.replace(str(bids_root), hpc_remote_base, 1)
            if execution == "HPC" and hpc_remote_base and participants_tsv.startswith(str(bids_root))
            else participants_tsv
        )
        parts.append(f"  --participants-tsv {_shlex.quote(eff_demo)}")
    return " \\\n".join(parts)


def _submit_delta_local(
    bids_root: str,
    seed: str | None,
    stat_map: str | None,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    mask: str | None = None,
    covariates: str = "",
    participants_tsv: str | None = None,
) -> None:
    """Submit delta (Post−Pre) analysis locally."""
    _this_dir = Path(__file__).resolve().parent
    _app_dir = _this_dir.parent

    script = str(_app_dir / "scripts" / "group_delta_stats.py")
    cmd = [
        sys.executable, script,
        "--bids-root", str(bids_root),
        "--pipeline", pipeline,
        "--n-perms", str(n_perm),
        "--correction", "TFCE",
        "--canonical-csv", canonical_csv,
    ]
    if seed is not None:
        cmd.extend(["--seed", seed, "--measure", measure])
    elif stat_map is not None:
        cmd.extend(["--stat-map", stat_map])
    if mask:
        cmd.extend(["--mask", mask])
    if covariates:
        cmd.extend(["--covariates", covariates])
    if participants_tsv:
        cmd.extend(["--participants-tsv", participants_tsv])

    cov_slug = _canonical_covariate_slug(covariates) if covariates else ""
    model_subdir = f"delta_{cov_slug}" if cov_slug else "delta"
    st.code(" ".join(cmd), language="bash")
    with st.spinner("Running delta analysis… (typically <30 minutes)"):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
            if result.returncode == 0:
                st.success("✅ Delta analysis completed!")
                label = seed or stat_map or ""
                st.info(f"Results saved to `{model_subdir}/` subdirectory for: `{label}`")
            else:
                st.error(f"Analysis failed (exit {result.returncode}):\n```\n{result.stderr[-2000:]}\n```")
        except subprocess.TimeoutExpired:
            st.error("Analysis timed out (>3600s)")
        except Exception as e:
            st.error(f"Execution error: {e}")


def _submit_delta_hpc(
    config: dict,
    bids_root: str,
    seed: str | None,
    stat_map: str | None,
    pipeline: str,
    measure: str,
    canonical_csv: str,
    n_perm: int,
    mask: str | None = None,
    covariates: str = "",
    participants_tsv: str | None = None,
    _tsv_already_synced: bool = False,
) -> None:
    """Submit delta (Post−Pre) analysis to HPC via ConnectivityWorkflowManager."""
    from utils.hpc import HPCConfig as _HPCCfg
    hpc_cfg = _HPCCfg.from_config(config)
    remote_bids_root = hpc_cfg.remote_base or str(bids_root)

    def _remap(p: str | None) -> str | None:
        if not p:
            return None
        return str(p).replace(str(bids_root), remote_bids_root, 1) if str(p).startswith(str(bids_root)) else str(p)

    remote_mask = _remap(mask)
    remote_csv = _remap(canonical_csv)
    remote_demo = _remap(participants_tsv)
    remote_log_dir = f"{remote_bids_root}/logs"
    remote_tsv_dir = f"{remote_bids_root}/tmp/group_stats_subsets"

    # Rsync filtered canonical TSV (and any custom participants TSV outside bids/) to HPC
    if not _tsv_already_synced and canonical_csv and Path(canonical_csv).exists():
        if not str(canonical_csv).startswith(str(bids_root)):
            remote_csv = f"{remote_tsv_dir}/{Path(canonical_csv).name}"
        try:
            result = subprocess.run(
                ["rsync", "-a", "--mkpath", canonical_csv,
                 "-e", f"ssh -p {hpc_cfg.port or 22}",
                 f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_tsv_dir}/"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0:
                st.error(f"❌ Could not rsync subset TSV to HPC (aborting submit): {result.stderr[:200]}")
                return
        except Exception as _e:
            st.error(f"❌ rsync of subset TSV failed (aborting submit): {_e}")
            return
    default_demo = str(Path(bids_root) / "bids" / "participants.tsv")
    if participants_tsv and participants_tsv == canonical_csv and not str(participants_tsv).startswith(str(bids_root)):
        remote_demo = remote_csv
    elif participants_tsv and participants_tsv != canonical_csv and participants_tsv != default_demo and Path(participants_tsv).exists():
        remote_demo = f"{remote_tsv_dir}/{Path(participants_tsv).name}"
        try:
            res_d = subprocess.run(
                ["rsync", "-a", "--mkpath", participants_tsv,
                 "-e", f"ssh -p {hpc_cfg.port or 22}",
                 f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_tsv_dir}/"],
                capture_output=True, text=True, timeout=30,
            )
            if res_d.returncode != 0:
                st.error(f"❌ Could not rsync participants TSV to HPC (aborting submit): {res_d.stderr[:200]}")
                return
        except Exception as _e:
            st.error(f"❌ rsync of participants TSV failed (aborting submit): {_e}")
            return

    manager = ConnectivityWorkflowManager(config)
    opts: dict = {
        "bids_root": remote_bids_root,
        "pipeline": pipeline,
        "measure": measure,
        "n_perm": str(n_perm),
        "correction": "TFCE",
        "canonical_order_csv": remote_csv or f"{remote_bids_root}/bids/participants.tsv",
        "kind": "delta",
        "log_dir": remote_log_dir,
        "partition": hpc_cfg.partition or "shared_cpu",
        "account": hpc_cfg.account,
        "conda_env": hpc_cfg.conda_env,
    }
    if seed is not None:
        opts["seed"] = seed
        opts["seeds"] = [seed]
    if stat_map is not None:
        opts["stat_map"] = stat_map
    if remote_mask:
        opts["mask_path"] = remote_mask
    if covariates:
        opts["covariates"] = covariates
    if remote_demo:
        opts["participants_tsv"] = remote_demo

    label = seed or stat_map or "delta"
    with st.spinner(f"Submitting delta analysis to HPC: {label}…"):
        try:
            sub_obj = manager.submit("group_stats", opts, [], dry_run=False, execution_mode="hpc")
            job_id = sub_obj.job_id if sub_obj else "unknown"
            if sub_obj and sub_obj.status == "failed":
                st.error(f"❌ HPC submission failed: {sub_obj.notes or 'unknown error'}")
            else:
                st.success(f"✅ Delta analysis submitted! Job ID: **{job_id}**")
                st.info("Monitor progress in the 📡 Monitor tab.")
        except Exception as exc:
            st.error(f"HPC submission failed: {exc}")


# ---------------------------------------------------------------------------
# Status badge mapping (shared across tabs)
# ---------------------------------------------------------------------------

_STATUS_BADGE: dict[str, str] = {
    "submitted": "⏳ Pending",
    "running": "🔄 Running",
    "completed": "✅ Completed",
    "failed": "❌ Failed",
    "cancelled": "🚫 Cancelled",
}


def _make_progress_callback(progress_bar, status_text):
    def callback(label: str, msg: str, frac: float) -> None:
        progress_bar.progress(min(frac, 1.0), text=f"{label}: {msg}")
        status_text.text(msg)
    return callback


def _render_monitor_tab(config: dict, bids_root: Any) -> None:
    """Monitor group stats HPC submissions."""
    manager = ConnectivityWorkflowManager(config)
    all_subs = [s for s in manager.list_submissions() if s.analysis_type == "group_stats"]

    col_refresh, col_filter = st.columns([1, 3])
    with col_refresh:
        if st.button("🔄 Refresh All", key="monitor_group_refresh_all", help=ui_help.resolve_tooltip("control.refresh")):
            for sub in all_subs:
                if sub.status not in {"completed", "failed", "cancelled"}:
                    try:
                        manager.refresh_status(sub.submission_id)
                    except Exception:
                        pass
            st.rerun()
    with col_filter:
        filter_val = st.selectbox(
            "Filter by status",
            ["All", "Pending", "Running", "Completed", "Failed"],
            key="monitor_group_filter",
            help=ui_help.resolve_tooltip("control.filter_list"),
)

    if not all_subs:
        st.info("No group stats submissions yet. Submit a job in the ⚙️ Submit tab.")
        return

    filter_map = {
        "Pending": "submitted",
        "Running": "running",
        "Completed": "completed",
        "Failed": "failed",
    }
    filtered = all_subs if filter_val == "All" else [
        s for s in all_subs if s.status == filter_map.get(filter_val, "")
    ]

    if not filtered:
        st.info(f"No submissions with status: {filter_val}")
        return

    for sub in sorted(filtered, key=lambda s: s.submitted_at, reverse=True):
        with st.container(border=True):
            badge = _STATUS_BADGE.get(sub.status, sub.status)
            col1, col2 = st.columns([3, 1])
            with col1:
                st.markdown(f"**Job ID:** `{sub.job_id or '—'}` &nbsp; {badge}")
                st.caption(f"Submitted: {sub.submitted_at} | ID: `{sub.submission_id}`")
                pipeline_opt = sub.options.get("pipeline", "—")
                kind_opt = sub.options.get("kind", "—")
                seeds_opt = sub.options.get("seeds", [])
                seed_id_opt = sub.options.get("seed_id", "")
                seeds_str = ", ".join(str(s) for s in seeds_opt[:3]) if seeds_opt else seed_id_opt
                if len(seeds_opt) > 3:
                    seeds_str += f" (+{len(seeds_opt) - 3} more)"
                st.caption(
                    f"Pipeline: `{pipeline_opt}` | Kind: `{kind_opt}` "
                    f"| Seeds: {seeds_str or '—'}"
                )
            with col2:
                if st.button("🔁 Refresh", key=f"refresh_{sub.submission_id}", help=ui_help.resolve_tooltip("control.refresh")):
                    try:
                        manager.refresh_status(sub.submission_id)
                    except Exception as exc:
                        st.error(f"Refresh failed: {exc}")
                    st.rerun()
                if sub.status in {"submitted", "running"}:
                    st.caption(ui_help.inline_guidance("destructive.cancel_job"))
                    if st.button("🚫 Cancel", key=f"cancel_{sub.submission_id}", help=ui_help.resolve_tooltip("destructive.cancel_job")):
                        try:
                            manager.cancel(sub.submission_id)
                        except Exception as exc:
                            st.error(f"Cancel failed: {exc}")
                        st.rerun()


def _render_download_tab(config: dict, bids_root: Any) -> None:
    """Download completed HPC group stats results."""
    from utils.connectivity_download import (  # noqa: PLC0415
        download_group_results as _dl_group,
        build_group_download_command as _build_group_dl_cmd,
    )
    from utils.hpc import HPCConfig as _HPCConfig  # noqa: PLC0415

    manager = ConnectivityWorkflowManager(config)
    completed = [
        s for s in manager.list_submissions()
        if s.analysis_type == "group_stats"
        and s.execution_mode == "hpc"
        and s.status == "completed"
    ]

    if not completed:
        st.info("No completed HPC group stats jobs to download.")
        return

    for sub in sorted(completed, key=lambda s: s.submitted_at, reverse=True):
        with st.container(border=True):
            pipeline = sub.options.get("pipeline", "fc")
            seeds = sub.options.get("seeds", []) or [sub.options.get("seed", "")] or [sub.options.get("seed_id", "")]
            seeds = [s for s in seeds if s]
            seeds_str = ", ".join(str(s) for s in seeds[:3])
            if len(seeds) > 3:
                seeds_str += f" (+{len(seeds) - 3} more)"

            st.markdown(f"**Job ID:** `{sub.job_id or '—'}` ✅ Completed")
            st.caption(
                f"Submitted: {sub.submitted_at} | Pipeline: `{pipeline}` "
                f"| Kind: `{sub.options.get('kind', '—')}` | Seeds: {seeds_str or '—'}"
            )

            hpc_cfg = None
            try:
                hpc_cfg = _HPCConfig.from_config(config)
                cmd_preview = _build_group_dl_cmd(
                    pipeline=pipeline,
                    seeds=seeds,
                    hpc_config=hpc_cfg,
                    local_bids_root=Path(bids_root),
                )
                with st.expander("📋 Rsync command preview"):
                    st.code(cmd_preview, language="bash")
            except Exception as exc:
                st.warning(f"Could not build command preview: {exc}")

            st.caption(ui_help.inline_guidance("side_effect.download_from_hpc"))
            if st.button("⬇️ Download Results", key=f"download_{sub.submission_id}", help=ui_help.resolve_tooltip("side_effect.download_from_hpc")):
                if hpc_cfg is None:
                    try:
                        hpc_cfg = _HPCConfig.from_config(config)
                    except Exception as exc:
                        st.error(f"HPC config error: {exc}")
                        return
                st_progress = st.progress(0.0, text="Starting download…")
                st_status = st.empty()
                try:
                    success = _dl_group(
                        pipeline=pipeline,
                        seeds=seeds,
                        hpc_config=hpc_cfg,
                        local_bids_root=Path(bids_root),
                        progress_callback=_make_progress_callback(st_progress, st_status),
                    )
                    if success:
                        st.success("✅ Group results downloaded successfully.")
                    else:
                        st.error("⚠️ Some seeds failed to download. Check progress above.")
                except Exception as exc:
                    st.error(f"Download failed: {exc}")
    
    # --- HPC Rescan Section ---
    st.markdown("---")
    st.markdown("### 🔍 Scan HPC for Undownloaded Results")
    st.caption("Find and download group stats results that exist on HPC but haven't been synced locally yet.")
    
    col1, col2 = st.columns([3, 1])
    with col1:
        pipeline = st.selectbox(
            "Pipeline:",
            ["fc", "fc_gsr", "ec"],
            key="submit_group_scan_pipeline",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
    with col2:
        st.caption(ui_help.inline_guidance("side_effect.scan_hpc"))
        scan_btn = st.button("🔍 Scan HPC", key="group_scan_hpc_btn", use_container_width=True, help=ui_help.resolve_tooltip("side_effect.scan_hpc"))
    
    if scan_btn:
        st.session_state["submit_group_scan_results"] = None
        st_status = st.status("Scanning HPC…", expanded=True)
        try:
            with st_status:
                st.write("Connecting to HPC and searching for group stats outputs…")
                results = _scan_hpc_group_stats(config, pipeline, Path(bids_root))
                st.session_state["submit_group_scan_results"] = results
                
                if not results:
                    st.info("No group stats outputs found on HPC for this pipeline.")
                else:
                    missing = [s for s in results if results[s]["missing"]]
                    st.success(f"✅ Found {len(results)} analysis outputs ({len(missing)} not synced locally).")
        except Exception as exc:
            st.error(f"Scan failed: {exc}")
    
    # Initialize download-in-progress flag
    st.session_state.setdefault("submit_group_download_in_progress", False)
    
    # Display scan results
    if st.session_state.get("submit_group_scan_results"):
        results = st.session_state["submit_group_scan_results"]
        for seed_id in sorted(results.keys()):
            info = results[seed_id]
            if info["missing"]:
                with st.container(border=True):
                    st.markdown(f"**{seed_id}** ⚠️ Not synced")
                    cols = st.columns(len(info["remote"]))
                    for i, remote_path in enumerate(info["remote"]):
                        with cols[i]:
                            st.caption(ui_help.inline_guidance("side_effect.download_from_hpc"))
                            if st.button(f"⬇️ Download\n`{Path(remote_path).name}`", 
                                       key=f"group_dl_{seed_id}_{i}",
                                       disabled=st.session_state.get("submit_group_download_in_progress", False),
                                       use_container_width=True,
                                       help=ui_help.resolve_tooltip("side_effect.download_from_hpc"),
):
                                st.session_state["submit_group_download_in_progress"] = True
                                st_prog = st.progress(0.0, text="Downloading…")
                                try:
                                    def _prog(msg, val):
                                        st_prog.progress(val, text=msg)
                                    _download_group_scan_result(
                                        config,
                                        pipeline,
                                        remote_path,
                                        Path(bids_root),
                                        _prog
                                    )
                                    st.success(f"✅ Downloaded {Path(remote_path).name}")
                                except Exception as e:
                                    st.error(f"Download failed: {e}")
                                finally:
                                    st.session_state["submit_group_download_in_progress"] = False
                                    st.rerun()



#: Marker files that identify a canonical **network matrix** run directory.
#: For these the scan records the exact run directory (the file's parent), not
#: the broad ``group/network`` directory, so several atlas / measure / contrast /
#: method runs cannot collapse into one entry.
_MATRIX_RUN_MARKERS = frozenset(
    {"tstat.tsv", "significant_edges.tsv", "report.json"}
)


def _is_canonical_matrix_run_path(parts: tuple, group_idx: int) -> bool:
    """True only for ``.../group/network/atlas-<a>/measure-<m>/<c>/<method>/<marker>``.

    A marker file found anywhere else (for example a ``report.json`` under a
    legacy seed or voxel directory) is **not** a canonical matrix run, so it
    must not create a duplicate matrix result.
    """
    if len(parts) != group_idx + 7:
        return False
    atlas_part = parts[group_idx + 2]
    measure_part = parts[group_idx + 3]
    return (
        parts[group_idx + 1] == "network"
        and atlas_part.startswith("atlas-")
        and len(atlas_part) > len("atlas-")
        and measure_part.startswith("measure-")
        and len(measure_part) > len("measure-")
    )


def _parse_hpc_group_stats_find(
    stdout: str,
    remote_base: str,
    bids_root: Path,
) -> dict:
    """Parse ``find`` output into the download-tab scan result.

    Pure: no SSH and no HPC.  Legacy voxel / mixed-design / HDF5 markers keep
    their historical behaviour (analysis root up to the seed level, keyed by
    the seed / measure name).  Matrix run markers resolve to the **exact run
    directory** and use a unique relative run key, so multiple
    atlas/measure/contrast/method runs stay distinct.  A matrix marker outside
    the canonical ``group/network/atlas-*/measure-*/<contrast>/<method>``
    structure is skipped entirely.
    """
    results: dict = {}
    seen_remotes: set = set()

    for line in (stdout or "").strip().splitlines():
        line = line.strip()
        if not line:
            continue

        try:
            parts = Path(line).parts
            group_idx = parts.index("group")
        except (ValueError, IndexError):
            continue

        if len(parts) <= group_idx + 1:
            continue

        if parts[-1] in _MATRIX_RUN_MARKERS:
            # Only a canonical network run directory counts as a current matrix
            # run. A report.json / tstat.tsv / significant_edges.tsv under a
            # legacy seed or voxel path is skipped entirely: it must neither
            # create a duplicate matrix result nor a new legacy entry.
            if not _is_canonical_matrix_run_path(parts, group_idx):
                continue
            # Exact run directory = the marker's parent.
            analysis_root = str(Path(*parts[:-1]))
            try:
                run_key = Path(analysis_root).relative_to(remote_base).as_posix()
            except ValueError:
                run_key = str(Path(*parts[group_idx + 1:-1]))
        elif len(parts) > group_idx + 2 and parts[group_idx + 1] == "seed":
            # Legacy: seed context, output root up to the seed_id.
            run_key = parts[group_idx + 2]
            analysis_root = str(Path(*parts[:group_idx + 3]))
        else:
            # Legacy: alff / reho / other measure-type context.
            run_key = parts[group_idx + 1]
            analysis_root = str(Path(*parts[:group_idx + 2]))

        if analysis_root in seen_remotes:
            continue
        seen_remotes.add(analysis_root)

        if run_key not in results:
            results[run_key] = {"local": [], "remote": [], "missing": False}

        results[run_key]["remote"].append(analysis_root)

        try:
            relative = Path(analysis_root).relative_to(remote_base)
            local_path = Path(bids_root) / relative
            if not local_path.exists():
                results[run_key]["missing"] = True
            else:
                results[run_key]["local"].append(str(local_path))
        except ValueError:
            results[run_key]["missing"] = True

    return results


def _scan_hpc_group_stats(
    config: dict,
    pipeline: str,
    bids_root: Path,
    connection: Any = None,
) -> dict:
    """SSH to HPC and find group stats output directories by scanning for result files.

    Searches for marker files indicating completed analyses:
    - Voxel stats: tstat*.nii.gz, zthresh*.nii.gz
    - Matrix stats: *connectivity_matrix.h5, matrix_stats.csv, and the canonical
      network-matrix run markers tstat.tsv, significant_edges.tsv, report.json
    - Mixed-design: randomise_tstat*.nii.gz, lmm_output/*.nii.gz

    ``connection`` may be supplied (tests pass a fake) so no SSH is opened.

    Returns dict:
    {
      <run key>: {
        "local": [...],  # paths to local output dirs
        "remote": [...],  # paths to remote output dirs
        "missing": bool,  # True if any remote outputs not synced locally
      }
    }
    """
    from utils.hpc import HPCConfig, HPCConnection  # noqa: PLC0415

    hpc_cfg = HPCConfig.from_config(config)
    created = connection is None
    conn = HPCConnection(hpc_cfg) if created else connection
    if created:
        conn.connect()
    try:
        remote_dir = f"{hpc_cfg.remote_base}/derivatives/connectivity/{pipeline}/group"
        # Find result files: voxel/matrix output markers in group directories
        cmd = (
            f"find {remote_dir} -type f \\( -name 'tstat*.nii.gz' "
            "-o -name 'zthresh*.nii.gz' "
            "-o -name '*connectivity_matrix.h5' "
            "-o -name 'matrix_stats.csv' "
            "-o -name 'randomise_tstat*.nii.gz' "
            "-o -name 'tstat.tsv' "
            "-o -name 'significant_edges.tsv' "
            "-o -name 'report.json' "
            "\\) 2>/dev/null"
        )
        stdout, stderr, exit_code = conn.execute(cmd, timeout=120)
        if exit_code != 0:
            raise RuntimeError(f"HPC find command failed for {remote_dir}: {stderr}")
    finally:
        if created:
            conn.disconnect()

    return _parse_hpc_group_stats_find(stdout, hpc_cfg.remote_base, Path(bids_root))


def _download_group_scan_result(
    config: dict,
    pipeline: str,
    remote_path: str,
    bids_root: Path,
    progress: Any,
) -> None:
    """rsync a specific group stats output dir from HPC to local."""
    from utils.hpc import HPCConfig  # noqa: PLC0415
    
    hpc_cfg = HPCConfig.from_config(config)
    remote_src = f"{hpc_cfg.user}@{hpc_cfg.host}:{remote_path}/"
    ssh_opts = f"ssh -p {hpc_cfg.port} -o StrictHostKeyChecking=no -o BatchMode=yes"
    
    # Determine local destination based on remote path
    remote_path_obj = Path(remote_path)
    try:
        relative = remote_path_obj.relative_to(hpc_cfg.remote_base)
        local_dest = bids_root / relative
    except ValueError:
        raise RuntimeError(f"Cannot determine local path for {remote_path}")
    
    local_dest.mkdir(parents=True, exist_ok=True)
    
    cmd = [
        "rsync", "-az", "--progress",
        "-e", ssh_opts,
        remote_src,
        str(local_dest) + "/",
    ]
    
    progress("Downloading…", 0.1)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if result.returncode != 0:
        raise RuntimeError(f"rsync failed: {result.stderr[:500]}")
    progress("Done", 1.0)


def _render_submit_tab(config: dict, bids_root: Any) -> None:
    default_participants_path = _default_participants_path(str(bids_root))

    # --- Session state defaults ---
    st.session_state.setdefault(f"{STATE_PREFIX}template", "Voxel")
    st.session_state.setdefault(f"{STATE_PREFIX}kind", "Voxel")
    st.session_state.setdefault(f"{STATE_PREFIX}pipeline", "fc")
    st.session_state.setdefault(f"{STATE_PREFIX}group_csv", default_participants_path)
    st.session_state.setdefault(f"{STATE_PREFIX}out_root", _DEFAULT_OUT_ROOT)
    # Voxel defaults — pre-fill dilated mask (AGENTS.md §6)
    _dilated_mask_path = str(Path(bids_root) / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz")
    st.session_state.setdefault(f"{STATE_PREFIX}measure", "alff")
    st.session_state.setdefault(f"{STATE_PREFIX}contrast", "ses-02_minus_ses-01")
    st.session_state.setdefault(f"{STATE_PREFIX}method", "GRF")
    st.session_state.setdefault(f"{STATE_PREFIX}n_perms", 5000)
    st.session_state.setdefault(f"{STATE_PREFIX}mask", _dilated_mask_path)
    # Matrix defaults
    st.session_state.setdefault(f"{STATE_PREFIX}matrix_kind", "network")
    st.session_state.setdefault(f"{STATE_PREFIX}atlas", "")
    st.session_state.setdefault(f"{STATE_PREFIX}seed_id", "")
    st.session_state.setdefault(f"{STATE_PREFIX}matrix_measure", "pearson")
    st.session_state.setdefault(f"{STATE_PREFIX}mat_contrast", "ses-02_minus_ses-01")
    st.session_state.setdefault(f"{STATE_PREFIX}mat_method", "paired_t_fdr")
    st.session_state.setdefault(f"{STATE_PREFIX}threshold", 3.1)
    st.session_state.setdefault(f"{STATE_PREFIX}alpha", 0.05)
    st.session_state.setdefault(f"{STATE_PREFIX}mat_n_perms", 5000)
    st.session_state.setdefault(f"{STATE_PREFIX}last_command", "")
    # Mixed-design defaults
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_pipeline", "fc")
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_measure", "pearson")
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_seeds", [])
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_n_perm", 5000)
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_correction", "TFCE")
    st.session_state.setdefault(
        f"{STATE_PREFIX}mixed_mask",
        str(Path(bids_root) / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"),
    )
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_execution", "Local")
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_test_mode", False)
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_zmaps_valid", False)
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_validation_result", None)
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_canonical_csv", default_participants_path)
    st.session_state.setdefault(f"{STATE_PREFIX}mixed_map_type", "Seed FC")

    # --- Template Selector ---
    st.markdown("### 📋 Analysis Template")
    template = st.selectbox(
        "Choose analysis type:",
        [
            "Voxel-level Group Stats (existing)",
            "Matrix-level Group Stats (existing)",
            "Mixed-Design Group Analysis (pre/post × 2 groups)",
            "Custom Voxel Model (structured builder)",
        ],
        index=0 if st.session_state.get(f"{STATE_PREFIX}template") == "Voxel" else 1 if st.session_state.get(f"{STATE_PREFIX}template") == "Matrix" else 2 if st.session_state.get(f"{STATE_PREFIX}template") == "MixedDesign" else 3,
        key=f"{STATE_PREFIX}template_widget",
        help=ui_help.resolve_tooltip("control.select_view"),
)
    
    # Map template to kind.  "Custom Voxel Model" is tested first because its
    # label also contains "Voxel"; the ordering below is therefore significant.
    kind = "CustomVoxel" if "Custom Voxel Model" in template else "Voxel" if "Voxel" in template else "Matrix" if "Matrix" in template else "MixedDesign"
    st.session_state[f"{STATE_PREFIX}template"] = kind
    
    st.markdown("---")

    # ===== Custom voxel model (structured builder) =====
    if kind == "CustomVoxel":
        from utils.group_voxel_builder_ui import render_custom_voxel_builder

        render_custom_voxel_builder(config, bids_root)
        return

    # ===== Mixed-Design TFCE =====
    if kind == "MixedDesign":
        import numpy as np
        _render_mixed_design_section(config, bids_root)
        return

    # ===== Original Voxel/Matrix workflows =====
    
    # --- Common: pipeline + paths ---
    pipeline = st.selectbox(
        "Pipeline",
        KNOWN_PIPELINES,
        index=KNOWN_PIPELINES.index(st.session_state.get(f"{STATE_PREFIX}pipeline", "fc")),
        key=f"{STATE_PREFIX}pipeline_widget",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
)
    st.session_state[f"{STATE_PREFIX}pipeline"] = pipeline

    group_csv = st.text_input(
        "participants.tsv path",
        value=st.session_state.get(f"{STATE_PREFIX}group_csv", default_participants_path),
        key=f"{STATE_PREFIX}csv_widget",
        help=ui_help.resolve_tooltip("control.enter_path"),
)
    st.session_state[f"{STATE_PREFIX}group_csv"] = group_csv

    out_root = st.text_input(
        "Output root",
        value=st.session_state.get(f"{STATE_PREFIX}out_root", _DEFAULT_OUT_ROOT),
        key=f"{STATE_PREFIX}out_root_widget",
        help=ui_help.resolve_tooltip("control.enter_path"),
)
    st.session_state[f"{STATE_PREFIX}out_root"] = out_root

    contrast_opts = _build_contrast_options(group_csv)

    st.markdown("---")

    # ================================================================
    # VOXEL branch
    # ================================================================
    if kind == "Voxel":
        st.subheader("🗺️ Voxel-level settings")

        # Build measure options: alff, reho, + seed-<id>
        seed_ids = _scan_seed_ids(str(bids_root), pipeline)
        measure_opts = ["alff", "reho"] + [f"seed-{sid}" for sid in seed_ids]
        cur_measure = st.session_state.get(f"{STATE_PREFIX}measure", "alff")
        if cur_measure not in measure_opts:
            cur_measure = "alff"

        measure = st.selectbox(
            "Measure",
            measure_opts,
            index=measure_opts.index(cur_measure),
            key=f"{STATE_PREFIX}measure_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
        st.session_state[f"{STATE_PREFIX}measure"] = measure

        contrast = st.selectbox(
            "Contrast",
            contrast_opts,
            index=contrast_opts.index(
                st.session_state.get(f"{STATE_PREFIX}contrast", contrast_opts[0])
            ) if st.session_state.get(f"{STATE_PREFIX}contrast") in contrast_opts else 0,
            key=f"{STATE_PREFIX}contrast_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
        st.session_state[f"{STATE_PREFIX}contrast"] = contrast

        method = st.selectbox(
            "Correction method",
            ["GRF", "TFCE", "FDR"],
            index=["GRF", "TFCE", "FDR"].index(
                st.session_state.get(f"{STATE_PREFIX}method", "GRF")
            ),
            key=f"{STATE_PREFIX}method_widget",
            help=ui_help.resolve_tooltip("control.select_view"),
)
        st.session_state[f"{STATE_PREFIX}method"] = method

        if method == "TFCE":
            n_perms = st.number_input(
                "n_permutations",
                min_value=100,
                max_value=50000,
                value=st.session_state.get(f"{STATE_PREFIX}n_perms", 5000),
                step=100,
                key=f"{STATE_PREFIX}nperms_widget",
                help=ui_help.resolve_tooltip("control.enter_number"),
)
            st.session_state[f"{STATE_PREFIX}n_perms"] = int(n_perms)
            if n_perms < 1000:
                st.warning("⚠️ <1000 permutations gives unreliable p-values.")
        else:
            n_perms = None

        mask = st.text_input(
            "Brain mask path",
            value=st.session_state.get(f"{STATE_PREFIX}mask", _dilated_mask_path),
            key=f"{STATE_PREFIX}mask_widget",
            help=ui_help.resolve_tooltip("control.enter_path")
        )
        st.session_state[f"{STATE_PREFIX}mask"] = mask
        if not mask:
            st.warning("⚠️ No mask provided — scripts will auto-detect, but dilated mask is strongly recommended.")
        elif not Path(mask).exists():
            st.warning(f"⚠️ Mask file not found on this machine: `{mask}`")

        group_opts: dict[str, Any] = {
            "kind": "voxel",
            "pipeline": pipeline,
            "measure": measure,
            "contrast": contrast,
            "method": method,
            "group_csv": group_csv,
            "out": out_root,
            "bids_root": str(bids_root),
        }
        if mask:
            group_opts["mask"] = mask
        if n_perms is not None:
            group_opts["n_permutations"] = n_perms

    # ================================================================
    # MATRIX branch
    # ================================================================
    else:
        st.subheader("🔢 Matrix-level settings")

        matrix_kind = st.selectbox(
            "Matrix kind",
            ["network", "seed"],
            index=["network", "seed"].index(
                st.session_state.get(f"{STATE_PREFIX}matrix_kind", "network")
            ),
            key=f"{STATE_PREFIX}matkind_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
        st.session_state[f"{STATE_PREFIX}matrix_kind"] = matrix_kind

        if matrix_kind == "network":
            available_atlases = _discover_atlas_ids(str(bids_root), pipeline)
            if available_atlases:
                atlas = st.selectbox(
                    "Atlas",
                    available_atlases,
                    index=0,
                    key=f"{STATE_PREFIX}atlas_widget",
                    help=ui_help.resolve_tooltip("control.select_subject_session"),
)
            else:
                st.warning(
                    "No XCP-D atlas outputs were found for this pipeline, so no atlas "
                    "is listed. Nothing is pre-selected: enter the atlas ID to use, "
                    "or run XCP-D first."
                )
                atlas = st.text_input(
                    "Atlas (no XCP-D outputs found on disk, enter manually)",
                    value=st.session_state.get(f"{STATE_PREFIX}atlas", ""),
                    key=f"{STATE_PREFIX}atlas_manual",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
)
            st.session_state[f"{STATE_PREFIX}atlas"] = atlas
            seed_id_val = None
        else:
            seed_ids = _scan_seed_ids(str(bids_root), pipeline)
            if seed_ids:
                seed_id_val = st.selectbox(
                    "Seed ID",
                    seed_ids,
                    key=f"{STATE_PREFIX}seedid_widget",
                    help=ui_help.resolve_tooltip("control.select_subject_session"),
)
            else:
                seed_id_val = st.text_input(
                    "Seed ID (no outputs found on disk, enter manually)",
                    key=f"{STATE_PREFIX}seedid_manual",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
)
            st.session_state[f"{STATE_PREFIX}seed_id"] = seed_id_val
            atlas = None

        matrix_measure = st.selectbox(
            "Measure",
            ["pearson", "spearman", "partial_correlation", "plv", "wpli",
             "coherence", "amplitude_envelope_correlation", "mutual_information"],
            key=f"{STATE_PREFIX}matmeasure_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
)
        st.session_state[f"{STATE_PREFIX}matrix_measure"] = matrix_measure

        matrix_contrast_opts = list(_MATRIX_SUPPORTED_CONTRASTS)
        stored_mat_contrast = st.session_state.get(f"{STATE_PREFIX}mat_contrast")
        mat_contrast = st.selectbox(
            "Contrast",
            matrix_contrast_opts,
            index=(
                matrix_contrast_opts.index(stored_mat_contrast)
                if stored_mat_contrast in matrix_contrast_opts
                else 0
            ),
            key=f"{STATE_PREFIX}mat_contrast_widget",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        st.session_state[f"{STATE_PREFIX}mat_contrast"] = mat_contrast
        if mat_contrast == "walking_minus_control_delta":
            st.caption("Post−Pre change: Walking − Control (Group×Time ANCOVA).")
        else:
            st.caption("Post−Pre change: ses-02 − ses-01 (paired within-subject).")

        _valid_mat_cov_default = [
            c for c in (st.session_state.get(f"{STATE_PREFIX}mat_covariates") or [])
            if c in _SUPPORTED_COVARIATES
        ]
        mat_covariates = st.multiselect(
            "Covariates (optional ANCOVA adjustment)",
            options=list(_SUPPORTED_COVARIATES),
            default=_valid_mat_cov_default,
            format_func=lambda c: _COVARIATE_LABELS.get(c, c),
            key=f"{STATE_PREFIX}mat_covariates_widget",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        st.session_state[f"{STATE_PREFIX}mat_covariates"] = mat_covariates
        mat_cov_tuple = _parse_covariates(mat_covariates)
        mat_cov_csv = ",".join(mat_cov_tuple)

        mat_execution = st.radio(
            "Execution location",
            ["HPC", "Local"],
            index=["HPC", "Local"].index(
                st.session_state.get(f"{STATE_PREFIX}mat_execution", "HPC")
            ),
            horizontal=True,
            key=f"{STATE_PREFIX}mat_execution_widget",
            help=ui_help.resolve_tooltip("control.select_execution_target"),
        )
        st.session_state[f"{STATE_PREFIX}mat_execution"] = mat_execution

        mat_method = st.selectbox(
            "Statistical method",
            ["paired_t_fdr", "nbs", "tfnbs"],
            index=["paired_t_fdr", "nbs", "tfnbs"].index(
                st.session_state.get(f"{STATE_PREFIX}mat_method", "paired_t_fdr")
            ),
            key=f"{STATE_PREFIX}matmethod_widget",
            help=ui_help.resolve_tooltip("control.select_view"),
)
        st.session_state[f"{STATE_PREFIX}mat_method"] = mat_method

        threshold_val: float | None = None
        mat_n_perms = 5000
        if mat_method in ("nbs", "tfnbs"):
            threshold_val = st.number_input(
                "Threshold (t-stat)",
                value=float(st.session_state.get(f"{STATE_PREFIX}threshold", 3.1)),
                step=0.1,
                key=f"{STATE_PREFIX}thresh_widget",
                help=ui_help.resolve_tooltip("control.enter_number"),
)
            st.session_state[f"{STATE_PREFIX}threshold"] = threshold_val

        mat_n_perms = st.number_input(
            "n_permutations",
            min_value=100,
            max_value=50000,
            value=st.session_state.get(f"{STATE_PREFIX}mat_n_perms", 5000),
            step=100,
            key=f"{STATE_PREFIX}matperms_widget",
            help=ui_help.resolve_tooltip("control.enter_number"),
)
        st.session_state[f"{STATE_PREFIX}mat_n_perms"] = int(mat_n_perms)

        alpha = st.number_input(
            "Alpha",
            value=float(st.session_state.get(f"{STATE_PREFIX}alpha", 0.05)),
            step=0.01,
            min_value=0.001,
            max_value=0.2,
            key=f"{STATE_PREFIX}alpha_widget",
            help=ui_help.resolve_tooltip("control.enter_number"),
)
        st.session_state[f"{STATE_PREFIX}alpha"] = alpha

        group_opts = {
            "kind": "matrix",
            "matrix_kind": matrix_kind,
            "pipeline": pipeline,
            "measure": matrix_measure,
            "contrast": mat_contrast,
            "method": mat_method,
            "group_csv": group_csv,
            "out": out_root,
            "bids_root": str(bids_root),
            "n_permutations": int(mat_n_perms),
            "alpha": alpha,
        }
        if atlas:
            group_opts["atlas"] = atlas
        if seed_id_val:
            group_opts["seed_id"] = seed_id_val
        if threshold_val is not None:
            group_opts["threshold"] = threshold_val
        if mat_cov_csv:
            group_opts["covariates"] = mat_cov_csv
            group_opts["participants_tsv"] = group_csv

        # Network matrix runs ALWAYS land in the canonical run directory beneath
        # the project, regardless of the generic "Output root" value, so the
        # Matrix Results viewer and the HPC scan can discover them.  The
        # generic output root applies to voxel and seed matrix outputs only; it
        # is never silently ignored — the caption below says so explicitly.
        if matrix_kind == "network" and atlas:
            try:
                resolved_out = _canonical_matrix_run_relpath(
                    pipeline,
                    atlas,
                    matrix_measure,
                    mat_contrast,
                    mat_method,
                    covariates=mat_cov_tuple,
                )
            except ValueError as exc:
                st.error(f"Cannot resolve the canonical matrix output directory: {exc}")
            else:
                group_opts["out"] = resolved_out
                st.caption(
                    "Network matrix outputs always use the canonical location "
                    f"`{resolved_out}` beneath the project. The generic "
                    "**Output root** above applies to voxel and seed matrix "
                    "outputs only; it is not used for network matrix runs."
                )
                st.caption(ui_help.resolve_documentation("control.display_derived_path"))

    st.markdown("---")

    # --- Manifest preflight ---
    manager = ConnectivityWorkflowManager(config)

    st.subheader("🔎 Manifest preflight")
    if kind == "Voxel":
        input_pattern = (
            Path(str(bids_root))
            / "derivatives" / "connectivity" / pipeline
            / "sub-*" / "ses-*"
            / group_opts.get("measure", "alff")
        )
        matches = list(Path(str(bids_root)).glob(
            f"derivatives/connectivity/{pipeline}/sub-*/ses-*/{group_opts.get('measure', 'alff')}*"
        ))
        if matches:
            st.success(f"Found {len(matches)} matching input files.")
        else:
            st.warning("⚠️ No matching input files found. Verify subject-level outputs exist.")
    else:
        # Count matrix files
        mat_glob = f"derivatives/connectivity/{pipeline}/sub-*/ses-*/{matrix_kind}/**/*.tsv"
        matches = list(Path(str(bids_root)).glob(mat_glob))
        if matches:
            st.success(f"Found {len(matches)} matrix files for '{matrix_kind}'.")
        else:
            st.warning("⚠️ No matrix files found. Verify subject-level outputs exist.")

    # --- Command preview ---
    _is_local_matrix = (
        kind != "Voxel"
        and st.session_state.get(f"{STATE_PREFIX}mat_execution", "HPC") == "Local"
    )

    def _build_local_matrix_argv() -> list[str]:
        manager._require_explicit_matrix_kind(group_opts)
        manager._require_network_matrix_atlas(group_opts)
        script_path = Path(__file__).resolve().parents[2] / "script" / "group_matrix_stats.py"
        argv = [
            sys.executable,
            str(script_path),
            "--bids-root", str(bids_root),
            "--pipeline", pipeline,
            "--kind", group_opts["matrix_kind"],
            "--measure", group_opts["measure"],
            "--contrast", group_opts["contrast"],
            "--method", group_opts["method"],
            "--n-permutations", str(group_opts["n_permutations"]),
            "--alpha", str(group_opts["alpha"]),
            "--group-csv", str(group_opts["group_csv"]),
            "--out", str(group_opts["out"]),
        ]
        if group_opts.get("atlas"):
            argv.extend(["--atlas", str(group_opts["atlas"])])
        if group_opts.get("seed_id"):
            argv.extend(["--seed-id", str(group_opts["seed_id"])])
        if group_opts.get("threshold") is not None:
            argv.extend(["--threshold", str(group_opts["threshold"])])
        if group_opts.get("covariates"):
            argv.extend(["--covariates", str(group_opts["covariates"])])
        if group_opts.get("participants_tsv"):
            argv.extend(["--participants-tsv", str(group_opts["participants_tsv"])])
        return argv

    if st.button("🔍 Build command preview", key=f"{STATE_PREFIX}preview_btn", help=ui_help.resolve_tooltip("control.preview")):
        try:
            if _is_local_matrix:
                import shlex as _shlex
                cmd = " ".join(_shlex.quote(x) for x in _build_local_matrix_argv())
            else:
                cmd = manager.build_group_level_command(group_opts)
            st.session_state[f"{STATE_PREFIX}last_command"] = cmd
        except Exception as exc:
            st.error(f"Command build failed: {exc}")

    if st.session_state.get(f"{STATE_PREFIX}last_command"):
        st.code(st.session_state[f"{STATE_PREFIX}last_command"], language="bash")

    # --- Dry-run / Submit ---
    col_dry, col_sub = st.columns(2)
    with col_dry:
        if st.button("🏃 Dry-run", key=f"{STATE_PREFIX}dryrun_btn", help=ui_help.resolve_tooltip("control.preview")):
            try:
                if _is_local_matrix:
                    import shlex as _shlex
                    cmd = " ".join(_shlex.quote(x) for x in _build_local_matrix_argv())
                else:
                    dry_opts = dict(group_opts, dry_run=True)
                    cmd = manager.build_group_level_command(dry_opts)
                st.session_state[f"{STATE_PREFIX}last_command"] = cmd
                st.success("Dry-run command built (not submitted).")
                st.code(cmd, language="bash")
            except Exception as exc:
                st.error(f"Dry-run failed: {exc}")

    with col_sub:
        if _is_local_matrix:
            st.caption(ui_help.inline_guidance("side_effect.run_local_analysis"))
            clicked_local_mat = st.button(
                "Start local matrix analysis",
                key=f"{STATE_PREFIX}mat_run_local_btn",
                type="primary",
                help=ui_help.resolve_tooltip("side_effect.run_local_analysis"),
            )
            clicked_hpc_submit = False
        else:
            st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
            clicked_hpc_submit = st.button(
                "🚀 Submit",
                key=f"{STATE_PREFIX}submit_btn",
                type="primary",
                help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
            )
            clicked_local_mat = False

        if clicked_local_mat:
            import json as _json
            try:
                argv = _build_local_matrix_argv()
            except Exception as exc:
                st.error(f"Local matrix validation failed: {exc}")
                return
            with st.spinner("Running group matrix statistics locally…"):
                try:
                    proc = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
                except Exception as exc:
                    st.error(f"Local execution failed: {exc}")
                else:
                    if proc.returncode != 0:
                        st.error(
                            f"Group matrix stats failed (exit {proc.returncode}):\n```\n"
                            f"{(proc.stderr or proc.stdout)[-2000:]}\n```"
                        )
                    else:
                        out_path = Path(group_opts["out"])
                        if not out_path.is_absolute():
                            out_path = Path(str(bids_root)) / out_path
                        report_file = out_path / "report.json"
                        st.success(f"✅ Matrix group analysis completed! Output: `{group_opts['out']}`")
                        if report_file.is_file():
                            rpt = _json.loads(report_file.read_text(encoding="utf-8"))
                            m1, m2, m3, m4 = st.columns(4)
                            m1.metric("Subjects", rpt.get("n_subjects", "—"))
                            m2.metric("Residual df", rpt.get("df", "—"))
                            m3.metric("Significant edges", rpt.get("n_significant", "—"))
                            m4.metric("Runtime (s)", rpt.get("runtime_s", "—"))
        elif clicked_hpc_submit:
            try:
                hpc_opts = dict(group_opts)
                if kind != "Voxel":
                    from utils.hpc import HPCConfig as _HPCCfgMat
                    hpc_cfg_mat = _HPCCfgMat.from_config(config)
                    remote_base = hpc_cfg_mat.remote_base
                    if hpc_cfg_mat.partition:
                        hpc_opts["partition"] = hpc_cfg_mat.partition
                    if hpc_cfg_mat.account:
                        hpc_opts["account"] = hpc_cfg_mat.account
                    if hpc_cfg_mat.conda_env:
                        hpc_opts["conda_env"] = hpc_cfg_mat.conda_env
                    if remote_base:
                        hpc_opts["bids_root"] = remote_base
                        hpc_opts["log_dir"] = f"{remote_base}/logs"
                        local_root_str = str(bids_root)
                        for pkey in ("group_csv", "participants_tsv"):
                            pval = hpc_opts.get(pkey)
                            if pval and str(pval).startswith(local_root_str):
                                hpc_opts[pkey] = str(pval).replace(local_root_str, remote_base, 1)
                            elif pval and Path(str(pval)).is_absolute() and Path(str(pval)).is_file():
                                remote_tsv_dir = f"{remote_base}/tmp/group_stats_subsets"
                                subprocess.run(
                                    [
                                        "rsync", "-a", "--mkpath", str(pval),
                                        "-e", f"ssh -p {hpc_cfg_mat.port or 22}",
                                        f"{hpc_cfg_mat.user}@{hpc_cfg_mat.host}:{remote_tsv_dir}/",
                                    ],
                                    capture_output=True, text=True, timeout=30, check=True,
                                )
                                hpc_opts[pkey] = f"{remote_tsv_dir}/{Path(str(pval)).name}"
                sub_obj = manager.submit("group_stats", hpc_opts, [], dry_run=False)
                job_id = sub_obj.job_id if sub_obj else "unknown"
                st.success(f"✅ Submitted! Job ID: **{job_id}**")
                if st.button("📡 Track on HPC monitor", key=f"{STATE_PREFIX}track_btn", help=ui_help.resolve_tooltip("control.track_job")):
                    st.session_state["hpc_monitor_job_id"] = job_id
            except Exception as exc:
                st.error(f"Submission failed: {exc}")


def render() -> None:
    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.analysis"))

    st.title("📤 Submit Group Statistics")

    config = _get_config()
    _raw_root = (
        config.get("paths", {}).get("project_root")
        or config.get("project_root")
        or config.get("paths", {}).get("bids_root")
        or "."
    )
    # Fall back to repo root when config contains an unexpanded template variable
    if "${" in str(_raw_root):
        bids_root = str(Path(__file__).resolve().parents[2])
    else:
        bids_root = _raw_root

    tabs = st.tabs(["⚙️ Submit", "📡 Monitor", "⬇️ Download"])

    with tabs[0]:
        _render_submit_tab(config, bids_root)

    with tabs[1]:
        _render_monitor_tab(config, bids_root)

    with tabs[2]:
        _render_download_tab(config, bids_root)


if __name__ == "__main__":
    render()
