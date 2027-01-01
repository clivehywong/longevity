"""
compute_network_connectivity_xcpd.py — Subject-level network/parcel connectivity
backend driven by XCP-D mean parcel timeseries.

For each (atlas, measure):
  1. Load mean timeseries TSV → ndarray (n_t, n_parcels) + column labels
  2. Compute connectivity matrix via connectivity_measures.compute()
  3. Apply Fisher-Z for CORRELATION_TYPE measures (file suffix ``_z``)
  4. Save as TSV with parcel labels in header and index column
  5. Save JSON meta per atlas

For Pearson, also loads XCP-D's own pearson_relmat and logs sanity-check stats.

Output layout::

    derivatives/connectivity/{pipeline}/sub-XX/ses-YY/network/atlas-{atlas}/
    ├── sub-XX_ses-YY_atlas-X_measure-pearson_relmat-z.tsv
    ├── sub-XX_ses-YY_atlas-X_measure-plv_relmat.tsv
    └── sub-XX_ses-YY_atlas-X_meta.json

Usage::

    python script/compute_network_connectivity_xcpd.py \\
        --bids-root /home/clivewong/proj/longevity \\
        --subject sub-033 --session ses-01 \\
        --pipeline fc \\
        --atlas 4S256Parcels --atlas 4S456Parcels \\
        --measures pearson,spearman,partial_correlation,plv,wpli,coherence,\\
amplitude_envelope_correlation,mutual_information \\
        --out-root derivatives/connectivity \\
        --tr 0.8 [--force]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Allow imports from script/ and neuconn_app/ regardless of CWD
# ---------------------------------------------------------------------------
_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent
sys.path.insert(0, str(_SCRIPT_DIR))
sys.path.insert(0, str(_REPO_ROOT))

import connectivity_measures as cm
from neuconn_app.utils.xcpd_outputs import (
    XcpdDiscovery,
    discover_custom_volumetric_atlases,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("network_connectivity_xcpd")


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------

def load_timeseries(tsv_path: Path) -> tuple[np.ndarray, list[str]]:
    """Load a mean-timeseries TSV produced by XCP-D.

    Returns
    -------
    ts : ndarray, shape (n_timepoints, n_parcels)
    labels : list[str], length n_parcels
    """
    df = pd.read_csv(tsv_path, sep="\t", header=0)
    labels = list(df.columns)
    ts = df.to_numpy(dtype=np.float64)
    return ts, labels


def load_relmat(tsv_path: Path) -> tuple[np.ndarray, list[str]]:
    """Load an XCP-D pearson relmat TSV (first column is 'Node' index).

    Returns
    -------
    mat : ndarray, shape (n_parcels, n_parcels)
    labels : list[str], length n_parcels (the row/column labels)
    """
    df = pd.read_csv(tsv_path, sep="\t", index_col=0)
    labels = list(df.index)
    mat = df.to_numpy(dtype=np.float64)
    return mat, labels


def _align_label_volume_to_bold(
    label_img,
    bold_shape: tuple[int, int, int],
    bold_affine: np.ndarray,
    desc: str,
) -> tuple[np.ndarray, bool]:
    """Return a 3D integer/mask volume aligned voxel-for-voxel with the BOLD grid.

    Handles exact identical affines directly, AND handles lossless pure axis
    permutations/flips on identical world grids (specifically RAS vs LAS storage
    order on ``MNI152NLin6Asym`` 2 mm ``91×109×91``).  Fails closed with
    ``ValueError`` for any genuine shape or world-coordinate mismatch.
    """
    src_shape = tuple(int(x) for x in label_img.shape[:3])
    src_affine = np.asarray(label_img.affine, dtype=np.float64)
    dst_affine = np.asarray(bold_affine, dtype=np.float64)
    data = np.asarray(label_img.get_fdata())

    if src_shape == bold_shape and np.allclose(src_affine, dst_affine, atol=1e-3):
        return data, False

    if src_shape != bold_shape:
        raise ValueError(
            f"{desc} shape {src_shape} does not match BOLD shape {bold_shape}"
        )

    # Check whether inv(src_affine) @ dst_affine is a lossless signed axis permutation.
    try:
        mapping = np.linalg.inv(src_affine) @ dst_affine
    except np.linalg.LinAlgError as exc:
        raise ValueError(f"{desc} affine is singular and cannot be aligned") from exc

    lin = mapping[:3, :3]
    trans = mapping[:3, 3]
    if not np.allclose(mapping[3, :], [0.0, 0.0, 0.0, 1.0], atol=1e-3):
        raise ValueError(f"{desc} affine does not match BOLD world coordinates")

    perm: list[int] = []
    flips: list[bool] = []
    used_src: set[int] = set()
    for dst_ax in range(3):
        col = lin[:, dst_ax]
        nz = np.flatnonzero(np.abs(col) > 1e-6)
        if nz.size != 1:
            raise ValueError(
                f"{desc} affine does not match BOLD affine (non-orthogonal rotation/scale)"
            )
        src_ax = int(nz[0])
        val = float(col[src_ax])
        if src_ax in used_src or not np.isclose(abs(val), 1.0, atol=1e-3):
            raise ValueError(f"{desc} affine does not match BOLD voxel grid spacing")
        used_src.add(src_ax)
        expected_t = float(src_shape[src_ax] - 1) if val < 0 else 0.0
        if not np.isclose(trans[src_ax], expected_t, atol=1e-3):
            raise ValueError(
                f"{desc} affine origin/grid does not match BOLD world grid "
                f"(axis {src_ax}: got offset {trans[src_ax]:.3f}, expected {expected_t:.3f})"
            )
        perm.append(src_ax)
        flips.append(val < 0)

    aligned = np.transpose(data, axes=tuple(perm))
    for dst_ax, do_flip in enumerate(flips):
        if do_flip:
            aligned = np.flip(aligned, axis=dst_ax)
    return np.ascontiguousarray(aligned), True


def extract_parcel_timeseries_from_bold(
    bold_path: Path,
    atlas_nifti: Path,
    labels_tsv: Path,
    *,
    brain_mask_path: Optional[Path] = None,
) -> tuple[np.ndarray, list[str], dict]:
    """Extract mean parcel timeseries from unsmoothed XCP-D denoised BOLD.

    Uses fast vectorized ``np.bincount`` over finite, non-zero-variance voxels
    within each integer parcel index defined in ``labels_tsv``.  Losslessly
    reorients RAS/LAS storage mismatches when world grids are identical, and
    fails closed on any true grid/affine mismatch.  Confounds are never
    re-regressed (``AGENTS.md §6``).  Parcels with zero valid voxels emit
    ``np.nan`` rather than being silently zero-filled.
    """
    import nibabel as nib

    labels_df = pd.read_csv(labels_tsv, sep="\t")
    label_col = "label" if "label" in labels_df.columns else ("name" if "name" in labels_df.columns else None)
    if "index" not in labels_df.columns or label_col is None:
        raise ValueError(
            f"Atlas labels TSV missing required 'index'/'label' (or 'name') columns: {labels_tsv}"
        )
    labels_df = labels_df.sort_values("index").reset_index(drop=True)
    parcel_indices = labels_df["index"].to_numpy(dtype=np.int64)
    labels = [str(x) for x in labels_df[label_col].tolist()]
    if len(parcel_indices) == 0 or np.any(parcel_indices <= 0):
        raise ValueError(f"Atlas parcel indices must be strictly positive: {labels_tsv}")
    if len(np.unique(parcel_indices)) != len(parcel_indices):
        raise ValueError(f"Duplicate parcel indices in {labels_tsv}")

    bold_img = nib.load(str(bold_path))
    atlas_img = nib.load(str(atlas_nifti))
    if bold_img.ndim != 4:
        raise ValueError(f"Expected 4D BOLD image, got shape {bold_img.shape}: {bold_path}")
    bold_shape3 = tuple(int(x) for x in bold_img.shape[:3])
    atlas_raw, atlas_reoriented = _align_label_volume_to_bold(
        atlas_img, bold_shape3, bold_img.affine, f"atlas ({atlas_nifti.name})"
    )
    if atlas_reoriented:
        log.info(
            "Reoriented atlas %s from %s to match BOLD %s losslessly on identical world grid.",
            atlas_nifti.name,
            "".join(nib.aff2axcodes(atlas_img.affine)),
            "".join(nib.aff2axcodes(bold_img.affine)),
        )

    atlas_data = np.rint(np.asarray(atlas_raw, dtype=np.float64)).astype(np.int64)
    bold_data = np.asarray(bold_img.get_fdata(dtype=np.float32), dtype=np.float64)
    n_t = bold_data.shape[3]
    flat_atlas = atlas_data.reshape(-1)
    flat_bold = bold_data.reshape(-1, n_t)

    # Restrict to parcel voxels and dilated MNI brain mask (fail closed if supplied & misaligned).
    valid_vox = flat_atlas > 0
    mask_used: Optional[str] = None
    mask_reoriented = False
    if brain_mask_path is not None:
        if not brain_mask_path.is_file():
            raise FileNotFoundError(
                f"Specified brain mask does not exist: {brain_mask_path}"
            )
        mask_img = nib.load(str(brain_mask_path))
        mask_raw, mask_reoriented = _align_label_volume_to_bold(
            mask_img, bold_shape3, bold_img.affine, f"brain mask ({brain_mask_path.name})"
        )
        valid_vox &= mask_raw.reshape(-1) > 0
        mask_used = brain_mask_path.name

    # Exclude voxels with non-finite samples or zero temporal variance.
    vox_idx = np.flatnonzero(valid_vox)
    sub_bold = flat_bold[vox_idx]
    finite_vox = np.all(np.isfinite(sub_bold), axis=1)
    var_vox = np.zeros(sub_bold.shape[0], dtype=bool)
    if np.any(finite_vox):
        var_vox[finite_vox] = np.var(sub_bold[finite_vox], axis=1) > 0
    keep = finite_vox & var_vox
    vox_idx = vox_idx[keep]
    sub_bold = sub_bold[keep]
    sub_labels = flat_atlas[vox_idx]

    n_parcels = len(parcel_indices)
    max_label = int(max(parcel_indices.max(), sub_labels.max() if sub_labels.size else 0))
    lut = np.full(max_label + 1, -1, dtype=np.int64)
    lut[parcel_indices] = np.arange(n_parcels, dtype=np.int64)
    mapped = lut[sub_labels] if sub_labels.size else np.empty(0, dtype=np.int64)
    in_table = mapped >= 0
    mapped = mapped[in_table]
    sub_bold = sub_bold[in_table]

    counts = np.bincount(mapped, minlength=n_parcels)
    ts = np.full((n_t, n_parcels), np.nan, dtype=np.float64)
    nonempty = counts > 0
    if np.any(nonempty) and sub_bold.shape[0] > 0:
        from scipy import sparse

        n_vox = sub_bold.shape[0]
        weights = np.ones(n_vox, dtype=np.float64)
        indicator = sparse.csr_matrix(
            (weights, (mapped, np.arange(n_vox, dtype=np.int64))),
            shape=(n_parcels, n_vox),
        )
        sums = indicator @ sub_bold  # (n_parcels, n_t)
        ts[:, nonempty] = (sums[nonempty] / counts[nonempty, np.newaxis]).T

    extract_meta = {
        "timeseries_source": "volumetric_dseg_from_xcpd_denoised_bold",
        "atlas_dseg_name": atlas_nifti.name,
        "labels_tsv_name": labels_tsv.name,
        "bold_name": bold_path.name,
        "brain_mask_name": mask_used,
        "atlas_reoriented_to_bold": atlas_reoriented,
        "mask_reoriented_to_bold": mask_reoriented,
        "n_empty_parcels": int((~nonempty).sum()),
        "voxel_count_min": int(counts[nonempty].min()) if np.any(nonempty) else 0,
        "voxel_count_median": float(np.median(counts[nonempty])) if np.any(nonempty) else 0.0,
    }
    return ts, labels, extract_meta


def save_relmat_tsv(out_path: Path, mat: np.ndarray, labels: list[str]) -> None:
    """Save a connectivity matrix as a labelled TSV (index + header)."""
    df = pd.DataFrame(mat, index=labels, columns=labels)
    df.index.name = "Node"
    df.to_csv(out_path, sep="\t", float_format="%.10f")


def _measure_suffix(measure: str, fisher_z_applied: bool) -> str:
    """Return filename token: ``relmat-z`` or ``relmat``."""
    return "relmat-z" if fisher_z_applied else "relmat"


def _out_filename(subject: str, session: str, atlas: str, measure: str, suffix: str) -> str:
    return f"{subject}_{session}_atlas-{atlas}_measure-{measure}_{suffix}.tsv"


# ---------------------------------------------------------------------------
# Per-atlas processing
# ---------------------------------------------------------------------------

def process_atlas(
    *,
    subject: str,
    session: str,
    pipeline: str,
    atlas: str,
    measures: list[str],
    ts_path: Path,
    relmat_path: Optional[Path],
    out_dir: Path,
    tr: float,
    force: bool,
    extra_meta: Optional[dict] = None,
) -> dict:
    """Compute all measures for one atlas and save outputs.

    Returns a meta dict (written later to JSON).
    """
    t0 = time.time()
    fs = 1.0 / tr

    ts, labels = load_timeseries(ts_path)
    n_timepoints, n_parcels = ts.shape
    log.info(
        "%s/%s atlas=%s: loaded timeseries (%d timepoints, %d parcels)",
        subject, session, atlas, n_timepoints, n_parcels,
    )

    # Load XCP-D reference Pearson relmat (may be None)
    xcpd_pearson: Optional[np.ndarray] = None
    if relmat_path is not None and relmat_path.exists():
        xcpd_pearson, _ = load_relmat(relmat_path)

    fisher_z_applied: list[str] = []
    sanity_check: dict = {}

    for measure in measures:
        fisher_applied = measure in cm.CORRELATION_TYPE
        suffix = _measure_suffix(measure, fisher_applied)
        fname = _out_filename(subject, session, atlas, measure, suffix)
        out_path = out_dir / fname

        if out_path.exists() and not force:
            log.info("  [skip] %s (already exists)", fname)
            continue

        log.info("  [compute] %s ...", measure)
        finite_cols = np.all(np.isfinite(ts), axis=0)
        valid_cols = np.zeros(n_parcels, dtype=bool)
        if np.any(finite_cols):
            valid_cols[finite_cols] = np.var(ts[:, finite_cols], axis=0) > 0
        if np.all(valid_cols):
            M = cm.compute(measure, ts, fs=fs)
        else:
            # Compute solely on valid parcels so NaN/empty parcels never poison
            # partial_correlation, crash mutual_information, or zero-fill wPLI.
            M = np.full((n_parcels, n_parcels), np.nan, dtype=np.float64)
            v_idx = np.flatnonzero(valid_cols)
            if v_idx.size >= 2:
                M_sub = cm.compute(measure, ts[:, v_idx], fs=fs)
                M[np.ix_(v_idx, v_idx)] = M_sub

        # Sanity check for Pearson before Fisher-Z
        if measure == "pearson" and xcpd_pearson is not None:
            diff = np.abs(M - xcpd_pearson)
            finite_diff = diff[np.isfinite(diff)]
            if finite_diff.size > 0:
                mean_diff = float(np.mean(finite_diff))
                max_diff = float(np.max(finite_diff))
                sanity_check["xcpd_pearson_mean_abs_diff"] = mean_diff
                sanity_check["xcpd_pearson_max_abs_diff"] = max_diff
                log.info(
                    "  [sanity] Pearson vs XCP-D: mean_abs_diff=%.2e  max_abs_diff=%.2e",
                    mean_diff, max_diff,
                )

        if fisher_applied:
            M = cm.fisher_z(M)
            fisher_z_applied.append(measure)

        save_relmat_tsv(out_path, M, labels)
        log.info("  [saved] %s", out_path.name)

    runtime = time.time() - t0

    meta = {
        "subject": subject,
        "session": session,
        "pipeline": pipeline,
        "atlas": atlas,
        "n_parcels": n_parcels,
        "n_timepoints": n_timepoints,
        "tr_seconds": tr,
        "measures": measures,
        "fisher_z_applied": fisher_z_applied,
        "sanity_check_vs_xcpd_pearson": sanity_check,
        "runtime_seconds": round(runtime, 3),
        "software": {
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "python": sys.version.split()[0],
        },
    }
    if extra_meta:
        meta.update(extra_meta)
    return meta


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run(
    bids_root: Path,
    subject: str,
    session: str,
    pipeline: str,
    atlases: list[str],
    measures: list[str],
    out_root: Path,
    tr: float,
    force: bool,
) -> None:
    """Top-level driver: iterate over atlases and compute all measures."""
    discovery = XcpdDiscovery(bids_root, pipeline=pipeline)
    outputs = discovery.get(subject, session, pipeline)
    custom_atlases = discover_custom_volumetric_atlases(bids_root)

    if not outputs.mean_timeseries and not (outputs.denoised_bold and custom_atlases):
        log.error(
            "No mean_timeseries (or denoised BOLD + volumetric atlas) found for %s/%s/%s under %s",
            subject, session, pipeline, bids_root,
        )
        sys.exit(1)

    available = set(outputs.mean_timeseries.keys())
    if outputs.denoised_bold is not None:
        available.update(custom_atlases.keys())
    missing = [a for a in atlases if a not in available]
    if missing:
        log.error(
            "Requested atlas(es) not available for %s/%s/%s: %s",
            subject, session, pipeline, missing,
        )
        log.error("Available atlases: %s", sorted(available))
        sys.exit(1)

    brain_mask_path = bids_root / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"

    for atlas in atlases:
        out_dir = (
            out_root / pipeline / subject / session / "network" / f"atlas-{atlas}"
        )
        out_dir.mkdir(parents=True, exist_ok=True)

        meta_path = out_dir / f"{subject}_{session}_atlas-{atlas}_meta.json"
        if meta_path.exists() and not force and _all_outputs_exist(
            out_dir, subject, session, atlas, measures
        ):
            log.info(
                "atlas=%s: all outputs exist, skipping (use --force to recompute)",
                atlas,
            )
            continue

        extra_meta: Optional[dict] = None
        if atlas in outputs.mean_timeseries:
            ts_path = outputs.mean_timeseries[atlas]
            extra_meta = {"timeseries_source": "xcpd_mean_timeseries_tsv"}
        else:
            if outputs.denoised_bold is None:
                raise RuntimeError(
                    f"Atlas {atlas!r} requires unsmoothed denoised BOLD for {subject}/{session}"
                )
            atlas_nifti, labels_tsv = custom_atlases[atlas]
            cached_ts = (
                out_dir / f"{subject}_{session}_atlas-{atlas}_desc-mean_timeseries.tsv"
            )
            cached_meta_path = (
                out_dir / f"{subject}_{session}_atlas-{atlas}_desc-mean_timeseries.meta.json"
            )
            if not brain_mask_path.is_file():
                log.warning(
                    "Dilated MNI mask not found at %s; proceeding without brain mask.",
                    brain_mask_path,
                )
            if cached_ts.exists() and cached_meta_path.exists() and not force:
                saved_ext = json.loads(cached_meta_path.read_text(encoding="utf-8"))
                expected_mask = brain_mask_path.name if brain_mask_path.is_file() else None
                if (
                    saved_ext.get("atlas_dseg_name") == atlas_nifti.name
                    and saved_ext.get("labels_tsv_name") == labels_tsv.name
                    and saved_ext.get("bold_name") == outputs.denoised_bold.name
                    and saved_ext.get("brain_mask_name") == expected_mask
                ):
                    log.info("atlas=%s: reusing cached extracted timeseries %s", atlas, cached_ts.name)
                    ts_path = cached_ts
                    extra_meta = saved_ext
                else:
                    log.info("atlas=%s: cached timeseries provenance mismatch; re-extracting.", atlas)
                    ts_arr, ts_labels, extra_meta = extract_parcel_timeseries_from_bold(
                        outputs.denoised_bold,
                        atlas_nifti,
                        labels_tsv,
                        brain_mask_path=brain_mask_path if brain_mask_path.is_file() else None,
                    )
                    pd.DataFrame(ts_arr, columns=ts_labels).to_csv(
                        cached_ts, sep="\t", index=False, float_format="%.8f"
                    )
                    cached_meta_path.write_text(json.dumps(extra_meta, indent=2) + "\n", encoding="utf-8")
                    ts_path = cached_ts
            else:
                log.info(
                    "atlas=%s: extracting parcel timeseries from %s using %s",
                    atlas, outputs.denoised_bold.name, atlas_nifti.name,
                )
                ts_arr, ts_labels, extra_meta = extract_parcel_timeseries_from_bold(
                    outputs.denoised_bold,
                    atlas_nifti,
                    labels_tsv,
                    brain_mask_path=brain_mask_path if brain_mask_path.is_file() else None,
                )
                pd.DataFrame(ts_arr, columns=ts_labels).to_csv(
                    cached_ts, sep="\t", index=False, float_format="%.8f"
                )
                cached_meta_path.write_text(json.dumps(extra_meta, indent=2) + "\n", encoding="utf-8")
                ts_path = cached_ts
                log.info(
                    "atlas=%s: cached extracted timeseries (%d×%d, empty_parcels=%d)",
                    atlas, ts_arr.shape[0], ts_arr.shape[1], extra_meta["n_empty_parcels"],
                )

        meta = process_atlas(
            subject=subject,
            session=session,
            pipeline=pipeline,
            atlas=atlas,
            measures=measures,
            ts_path=ts_path,
            relmat_path=outputs.pearson_relmat.get(atlas),
            out_dir=out_dir,
            tr=tr,
            force=force,
            extra_meta=extra_meta,
        )

        with meta_path.open("w") as fh:
            json.dump(meta, fh, indent=2)
        log.info("atlas=%s: meta saved → %s", atlas, meta_path.name)


def _all_outputs_exist(
    out_dir: Path,
    subject: str,
    session: str,
    atlas: str,
    measures: list[str],
) -> bool:
    """Return True if every expected output file is already present."""
    for measure in measures:
        fisher_applied = measure in cm.CORRELATION_TYPE
        suffix = _measure_suffix(measure, fisher_applied)
        fname = _out_filename(subject, session, atlas, measure, suffix)
        if not (out_dir / fname).exists():
            return False
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compute network/parcel connectivity from XCP-D mean timeseries.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--bids-root", required=True, type=Path,
                        help="BIDS project root (contains derivatives/preprocessing/xcpd/).")
    parser.add_argument("--subject", required=True,
                        help="Subject ID, e.g. sub-033.")
    parser.add_argument("--session", required=True,
                        help="Session ID, e.g. ses-01.")
    parser.add_argument("--pipeline", default="fc",
                        help="XCP-D pipeline name (fc, fc_gsr, ec).")
    parser.add_argument("--atlas", dest="atlases", action="append", required=True,
                        metavar="ATLAS",
                        help="Atlas name (repeatable). E.g. 4S256Parcels.")
    parser.add_argument(
        "--measures",
        default=",".join(sorted(cm.MEASURES.keys())),
        help="Comma-separated list of connectivity measures to compute.",
    )
    parser.add_argument("--out-root", type=Path, default=Path("derivatives/connectivity"),
                        help="Output root directory.")
    parser.add_argument("--tr", type=float, default=0.8,
                        help="Repetition time in seconds.")
    parser.add_argument("--force", action="store_true",
                        help="Recompute and overwrite existing outputs.")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = _parse_args(argv)
    measures = [m.strip() for m in args.measures.split(",") if m.strip()]

    # Resolve out_root relative to bids_root if it is a relative path
    out_root = (
        args.out_root if args.out_root.is_absolute()
        else args.bids_root / args.out_root
    )

    run(
        bids_root=args.bids_root,
        subject=args.subject,
        session=args.session,
        pipeline=args.pipeline,
        atlases=args.atlases,
        measures=measures,
        out_root=out_root,
        tr=args.tr,
        force=args.force,
    )


if __name__ == "__main__":
    main()
