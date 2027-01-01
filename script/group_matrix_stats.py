#!/usr/bin/env python3
"""
group_matrix_stats.py — Group statistics over parcel-level connectivity matrices.

Supported methods
-----------------
paired_t_fdr
    Paired t-test per edge, BH-FDR correction across all edges.
    Parametric, fast.  No threshold parameter required.

nbs
    Network-Based Statistic (Zalesky et al. 2010).
    Threshold edge-level t-statistic to build a graph, find connected
    components, permute (sign-flip for paired data) to build null
    distribution of maximum component edge-count; corrected p-value per
    component = fraction of nulls ≥ observed size.

tfnbs
    Threshold-Free NBS (Baggio et al. 2018).
    TFCE-like integral enhancement on the edge-statistic graph;
    permutation-based (max-statistic) FWER correction per edge.

Supported contrasts
-------------------
ses-02_minus_ses-01
    Paired within-subject contrast: X₂ − X₁.

Input discovery
---------------
kind=network
    derivatives/connectivity/{pipeline}/sub-XX/ses-YY/network/
    atlas-{atlas}/sub-XX_ses-YY_atlas-{atlas}_measure-{measure}_relmat[z].tsv

kind=seed
    derivatives/connectivity/{pipeline}/sub-XX/ses-YY/seed/{seed-id}/
    *_atlas-{seed-target-atlas}_measure-{measure}_seed-to-parcel.tsv

Outputs (in --out directory)
----------------------------
tstat.tsv            parcel × parcel (or 1 × N) t-statistic matrix
pcorr.tsv            corrected p-value matrix (same shape)
significant_edges.tsv  long-format: parcel_i, parcel_j, t, p_corr, sig
report.json          method params, N, runtime, RNG seed
report.html          summary + embedded -log10(p) heatmap
components.tsv       [NBS only] component_id, size, p, member_edges

Usage
-----
python script/group_matrix_stats.py \\
    --bids-root /home/clivewong/proj/longevity \\
    --pipeline fc \\
    --kind network \\
    --atlas 4S256Parcels \\
    --measure pearson \\
    --contrast ses-02_minus_ses-01 \\
    --method nbs \\
    --threshold 3.1 \\
    --n-permutations 5000 \\
    --alpha 0.05 \\
    --group-csv /home/clivewong/proj/longevity/bids/participants.tsv \\
    --out derivatives/connectivity/group/matrix/fc/ses-02_minus_ses-01/4S256Parcels/pearson/nbs/
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from io import BytesIO
from pathlib import Path
from typing import Optional

import networkx as nx
import numpy as np
import pandas as pd
from scipy import stats
from statsmodels.stats.multitest import fdrcorrection

# ---------------------------------------------------------------------------
# Repo path setup
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from connectivity_measures import fisher_z, CORRELATION_TYPE  # noqa: E402
from group_covariate_utils import (  # noqa: E402
    build_delta_ancova_design,
    canonical_covariate_slug,
    load_participants_covariates,
    parse_covariates,
)
from utils.xcpd_outputs import XcpdDiscovery  # noqa: E402

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Maps contrast name → (session_a, session_b) so diff = ses_b − ses_a
CONTRAST_PATTERNS: dict[str, tuple[str, str]] = {
    "ses-02_minus_ses-01": ("ses-01", "ses-02"),
    "walking_minus_control_delta": ("ses-01", "ses-02"),
}

TWO_GROUP_CONTRASTS = frozenset({"walking_minus_control_delta"})

METHODS = {"paired_t_fdr", "nbs", "tfnbs"}


def load_group_metadata(group_csv: Path) -> pd.DataFrame:
    """Load strictly non-PHI participant metadata (never reads 'Name')."""
    return load_participants_covariates(group_csv)

# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def find_network_matrix(
    bids_root: Path,
    pipeline: str,
    subject: str,
    session: str,
    atlas: str,
    measure: str,
) -> Optional[Path]:
    """Return path to network relmat TSV for one (subject, session), or None.

    Checks canonical ``relmat-z.tsv`` (written by
    ``compute_network_connectivity_xcpd.py`` per ``AGENTS.md §5``) first for
    correlation-type measures, falling back only to legacy ``relmatz.tsv`` if
    the canonical file is absent (never raw un-transformed ``relmat.tsv``).
    """
    z_suffixes = ("-z", "z") if measure in CORRELATION_TYPE else ("",)
    conn_dir = (
        bids_root
        / "derivatives"
        / "connectivity"
        / pipeline
        / subject
        / session
        / "network"
        / f"atlas-{atlas}"
    )
    if not conn_dir.exists():
        return None
    for z in z_suffixes:
        exact = conn_dir / f"{subject}_{session}_atlas-{atlas}_measure-{measure}_relmat{z}.tsv"
        if exact.exists():
            return exact
        matches = sorted(conn_dir.glob(f"*_measure-{measure}_relmat{z}.tsv"))
        if matches:
            return matches[0]
    return None


def find_seed_matrix(
    bids_root: Path,
    pipeline: str,
    subject: str,
    session: str,
    seed_id: str,
    measure: str,
    target_atlas: str,
) -> Optional[Path]:
    """Return path to seed-to-parcel TSV for one (subject, session), or None."""
    seed_dir = (
        bids_root
        / "derivatives"
        / "connectivity"
        / pipeline
        / subject
        / session
        / "seed"
        / seed_id
    )
    if not seed_dir.exists():
        return None
    matches = sorted(seed_dir.glob(f"*_atlas-{target_atlas}_measure-{measure}_seed-to-parcel.tsv"))
    return matches[0] if matches else None


# ---------------------------------------------------------------------------
# Matrix I/O
# ---------------------------------------------------------------------------

def load_matrix(path: Path) -> tuple[np.ndarray, list[str]]:
    """
    Load a TSV connectivity matrix.

    Returns
    -------
    matrix : ndarray, shape (n_rows, n_cols)
    labels : list[str] — column names (parcel labels)
    """
    df = pd.read_csv(path, sep="\t", index_col=0)
    return df.values.astype(np.float64), list(df.columns)


def load_paired_matrices(
    bids_root: Path,
    pipeline: str,
    kind: str,
    atlas: Optional[str],
    seed_id: Optional[str],
    measure: str,
    contrast: str,
    group_csv: Path,
    seed_target_atlas: Optional[str] = None,
) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
    """
    Discover and load connectivity matrices for all subjects with both sessions.

    Returns
    -------
    X1 : ndarray, shape (N, n_rows, n_cols)  — session A
    X2 : ndarray, shape (N, n_rows, n_cols)  — session B  (contrast = X2 − X1)
    labels : list[str] — column (parcel) labels
    subjects : list[str] — included subject IDs
    """
    if contrast not in CONTRAST_PATTERNS:
        raise ValueError(
            f"Unknown contrast '{contrast}'. Known: {sorted(CONTRAST_PATTERNS)}"
        )
    ses_a, ses_b = CONTRAST_PATTERNS[contrast]

    gdf = load_group_metadata(group_csv)
    all_subjects = sorted(gdf["subject_id"].tolist())

    effective_atlas = seed_target_atlas or atlas

    mats_a: list[np.ndarray] = []
    mats_b: list[np.ndarray] = []
    included: list[str] = []
    labels_ref: Optional[list[str]] = None

    for sub in all_subjects:
        if kind == "network":
            if atlas is None:
                raise ValueError("--atlas is required for kind=network")
            path_a = find_network_matrix(bids_root, pipeline, sub, ses_a, atlas, measure)
            path_b = find_network_matrix(bids_root, pipeline, sub, ses_b, atlas, measure)
        else:  # seed
            if seed_id is None:
                raise ValueError("--seed-id is required for kind=seed")
            if effective_atlas is None:
                raise ValueError("--seed-target-atlas (or --atlas) is required for kind=seed")
            path_a = find_seed_matrix(
                bids_root, pipeline, sub, ses_a, seed_id, measure, effective_atlas
            )
            path_b = find_seed_matrix(
                bids_root, pipeline, sub, ses_b, seed_id, measure, effective_atlas
            )

        if path_a is None or path_b is None:
            continue

        mat_a, labels_a = load_matrix(path_a)
        mat_b, labels_b = load_matrix(path_b)

        if mat_a.shape != mat_b.shape:
            continue

        if labels_ref is None:
            labels_ref = labels_a

        mats_a.append(mat_a)
        mats_b.append(mat_b)
        included.append(sub)

    if not included:
        raise RuntimeError(
            "No subjects with both sessions found.  "
            "Check --pipeline, --kind, --atlas, and connectivity output paths."
        )

    return (
        np.stack(mats_a, axis=0),
        np.stack(mats_b, axis=0),
        labels_ref or [],
        included,
    )


# ---------------------------------------------------------------------------
# Edge extraction utilities
# ---------------------------------------------------------------------------

def upper_tri_indices(n: int) -> tuple[np.ndarray, np.ndarray]:
    """Upper-triangle (row, col) index arrays, excluding diagonal."""
    return np.triu_indices(n, k=1)


def extract_edge_diffs(
    X1: np.ndarray, X2: np.ndarray, kind: str
) -> tuple[np.ndarray, int, bool]:
    """
    Compute per-edge difference matrices.

    For square (network) matrices: extract upper triangle.
    For non-square (seed): flatten all columns.

    Returns
    -------
    diffs    : ndarray, shape (N_subjects, n_edges)
    n_parcels: int — number of columns (parcels)
    is_square: bool
    """
    n_sub, n_rows, n_cols = X1.shape
    diff = X2 - X1  # (N, rows, cols)

    if kind == "network" and n_rows == n_cols:
        ri, ci = upper_tri_indices(n_rows)
        return diff[:, ri, ci], n_rows, True
    else:
        return diff.reshape(n_sub, n_rows * n_cols), n_cols, False


def rebuild_matrix(
    vec: np.ndarray, n_parcels: int, is_square: bool, n_rows: int = 1
) -> np.ndarray:
    """
    Reconstruct a full matrix from an edge vector.

    For square: symmetric NxN.
    For non-square (seed): 1×N_parcels.
    """
    if is_square:
        mat = np.zeros((n_parcels, n_parcels))
        ri, ci = upper_tri_indices(n_parcels)
        mat[ri, ci] = vec
        mat[ci, ri] = vec
        return mat
    else:
        return vec.reshape(n_rows, n_parcels)


# ---------------------------------------------------------------------------
# Core statistics
# ---------------------------------------------------------------------------

def _paired_t(diffs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Paired t-statistic and two-tailed p-value for each edge.

    Parameters
    ----------
    diffs : ndarray, shape (N_subjects, n_edges)

    Returns
    -------
    t : ndarray, shape (n_edges,)
    p : ndarray, shape (n_edges,)
    """
    n = diffs.shape[0]
    mean = diffs.mean(axis=0)
    std = diffs.std(axis=0, ddof=1)
    # Avoid division by zero
    std = np.where(std == 0.0, np.nan, std)
    t = mean / (std / np.sqrt(n))
    p = 2.0 * stats.t.sf(np.abs(t), df=n - 1)
    p = np.where(np.isnan(t), 1.0, p)
    t = np.where(np.isnan(t), 0.0, t)
    return t, p


def _prepare_freedman_lane_state(
    diffs: np.ndarray,
    design_mat: np.ndarray,
    contrast_vec: np.ndarray,
    *,
    is_two_group: bool,
) -> dict:
    """Precompute exact Freedman–Lane OLS / permutation operators.

    For ``is_two_group=True`` with VEST ``[Walking, Control, ...Z_c]`` and
    contrast ``[1, -1, 0, ...]``, reparameterizes algebraically identically to
    ``[g, 1, ...Z_c]`` (``g = +0.5/-0.5``) so the effect of interest is column 0
    and the reduced nuisance model under ``H0`` is ``Z0 = [1, ...Z_c]``.
    For one-sample with covariates (``[1, ...Z_c]``, ``c = [1, 0, ...]``),
    ``Z0 = Z_c`` (empty when unadjusted) and residuals are sign-flipped.
    """
    n_obs, n_params = design_mat.shape
    df = n_obs - n_params
    if df < 1:
        raise ValueError(f"Non-positive residual df={df} (n_obs={n_obs}, n_params={n_params})")

    if is_two_group:
        if n_params < 2:
            raise ValueError("Two-group design must have Walking and Control columns.")
        g_col = 0.5 * design_mat[:, 0] - 0.5 * design_mat[:, 1]
        intercept = design_mat[:, 0] + design_mat[:, 1]
        z_cov = design_mat[:, 2:]
        X = np.column_stack([g_col, intercept, z_cov]) if z_cov.shape[1] else np.column_stack([g_col, intercept])
        Z0 = np.column_stack([intercept, z_cov]) if z_cov.shape[1] else intercept[:, np.newaxis]
        c = np.zeros(n_params, dtype=np.float64)
        c[0] = 1.0
    else:
        X = np.asarray(design_mat, dtype=np.float64)
        c = np.asarray(contrast_vec, dtype=np.float64)
        Z0 = X[:, 1:] if n_params > 1 else np.empty((n_obs, 0), dtype=np.float64)

    # Full-model operators via stable thin QR decomposition (never inv(X.T @ X)).
    q_x, r_x = np.linalg.qr(X, mode="reduced")  # (N, p), (p, p)
    inv_r_t = np.linalg.solve(r_x.T, c)
    px0 = q_x @ inv_r_t  # shape (N,)
    c_var = float(inv_r_t @ inv_r_t)

    # Replace any non-finite edge entries defensively with 0 only in working copy
    # while tracking constant/zero-variance edges.
    Y = np.asarray(diffs, dtype=np.float64)
    finite_mask = np.all(np.isfinite(Y), axis=0)
    Y_clean = np.where(finite_mask[np.newaxis, :], Y, 0.0)

    # Observed fit: compute residuals directly (no y_norm2 - ||proj||^2 cancellation).
    beta_obs = px0 @ Y_clean
    y_norm2 = np.sum(Y_clean ** 2, axis=0)
    y_centered_norm2 = np.sum((Y_clean - np.mean(Y_clean, axis=0, keepdims=True)) ** 2, axis=0)
    proj_obs = q_x.T @ Y_clean
    resid_obs = Y_clean - q_x @ proj_obs
    rss_obs = np.sum(resid_obs ** 2, axis=0)
    nonconstant_mask = y_centered_norm2 > 1e-24 * np.maximum(y_norm2, 0.0)
    # Reduced-model residuals for Freedman–Lane permutation.
    if Z0.shape[1] > 0:
        gamma0, _, _, _ = np.linalg.lstsq(Z0, Y_clean, rcond=None)
        E0 = Y_clean - Z0 @ gamma0
    else:
        E0 = Y_clean
    e0_norm2 = np.sum(E0 ** 2, axis=0)
    nonnuisance_mask = e0_norm2 > 1e-20 * np.maximum(y_norm2, 0.0)
    tol_obs = 1e-18 * np.maximum(y_centered_norm2, 0.0)
    rss_obs = np.where(rss_obs <= tol_obs, 0.0, rss_obs)
    se_obs = np.sqrt((rss_obs / df) * c_var)
    valid_edge_mask = finite_mask & nonconstant_mask & nonnuisance_mask & (se_obs > 0.0)
    t_obs = np.where(valid_edge_mask, beta_obs / np.where(valid_edge_mask, se_obs, 1.0), 0.0)
    p_obs = np.where(
        valid_edge_mask,
        2.0 * stats.t.sf(np.abs(t_obs), df=df),
        1.0,
    )

    e0_centered_norm2 = np.sum((E0 - np.mean(E0, axis=0, keepdims=True)) ** 2, axis=0)
    tol_e0 = 1e-18 * np.maximum(e0_centered_norm2, 0.0)

    return {
        "n_obs": n_obs,
        "df": df,
        "is_two_group": is_two_group,
        "px0": px0,
        "q_x_T": q_x.T,
        "c_var": c_var,
        "E0": E0,
        "e0_norm2": e0_norm2,
        "tol_e0": tol_e0,
        "finite_mask": finite_mask,
        "valid_edge_mask": valid_edge_mask,
        "beta_obs": beta_obs,
        "t_obs": t_obs,
        "p_obs": p_obs,
    }


def _freedman_lane_t(state: dict, rng: np.random.Generator) -> np.ndarray:
    """Compute one Freedman–Lane permuted edgewise t-statistic vector."""
    n_obs = state["n_obs"]
    if state["is_two_group"]:
        perm = rng.permutation(n_obs)
        Ep = state["E0"][perm]
    else:
        signs = rng.choice(np.array([-1.0, 1.0]), size=n_obs)
        Ep = state["E0"] * signs[:, np.newaxis]

    beta_p = state["px0"] @ Ep
    proj_p = state["q_x_T"] @ Ep
    rss_p = state["e0_norm2"] - np.sum(proj_p ** 2, axis=0)
    rss_p = np.where(rss_p <= state["tol_e0"], 0.0, rss_p)
    se_p = np.sqrt((rss_p / state["df"]) * state["c_var"])
    valid = (se_p > 0.0) & state["valid_edge_mask"]
    return np.where(valid, beta_p / np.where(valid, se_p, 1.0), 0.0)


def _glm_tstat(
    diffs: np.ndarray,
    design_mat: Optional[np.ndarray],
    contrast_vec: Optional[np.ndarray],
    *,
    is_two_group: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, Optional[dict], np.ndarray]:
    """Return ``(t, p_uncorr, beta, df, fl_state, valid_edge_mask)``."""
    if design_mat is None or contrast_vec is None:
        t, p = _paired_t(diffs)
        finite = np.all(np.isfinite(diffs), axis=0)
        std = np.nanstd(diffs, axis=0, ddof=1)
        valid_mask = finite & (std > 0.0)
        return t, p, np.where(finite, np.nanmean(diffs, axis=0), 0.0), diffs.shape[0] - 1, None, valid_mask
    fl_state = _prepare_freedman_lane_state(
        diffs, design_mat, contrast_vec, is_two_group=is_two_group
    )
    return (
        fl_state["t_obs"],
        fl_state["p_obs"],
        fl_state["beta_obs"],
        fl_state["df"],
        fl_state,
        fl_state["valid_edge_mask"],
    )


# ----- Method 1: paired / GLM t + BH-FDR -----------------------------------

def run_paired_t_fdr(
    diffs: np.ndarray,
    alpha: float = 0.05,
    *,
    design_mat: Optional[np.ndarray] = None,
    contrast_vec: Optional[np.ndarray] = None,
    is_two_group: bool = False,
    n_permutations: int = 0,
    seed: int = 42,
) -> dict:
    """
    Edgewise paired or covariate-adjusted GLM t-test with BH-FDR across valid edges.

    Invalid/non-finite/zero-variance edges are excluded from the BH-FDR
    multiplicity count ``m`` (preventing dilution) and kept at ``p_corr=1.0,
    sig=False`` for downstream viewer compatibility.
    """
    t, p, beta, df, fl_state, valid_mask = _glm_tstat(
        diffs, design_mat, contrast_vec, is_two_group=is_two_group
    )
    p_fdr = np.ones_like(p, dtype=np.float64)
    if np.any(valid_mask):
        _, p_valid_fdr = fdrcorrection(p[valid_mask], alpha=alpha)
        p_fdr[valid_mask] = p_valid_fdr
    out = {
        "t": t,
        "beta": beta,
        "df": df,
        "p_uncorr": p,
        "p_corr": p_fdr,
        "rejected": valid_mask & (p_fdr < alpha),
        "n_tested_edges": int(np.sum(valid_mask)),
        "n_excluded_invalid_edges": int(np.sum(~valid_mask)),
    }
    if fl_state is not None and n_permutations > 0:
        rng = np.random.default_rng(seed)
        obs_max_t = float(np.max(np.abs(t[valid_mask]))) if np.any(valid_mask) else 0.0
        null_max_t = np.empty(n_permutations, dtype=np.float64)
        for perm in range(n_permutations):
            t_perm = _freedman_lane_t(fl_state, rng)
            null_max_t[perm] = float(np.max(np.abs(t_perm[valid_mask]))) if np.any(valid_mask) else 0.0
        out["fwer_min_p"] = float((np.sum(null_max_t >= obs_max_t) + 1) / (n_permutations + 1))
    return out


# ----- NBS helpers ----------------------------------------------------------

def _build_component_graph(
    t_abs: np.ndarray,
    threshold: float,
    i_idx: np.ndarray,
    j_idx: np.ndarray,
    n_parcels: int,
) -> list[tuple[list[int], int]]:
    """
    Threshold |t|, build graph, return list of (edge_indices, n_edges) per component.
    """
    above = np.where(t_abs >= threshold)[0]
    if len(above) == 0:
        return []

    G = nx.Graph()
    G.add_nodes_from(range(n_parcels))
    for e in above:
        G.add_edge(i_idx[e], j_idx[e])

    # Precompute (u,v)->edge_index for edges above threshold
    edge_lookup: dict[tuple[int, int], int] = {}
    for e in above:
        edge_lookup[(int(i_idx[e]), int(j_idx[e]))] = e

    components = []
    for comp_nodes in nx.connected_components(G):
        subg = G.subgraph(comp_nodes)
        nx_edges = list(subg.edges())
        if not nx_edges:
            continue
        edge_indices = []
        for u, v in nx_edges:
            key = (min(u, v), max(u, v))
            e = edge_lookup.get(key)
            if e is not None:
                edge_indices.append(e)
        if edge_indices:
            components.append((edge_indices, len(edge_indices)))
    return components


# ----- Method 2: NBS --------------------------------------------------------

def _build_signed_components(
    t_vec: np.ndarray,
    threshold: float,
    i_idx: np.ndarray,
    j_idx: np.ndarray,
    n_parcels: int,
    is_square: bool,
) -> list[tuple[str, list[int], int]]:
    """Build directional positive (``t >= +thr``) and negative (``t <= -thr``) components."""
    results: list[tuple[str, list[int], int]] = []
    for sign_label, mask in (("pos", t_vec >= threshold), ("neg", t_vec <= -threshold)):
        above = np.where(mask)[0]
        if len(above) == 0:
            continue
        if is_square:
            G = nx.Graph()
            G.add_nodes_from(range(n_parcels))
            edge_lookup: dict[tuple[int, int], int] = {}
            for e in above:
                u, v = int(i_idx[e]), int(j_idx[e])
                G.add_edge(u, v)
                edge_lookup[(u, v)] = int(e)
            for comp_nodes in nx.connected_components(G):
                subg = G.subgraph(comp_nodes)
                nx_edges = list(subg.edges())
                if not nx_edges:
                    continue
                edge_indices = [
                    edge_lookup[(min(u, v), max(u, v))]
                    for u, v in nx_edges
                    if (min(u, v), max(u, v)) in edge_lookup
                ]
                if edge_indices:
                    results.append((sign_label, edge_indices, len(edge_indices)))
        else:
            results.append((sign_label, above.tolist(), len(above)))
    return results


def run_nbs(
    diffs: np.ndarray,
    n_parcels: int,
    is_square: bool,
    threshold: float,
    n_permutations: int = 5000,
    alpha: float = 0.05,
    seed: int = 42,
    *,
    design_mat: Optional[np.ndarray] = None,
    contrast_vec: Optional[np.ndarray] = None,
    is_two_group: bool = False,
) -> dict:
    """
    Directional Network-Based Statistic (Zalesky et al. 2010).

    Positive (``t >= +thr``) and negative (``t <= -thr``) suprathreshold edges
    form separate directional components so opposite-sign effects never merge.
    Two-sided FWER is controlled via the max component size across both signs
    under permutation (sign-flip when unadjusted; exact Freedman–Lane when
    ``design_mat`` is supplied).
    """
    rng = np.random.default_rng(seed)
    n_sub, n_edges = diffs.shape

    t, p_uncorr, beta, df, fl_state, valid_mask = _glm_tstat(
        diffs, design_mat, contrast_vec, is_two_group=is_two_group
    )
    i_idx, j_idx = upper_tri_indices(n_parcels) if is_square else (np.array([], dtype=int), np.array([], dtype=int))
    obs_components = _build_signed_components(t, threshold, i_idx, j_idx, n_parcels, is_square)

    # Build two-sided null distribution of maximum directional component size.
    null_max = np.zeros(n_permutations, dtype=int)
    for perm in range(n_permutations):
        if fl_state is not None:
            t_perm = _freedman_lane_t(fl_state, rng)
        else:
            signs = rng.choice(np.array([-1.0, 1.0]), size=n_sub)
            t_perm, _ = _paired_t(diffs * signs[:, np.newaxis])
        perm_comps = _build_signed_components(t_perm, threshold, i_idx, j_idx, n_parcels, is_square)
        null_max[perm] = max((c[2] for c in perm_comps), default=0)

    p_corr = np.ones(n_edges)
    component_records: list[dict] = []
    for comp_id, (sign_label, edge_indices, comp_size) in enumerate(obs_components):
        p_comp = float((np.sum(null_max >= comp_size) + 1) / (n_permutations + 1))
        for e in edge_indices:
            p_corr[e] = min(p_corr[e], p_comp)
        member = (
            [(int(i_idx[e]), int(j_idx[e])) for e in edge_indices]
            if is_square
            else edge_indices
        )
        component_records.append(
            {
                "component_id": comp_id,
                "sign": sign_label,
                "size": comp_size,
                "p": p_comp,
                "member_edges": str(member),
            }
        )

    return {
        "t": t,
        "beta": beta,
        "df": df,
        "p_uncorr": p_uncorr,
        "p_corr": p_corr,
        "rejected": valid_mask & (p_corr < alpha),
        "components": component_records,
        "n_tested_edges": int(np.sum(valid_mask)),
        "n_excluded_invalid_edges": int(np.sum(~valid_mask)),
    }


# ----- Method 3: TF-NBS -----------------------------------------------------

def run_tfnbs(
    diffs: np.ndarray,
    n_parcels: int,
    is_square: bool,
    threshold: float,
    n_permutations: int = 5000,
    alpha: float = 0.05,
    seed: int = 42,
    E: float = 0.5,
    H: float = 2.0,
    n_thresholds: int = 50,
    *,
    design_mat: Optional[np.ndarray] = None,
    contrast_vec: Optional[np.ndarray] = None,
    is_two_group: bool = False,
) -> dict:
    """
    Threshold-Free NBS (Baggio et al. 2018), directional and threshold-free.

    Integrates ``extent(e, h)^E * h^H dh`` separately over positive and negative
    edges from ``h = dh`` to ``max|t|`` (``threshold`` is ignored for the lower
    integration bound so moderate distributed networks are preserved).
    Two-sided max-statistic FWER uses exact Freedman–Lane when ``design_mat`` is
    supplied or sign-flip when unadjusted.
    """
    rng = np.random.default_rng(seed)
    n_sub, n_edges = diffs.shape

    t, p_uncorr, beta, df, fl_state, valid_mask = _glm_tstat(
        diffs, design_mat, contrast_vec, is_two_group=is_two_group
    )
    i_idx, j_idx = upper_tri_indices(n_parcels) if is_square else (np.array([], dtype=int), np.array([], dtype=int))
    edge_lookup: dict[tuple[int, int], int] = (
        {(int(i_idx[e]), int(j_idx[e])): e for e in range(n_edges)}
        if is_square
        else {}
    )

    def _compute_signed_scores(t_vec: np.ndarray) -> np.ndarray:
        scores = np.zeros(n_edges)
        max_abs = float(np.nanmax(np.abs(t_vec))) if t_vec.size else 0.0
        if max_abs <= 0.0:
            return scores
        dh = max_abs / max(n_thresholds, 1)
        h_vals = np.linspace(dh, max_abs, n_thresholds)
        G = nx.Graph() if is_square else None
        if G is not None:
            G.add_nodes_from(range(n_parcels))
        for signed_vec in (t_vec, -t_vec):
            s_max = float(np.nanmax(signed_vec)) if signed_vec.size else 0.0
            if s_max <= 0.0:
                continue
            for h in h_vals:
                if h > s_max:
                    break
                above = np.where(signed_vec >= h)[0]
                if len(above) == 0:
                    continue
                if is_square and G is not None:
                    G.clear_edges()
                    for e in above:
                        G.add_edge(int(i_idx[e]), int(j_idx[e]))
                    for comp_nodes in nx.connected_components(G):
                        subg = G.subgraph(comp_nodes)
                        nx_edges = list(subg.edges())
                        extent = len(nx_edges)
                        if extent == 0:
                            continue
                        increment = (extent ** E) * (h ** H) * dh
                        for u, v in nx_edges:
                            e_idx = edge_lookup.get((min(u, v), max(u, v)))
                            if e_idx is not None:
                                scores[e_idx] += increment
                else:
                    scores[above] += (len(above) ** E) * (h ** H) * dh
        return scores

    obs_scores = _compute_signed_scores(t)

    null_max = np.zeros(n_permutations)
    for perm in range(n_permutations):
        if fl_state is not None:
            t_perm = _freedman_lane_t(fl_state, rng)
        else:
            signs = rng.choice(np.array([-1.0, 1.0]), size=n_sub)
            t_perm, _ = _paired_t(diffs * signs[:, np.newaxis])
        perm_scores = _compute_signed_scores(t_perm)
        null_max[perm] = float(perm_scores.max()) if perm_scores.size else 0.0

    p_corr = np.ones(n_edges)
    pos_scores = obs_scores > 0
    if np.any(pos_scores):
        p_corr[pos_scores] = (
            np.sum(null_max[np.newaxis, :] >= obs_scores[pos_scores, np.newaxis], axis=1) + 1
        ) / (n_permutations + 1)

    return {
        "t": t,
        "beta": beta,
        "df": df,
        "p_uncorr": p_uncorr,
        "p_corr": p_corr,
        "rejected": valid_mask & (p_corr < alpha),
        "n_tested_edges": int(np.sum(valid_mask)),
        "n_excluded_invalid_edges": int(np.sum(~valid_mask)),
    }


# ---------------------------------------------------------------------------
# Output writers
# ---------------------------------------------------------------------------

def _make_matrix_df(
    vec: np.ndarray,
    labels: list[str],
    n_parcels: int,
    is_square: bool,
    n_rows_orig: int = 1,
    row_label: str = "seed",
) -> pd.DataFrame:
    """Reconstruct DataFrame from edge vector."""
    if is_square:
        mat = rebuild_matrix(vec, n_parcels, is_square)
        return pd.DataFrame(mat, index=labels, columns=labels)
    else:
        mat = rebuild_matrix(vec, n_parcels, is_square, n_rows=n_rows_orig)
        row_labels = [row_label] * mat.shape[0]
        return pd.DataFrame(mat, index=row_labels, columns=labels)


def _make_significant_edges(
    t_vec: np.ndarray,
    p_corr: np.ndarray,
    labels: list[str],
    n_parcels: int,
    is_square: bool,
    alpha: float,
) -> pd.DataFrame:
    """Build long-format significant edges table."""
    if is_square:
        ri, ci = upper_tri_indices(n_parcels)
        rows = {
            "parcel_i": [labels[r] for r in ri],
            "parcel_j": [labels[c] for c in ci],
            "t": t_vec,
            "p_corr": p_corr,
            "sig": p_corr < alpha,
        }
    else:
        rows = {
            "parcel_i": ["seed"] * len(t_vec),
            "parcel_j": labels[: len(t_vec)],
            "t": t_vec,
            "p_corr": p_corr,
            "sig": p_corr < alpha,
        }
    return pd.DataFrame(rows)


def _make_heatmap_png(p_corr_mat: np.ndarray, title: str) -> bytes:
    """Render -log10(p_corr) heatmap; return PNG bytes."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    data = -np.log10(np.clip(p_corr_mat, 1e-10, 1.0))
    fig, ax = plt.subplots(figsize=(8, 6))
    im = ax.imshow(data, aspect="auto", cmap="hot_r", vmin=0)
    plt.colorbar(im, ax=ax, label="-log₁₀(p_corr)")
    ax.set_title(title)
    ax.set_xlabel("Parcel index")
    ax.set_ylabel("Parcel index")
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=100, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


def write_outputs(
    out_dir: Path,
    result: dict,
    labels: list[str],
    n_parcels: int,
    is_square: bool,
    method: str,
    report_meta: dict,
    alpha: float,
    n_rows_orig: int = 1,
) -> None:
    """Write all output files to *out_dir*."""
    out_dir.mkdir(parents=True, exist_ok=True)

    t_vec = result["t"]
    p_corr = result["p_corr"]

    # tstat.tsv
    t_df = _make_matrix_df(t_vec, labels, n_parcels, is_square, n_rows_orig)
    t_df.to_csv(out_dir / "tstat.tsv", sep="\t")

    # mean_diff.tsv (signed contrast estimate beta_hat = c^T beta)
    if "beta" in result:
        b_df = _make_matrix_df(result["beta"], labels, n_parcels, is_square, n_rows_orig)
        b_df.to_csv(out_dir / "mean_diff.tsv", sep="\t")

    # pcorr.tsv
    p_df = _make_matrix_df(p_corr, labels, n_parcels, is_square, n_rows_orig)
    p_df.to_csv(out_dir / "pcorr.tsv", sep="\t")

    # significant_edges.tsv
    sig_df = _make_significant_edges(
        t_vec, p_corr, labels, n_parcels, is_square, alpha
    )
    sig_df.to_csv(out_dir / "significant_edges.tsv", sep="\t", index=False)

    # components.tsv (NBS only)
    if "components" in result and result["components"]:
        comp_df = pd.DataFrame(result["components"])
        comp_df.to_csv(out_dir / "components.tsv", sep="\t", index=False)

    # report.json
    with open(out_dir / "report.json", "w") as f:
        json.dump(report_meta, f, indent=2, default=str)

    # report.html with embedded heatmap
    n_sig = int(np.sum(p_corr < alpha))
    p_mat = p_df.values.astype(np.float64)
    try:
        png_bytes = _make_heatmap_png(p_mat, f"{method} corrected -log₁₀(p)")
        img_b64 = base64.b64encode(png_bytes).decode()
        img_tag = f'<img src="data:image/png;base64,{img_b64}" alt="heatmap"/>'
    except Exception:
        img_tag = "<p><em>Heatmap unavailable.</em></p>"

    import html as _html

    html = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><title>Group Matrix Stats — {_html.escape(method)}</title>
<style>body{{font-family:sans-serif;max-width:900px;margin:auto;padding:1em}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px}}
th{{background:#eee}}</style></head>
<body>
<h1>Group Matrix Statistics</h1>
<h2>Method: {_html.escape(method)}</h2>
<table>
{"".join(f"<tr><th>{_html.escape(str(k))}</th><td>{_html.escape(str(v))}</td></tr>" for k, v in report_meta.items())}
</table>
<h3>Significant edges: {n_sig}</h3>
<p><em>Note: Associative, non-causal resting-state functional connectivity analysis.</em></p>
<h3>Corrected -log₁₀(p) heatmap</h3>
{img_tag}
</body>
</html>
"""
    (out_dir / "report.html").write_text(html)


# ---------------------------------------------------------------------------
# Public API (importable)
# ---------------------------------------------------------------------------

def run_group_matrix_stats(
    bids_root: Path,
    pipeline: str,
    kind: str,
    atlas: Optional[str],
    seed_id: Optional[str],
    measure: str,
    contrast: str,
    method: str,
    threshold: float,
    n_permutations: int,
    alpha: float,
    group_csv: Path,
    out_dir: Path,
    seed_target_atlas: Optional[str] = None,
    rng_seed: int = 42,
    covariates: Optional[str] = None,
    participants_tsv: Optional[Path] = None,
) -> dict:
    """
    End-to-end group matrix statistics pipeline.

    Supports unadjusted paired ``ses-02_minus_ses-01`` (exact sign-flip) as
    well as covariate-adjusted GLM and two-group ``walking_minus_control_delta``
    via exact Freedman–Lane permutation.
    """
    t0 = time.time()
    covs = parse_covariates(covariates)
    cov_slug = canonical_covariate_slug(covs)
    is_two_group = contrast in TWO_GROUP_CONTRASTS
    use_glm = is_two_group or bool(covs)

    # Load data
    X1, X2, labels, subjects = load_paired_matrices(
        bids_root=bids_root,
        pipeline=pipeline,
        kind=kind,
        atlas=atlas,
        seed_id=seed_id,
        measure=measure,
        contrast=contrast,
        group_csv=group_csv,
        seed_target_atlas=seed_target_atlas,
    )

    diffs, n_parcels, is_square = extract_edge_diffs(X1, X2, kind)
    n_rows_orig = X1.shape[1]

    design_mat: Optional[np.ndarray] = None
    contrast_vec: Optional[np.ndarray] = None
    design_cols: list[str] = []
    n_walking = 0
    n_control = 0
    excluded_missing: list[dict] = []
    df_val = len(subjects) - 1

    if use_glm:
        demo_path = Path(participants_tsv) if participants_tsv else group_csv
        ses_a, ses_b = CONTRAST_PATTERNS[contrast]
        design = build_delta_ancova_design(
            subjects=subjects,
            groups=None,
            covariates=covs,
            bids_root=bids_root,
            pipeline=pipeline,
            participants_tsv=demo_path,
            two_group=is_two_group,
            sessions=(ses_a, ses_b),
        )
        sub_to_idx = {s: i for i, s in enumerate(subjects)}
        keep_indices = [sub_to_idx[s] for s in design.subjects]
        diffs = diffs[keep_indices]
        subjects = list(design.subjects)
        design_mat = design.design_matrix
        contrast_vec = design.contrast_matrix[0]
        design_cols = list(design.design_columns)
        n_walking = design.n_walking
        n_control = design.n_control
        excluded_missing = list(design.excluded_missing_covariates)
        df_val = design.residual_df

    # Run selected method
    kwargs_perm = dict(
        n_permutations=n_permutations,
        alpha=alpha,
        seed=rng_seed,
        design_mat=design_mat,
        contrast_vec=contrast_vec,
        is_two_group=is_two_group,
    )

    if method == "paired_t_fdr":
        result = run_paired_t_fdr(
            diffs,
            alpha=alpha,
            design_mat=design_mat,
            contrast_vec=contrast_vec,
            is_two_group=is_two_group,
            n_permutations=n_permutations if use_glm else 0,
            seed=rng_seed,
        )
    elif method == "nbs":
        result = run_nbs(
            diffs, n_parcels, is_square, threshold, **kwargs_perm
        )
    elif method == "tfnbs":
        result = run_tfnbs(
            diffs, n_parcels, is_square, threshold, **kwargs_perm
        )
    else:
        raise ValueError(f"Unknown method '{method}'. Choose from: {sorted(METHODS)}")

    runtime = time.time() - t0
    contrast_dir = f"{contrast}_{cov_slug}" if cov_slug else contrast

    report_meta = {
        "method": method,
        "contrast": contrast_dir,
        "base_contrast": contrast,
        "covariates": list(covs),
        "design_columns": design_cols if use_glm else ["Intercept"],
        "df": int(result.get("df", df_val)),
        "measure": measure,
        "kind": kind,
        "atlas": atlas,
        "seed_id": seed_id,
        "n_subjects": len(subjects),
        "n_walking": n_walking,
        "n_control": n_control,
        "n_parcels": n_parcels,
        "n_edges": len(result["t"]),
        "n_tested_edges": int(result.get("n_tested_edges", len(result["t"]))),
        "n_excluded_invalid_edges": int(result.get("n_excluded_invalid_edges", 0)),
        "n_significant": int(np.sum(result["rejected"])),
        "threshold_t": threshold,
        "n_permutations": n_permutations,
        "alpha": alpha,
        "rng_seed": rng_seed,
        "runtime_s": round(runtime, 2),
        "permutation_method": (
            "Freedman-Lane nuisance permutation"
            if use_glm
            else "sign-flip permutation"
        ),
        "nbs_directionality": "directional_pos_and_neg_two_sided_fwer" if method in ("nbs", "tfnbs") else "two_sided",
        "tfnbs_integration_range": "threshold_free_(0,max|t|]" if method == "tfnbs" else None,
        "excluded_missing_covariates": excluded_missing,
        "note": "Associative, non-causal resting-state FC contrast.",
        "software": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
        "subjects": subjects,
    }
    if "fwer_min_p" in result:
        report_meta["fwer_min_p"] = round(float(result["fwer_min_p"]), 6)

    write_outputs(
        out_dir=out_dir,
        result=result,
        labels=labels,
        n_parcels=n_parcels,
        is_square=is_square,
        method=method,
        report_meta=report_meta,
        alpha=alpha,
        n_rows_orig=n_rows_orig,
    )

    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--bids-root", required=True, type=Path, help="Project BIDS root")
    p.add_argument(
        "--pipeline",
        default="fc",
        choices=["fc", "fc_gsr", "ec"],
        help="XCP-D pipeline name",
    )
    p.add_argument(
        "--kind",
        required=True,
        choices=["network", "seed"],
        help="Input matrix type",
    )
    p.add_argument("--atlas", default=None, help="Atlas name (required for kind=network)")
    p.add_argument("--seed-id", default=None, help="Seed identifier (required for kind=seed)")
    p.add_argument(
        "--seed-target-atlas",
        default=None,
        help="Target parcel atlas for seed-to-parcel TSV (defaults to --atlas)",
    )
    p.add_argument("--measure", required=True, help="Connectivity measure (e.g. pearson)")
    p.add_argument(
        "--contrast",
        required=True,
        choices=list(CONTRAST_PATTERNS),
        help="Contrast specification",
    )
    p.add_argument(
        "--method",
        required=True,
        choices=sorted(METHODS),
        help="Statistical method",
    )
    p.add_argument(
        "--threshold",
        type=float,
        default=3.1,
        help="Cluster-forming t-threshold for NBS / TF-NBS",
    )
    p.add_argument(
        "--n-permutations",
        type=int,
        default=5000,
        help="Number of sign-flip permutations",
    )
    p.add_argument("--alpha", type=float, default=0.05, help="Significance level")
    p.add_argument(
        "--group-csv",
        required=True,
        type=Path,
        help="CSV/TSV with participant_id (or subject_id) column",
    )
    p.add_argument(
        "--covariates",
        default="",
        help="Comma-separated optional demeaned ANCOVA covariates (subset of: fd,age,sex)",
    )
    p.add_argument(
        "--participants-tsv",
        default=None,
        type=Path,
        help="Optional participants TSV/CSV with Age/Gender/group columns (defaults to --group-csv)",
    )
    p.add_argument("--out", required=True, type=Path, help="Output directory")
    p.add_argument("--seed", type=int, default=42, help="RNG seed for permutations")
    return p


def main(argv: Optional[list[str]] = None) -> None:
    args = _build_parser().parse_args(argv)

    bids_root = args.bids_root.resolve()
    out_dir = args.out if args.out.is_absolute() else bids_root / args.out

    result = run_group_matrix_stats(
        bids_root=bids_root,
        pipeline=args.pipeline,
        kind=args.kind,
        atlas=args.atlas,
        seed_id=args.seed_id,
        measure=args.measure,
        contrast=args.contrast,
        method=args.method,
        threshold=args.threshold,
        n_permutations=args.n_permutations,
        alpha=args.alpha,
        group_csv=args.group_csv,
        out_dir=out_dir,
        seed_target_atlas=args.seed_target_atlas,
        rng_seed=args.seed,
        covariates=args.covariates,
        participants_tsv=args.participants_tsv,
    )

    n_sig = int(np.sum(result["rejected"]))
    print(f"[group_matrix_stats] method={args.method}  N_sig={n_sig}  out={out_dir}")


if __name__ == "__main__":
    main()
