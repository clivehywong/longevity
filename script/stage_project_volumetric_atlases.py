#!/usr/bin/env python3
"""Stage project 2 mm MNI152NLin6Asym volumetric atlases for NeuConn UI discovery.

Produces paired ``<Atlas>_MNI152NLin6Asym_2mm.nii.gz`` + ``<Atlas>_labels.tsv``
(with columns ``index``, ``label``, ``network``) + ``validation.json`` under:

  * ``atlases/longevity_442/LongevitySchaefer400TianCer_*`` (442 parcels:
    Tian S2 subcortex [32] + Schaefer-400 cortex [400] + King-2019 MDTB-10 [10])
  * ``atlases/difumo19/DiFuMo19_*`` (19 whole-brain Yeo-7 functional-mode blocks:
    7 cortical + 6 subcortical + 6 cerebellar)

All inputs can be overridden via CLI flags for offline/synthetic unit testing.
Existing source files are never modified.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
import pandas as pd

EXPECTED_SHAPE = (91, 109, 91)
TARGET_SUFFIX = "MNI152NLin6Asym_2mm.nii.gz"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_label_txt(path: Path) -> list[tuple[int, str]]:
    """Parse ``<int>\\t<label>`` (or whitespace-separated) atlas label file."""
    rows: list[tuple[int, str]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t", 1) if "\t" in line else line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed label row in {path}: {raw_line!r}")
        idx = int(parts[0].strip())
        label = parts[1].strip()
        if idx <= 0 or not label:
            raise ValueError(f"Invalid parcel entry in {path}: {raw_line!r}")
        rows.append((idx, label))
    if not rows:
        raise ValueError(f"No parcel labels found in {path}")
    indices = [idx for idx, _ in rows]
    if len(set(indices)) != len(indices):
        raise ValueError(f"Duplicate parcel indices in {path}")
    labels = [lbl for _, lbl in rows]
    if len(set(labels)) != len(labels):
        raise ValueError(f"Duplicate parcel labels in {path}")
    return sorted(rows, key=lambda item: item[0])


def _infer_longevity442_network(label: str) -> str:
    """Classify each LongevitySchaefer400TianCer parcel into a network/domain."""
    # Schaefer-400 cortical parcels: LH_<Net>_... or RH_<Net>_...
    m = re.match(
        r"^(?:LH|RH)_([A-Za-z]+[A-Za-z0-9]*?)(?:_[A-Za-z][A-Za-z0-9]*)*_\d+$",
        label,
    )
    if m:
        return m.group(1)
    # King-2019 MDTB-10 cerebellar parcels
    if label.startswith("Cerebellar_"):
        return "Cerebellar"
    # Tian S2 subcortical parcels (e.g., aHIP-rh, THA-DP-lh, pGP-lh)
    if "-" in label:
        return f"Subcortex_{label.split('-', 1)[0]}"
    return "Other"


def _infer_difumo19_network(label: str) -> str:
    """Return compartment prefix (Ctx / Sub / Cb) for DiFuMo19 block labels."""
    if "-" in label:
        return label.split("-", 1)[0]
    return "Block"


def _align_mask_to_atlas(mask_img: nib.Nifti1Image, atlas_img: nib.Nifti1Image) -> np.ndarray:
    """Return boolean mask aligned to atlas grid (handles lossless RAS/LAS flips)."""
    src_shape = tuple(int(x) for x in mask_img.shape[:3])
    dst_shape = tuple(int(x) for x in atlas_img.shape[:3])
    if src_shape != dst_shape:
        raise ValueError(f"Mask shape {src_shape} != atlas shape {dst_shape}")
    src_aff = np.asarray(mask_img.affine, dtype=np.float64)
    dst_aff = np.asarray(atlas_img.affine, dtype=np.float64)
    data = np.asarray(mask_img.get_fdata()) > 0
    if np.allclose(src_aff, dst_aff, atol=1e-3):
        return data
    mapping = np.linalg.inv(src_aff) @ dst_aff
    lin = mapping[:3, :3]
    trans = mapping[:3, 3]
    perm: list[int] = []
    flips: list[bool] = []
    used: set[int] = set()
    for dst_ax in range(3):
        nz = np.flatnonzero(np.abs(lin[:, dst_ax]) > 1e-6)
        if nz.size != 1:
            raise ValueError("Mask affine is not a pure signed axis permutation of atlas affine")
        src_ax = int(nz[0])
        val = float(lin[src_ax, dst_ax])
        if src_ax in used or not np.isclose(abs(val), 1.0, atol=1e-3):
            raise ValueError("Mask spacing/axes do not match atlas world grid")
        expected_t = float(src_shape[src_ax] - 1) if val < 0 else 0.0
        if not np.isclose(trans[src_ax], expected_t, atol=1e-3):
            raise ValueError("Mask origin does not match atlas world grid")
        used.add(src_ax)
        perm.append(src_ax)
        flips.append(val < 0)
    aligned = np.transpose(data, axes=tuple(perm))
    for dst_ax, do_flip in enumerate(flips):
        if do_flip:
            aligned = np.flip(aligned, axis=dst_ax)
    return np.ascontiguousarray(aligned)


def stage_atlas(
    *,
    atlas_name: str,
    source_nifti: Path,
    source_labels: Path,
    out_dir: Path,
    mask_path: Path | None,
    network_fn,
    expected_shape: tuple[int, int, int] | None = EXPECTED_SHAPE,
) -> dict[str, Any]:
    """Validate and stage one volumetric dseg atlas with unified qform/sform."""
    if not source_nifti.is_file():
        raise FileNotFoundError(f"Source NIfTI not found: {source_nifti}")
    if not source_labels.is_file():
        raise FileNotFoundError(f"Source labels file not found: {source_labels}")

    rows = _parse_label_txt(source_labels)
    img = nib.load(str(source_nifti))
    shape = tuple(int(x) for x in img.shape[:3])
    if img.ndim != 3:
        raise ValueError(f"Expected 3D label NIfTI for {atlas_name}, got shape {img.shape}")
    if expected_shape is not None and shape != expected_shape:
        raise ValueError(f"Expected shape {expected_shape} for {atlas_name}, got {shape}")

    data_raw = np.asarray(img.get_fdata(), dtype=np.float64)
    if not np.all(np.isfinite(data_raw)):
        raise ValueError(f"Non-finite values in atlas {source_nifti}")
    if np.any(data_raw < 0) or np.any(data_raw > np.iinfo(np.int16).max):
        raise ValueError(
            f"Atlas label values out of uint15/int16 range [0, {np.iinfo(np.int16).max}] in {source_nifti}"
        )
    data = np.rint(data_raw).astype(np.int16)
    if not np.allclose(data_raw, data, atol=1e-5):
        raise ValueError(f"Non-integer label values in atlas {source_nifti}")

    expected_ids = np.array([idx for idx, _ in rows], dtype=np.int64)
    present_ids = np.unique(data[data > 0])
    missing_ids = sorted(set(expected_ids.tolist()) - set(present_ids.tolist()))
    extra_ids = sorted(set(present_ids.tolist()) - set(expected_ids.tolist()))
    if extra_ids:
        raise ValueError(f"Atlas {atlas_name} contains unlabeled IDs: {extra_ids[:10]}")

    mask_bool: np.ndarray | None = None
    mask_overlap = None
    mask_sha = None
    if mask_path is not None and mask_path.is_file():
        mask_img = nib.load(str(mask_path))
        mask_bool = _align_mask_to_atlas(mask_img, img)
        atlas_nz = data > 0
        mask_overlap = round(float(np.sum(atlas_nz & mask_bool) / max(int(atlas_nz.sum()), 1)), 6)
        mask_sha = _sha256_file(mask_path)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_nifti = out_dir / f"{atlas_name}_{TARGET_SUFFIX}"
    out_labels = out_dir / f"{atlas_name}_labels.tsv"
    out_val = out_dir / "validation.json"

    header = img.header.copy()
    header.set_data_dtype(np.int16)
    out_img = nib.Nifti1Image(data, img.affine.copy(), header)
    out_img.set_qform(img.affine, code=4)
    out_img.set_sform(img.affine, code=4)
    nib.save(out_img, str(out_nifti))

    records = []
    vox_counts: list[int] = []
    in_mask_counts: list[int] = []
    for idx, label in rows:
        vox = data == idx
        cnt = int(vox.sum())
        cnt_m = int((vox & mask_bool).sum()) if mask_bool is not None else cnt
        vox_counts.append(cnt)
        in_mask_counts.append(cnt_m)
        records.append(
            {
                "index": idx,
                "label": label,
                "network": network_fn(label),
                "voxel_count_2mm": cnt,
                "voxel_count_in_mask_2mm": cnt_m,
            }
        )
    df = pd.DataFrame(records)
    df.to_csv(out_labels, sep="\t", index=False, lineterminator="\n")

    validation = {
        "atlas": atlas_name,
        "space": "MNI152NLin6Asym",
        "resolution_mm": 2.0,
        "shape": list(shape),
        "axcodes": list(nib.aff2axcodes(out_img.affine)),
        "dtype": "int16",
        "qform_code": 4,
        "sform_code": 4,
        "n_parcels": len(rows),
        "missing_parcel_ids": missing_ids,
        "voxel_count_min": int(min(vox_counts)),
        "voxel_count_median": float(np.median(vox_counts)),
        "voxel_count_max": int(max(vox_counts)),
        "voxel_count_in_mask_min": int(min(in_mask_counts)),
        "mask_overlap_fraction": mask_overlap,
        "network_counts": {str(k): int(v) for k, v in df["network"].value_counts().sort_index().items()},
        "inputs": {
            "source_nifti": {"name": source_nifti.name, "sha256": _sha256_file(source_nifti)},
            "source_labels": {"name": source_labels.name, "sha256": _sha256_file(source_labels)},
            "reference_mask": {"name": mask_path.name, "sha256": mask_sha} if mask_sha and mask_path else None,
        },
        "outputs": {
            "nifti": {"name": out_nifti.name, "sha256": _sha256_file(out_nifti)},
            "labels_tsv": {"name": out_labels.name, "sha256": _sha256_file(out_labels)},
        },
    }
    out_val.write_text(json.dumps(validation, indent=2) + "\n", encoding="utf-8")
    return validation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path("."))
    parser.add_argument("--mask", type=Path, default=None)
    parser.add_argument("--longevity442-nifti", type=Path, default=None)
    parser.add_argument("--longevity442-labels", type=Path, default=None)
    parser.add_argument("--difumo19-nifti", type=Path, default=None)
    parser.add_argument("--difumo19-labels", type=Path, default=None)
    parser.add_argument(
        "--skip-shape-check",
        action="store_true",
        help="Allow non-(91,109,91) volumes in synthetic unit tests.",
    )
    args = parser.parse_args(argv)

    root = args.project_root.expanduser().resolve()
    atlases_dir = root / "atlases"
    if args.mask is not None and not args.mask.expanduser().is_file():
        raise FileNotFoundError(f"Specified mask file does not exist: {args.mask}")
    mask_path = args.mask.expanduser() if args.mask is not None else (atlases_dir / "MNI152_T1_2mm_brain_mask_dil.nii.gz")
    exp_shape = None if args.skip_shape_check else EXPECTED_SHAPE

    specs = [
        (
            "LongevitySchaefer400TianCer",
            args.longevity442_nifti
            or (atlases_dir / "tian" / "LongevitySchaefer400TianCer_MNI152NLin6Asym_2mm_resampled.nii.gz"),
            args.longevity442_labels
            or (atlases_dir / "tian" / "LongevitySchaefer400TianCer_label.txt"),
            atlases_dir / "longevity_442",
            _infer_longevity442_network,
        ),
        (
            "DiFuMo19",
            args.difumo19_nifti
            or (atlases_dir / "difumo19_blocks_MNI152NLin6Asym_2mm.nii.gz"),
            args.difumo19_labels
            or (atlases_dir / "difumo19_blocks_label.txt"),
            atlases_dir / "difumo19",
            _infer_difumo19_network,
        ),
    ]

    for name, src_nii, src_lbl, out_dir, net_fn in specs:
        val = stage_atlas(
            atlas_name=name,
            source_nifti=src_nii,
            source_labels=src_lbl,
            out_dir=out_dir,
            mask_path=mask_path if mask_path.is_file() else None,
            network_fn=net_fn,
            expected_shape=exp_shape,
        )
        print(
            f"[OK] {name}: {val['n_parcels']} parcels, shape={val['shape']}, "
            f"axcodes={val['axcodes']}, mask_overlap={val['mask_overlap_fraction']}, "
            f"min_vox={val['voxel_count_min']}, missing={len(val['missing_parcel_ids'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
