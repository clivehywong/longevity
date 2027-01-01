#!/usr/bin/env python3
"""Download, resample, and validate the Finn/Shen 268 volumetric atlas.

Fetches the ANTs MultiLabel-aligned ``shen_1mm_268_parcellation_MNI152NLin6Asym.nii.gz``
and canonical Finn et al. (2015) 8-network labels from CANlab, plus MNI centroids
from ``esfinn/intersubj_rsa``, resamples the 1 mm label volume with nearest-neighbor
interpolation onto the project's 2 mm ``MNI152NLin6Asym`` reference mask grid, and
writes:

* ``Shen268_MNI152NLin6Asym_2mm.nii.gz`` (int16, ``qform == sform``)
* ``Shen268_labels.tsv`` (index, label, network_id, network, mni_x, mni_y, mni_z, voxel_count_2mm)
* ``validation.json`` (SHA-256 checksums, grid geometry, counts, centroid checks)

All inputs can be overridden with local paths via ``--source-nifti``,
``--network-csv``, and ``--coords-csv`` for offline execution and hermetic tests.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
import scipy
from nilearn.image import resample_to_img

DEFAULT_SOURCE_NIFTI_URL = (
    "https://raw.githubusercontent.com/canlab/Neuroimaging_Pattern_Masks/master/"
    "Atlases_and_parcellations/2013_Shen_Constable_NIMG_268_parcellation/"
    "shen_1mm_268_parcellation_MNI152NLin6Asym.nii.gz"
)
DEFAULT_NETWORK_CSV_URL = (
    "https://raw.githubusercontent.com/canlab/Neuroimaging_Pattern_Masks/master/"
    "Atlases_and_parcellations/2013_Shen_Constable_NIMG_268_parcellation/"
    "shen_268_parcellation_networklabels.csv"
)
DEFAULT_COORDS_CSV_URL = (
    "https://raw.githubusercontent.com/esfinn/intersubj_rsa/master/"
    "xilin_268parc_labels.csv"
)

#: Canonical Finn et al. (2015, Nature Neuroscience) 8-network integer mapping.
#: Expected node counts: 29, 34, 20, 90, 50, 18, 9, 18 (sum = 268).
FINN_2015_NETWORKS: dict[int, str] = {
    1: "MedialFrontal",
    2: "Frontoparietal",
    3: "DefaultMode",
    4: "SubcorticalCerebellum",
    5: "Motor",
    6: "VisualI",
    7: "VisualII",
    8: "VisualAssociation",
}

EXPECTED_NODE_COUNT = 268
MIN_VOXELS_PER_PARCEL = 5


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_if_needed(
    local_override: Path | None,
    url: str,
    dest: Path,
) -> tuple[Path, str]:
    if local_override is not None:
        resolved = local_override.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Input file not found: {resolved}")
        return resolved, str(resolved)
    req = urllib.request.Request(url, headers={"User-Agent": "longevity-atlas-prep/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return dest, url


def _load_network_labels(path: Path) -> dict[int, int]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    reader = csv.DictReader(lines)
    if not reader.fieldnames:
        raise ValueError(f"Empty network CSV: {path}")
    fields = {name.strip().lower(): name for name in reader.fieldnames}
    node_col = fields.get("node")
    net_col = fields.get("network")
    if not node_col or not net_col:
        raise ValueError(f"Network CSV missing Node/Network columns: {reader.fieldnames}")
    mapping: dict[int, int] = {}
    for row in reader:
        raw_node = (row.get(node_col) or "").strip()
        raw_net = (row.get(net_col) or "").strip()
        if not raw_node or not raw_net:
            continue
        node_id = int(float(raw_node))
        net_id = int(float(raw_net))
        if net_id not in FINN_2015_NETWORKS:
            raise ValueError(f"Unexpected Finn network id {net_id} for node {node_id}")
        mapping[node_id] = net_id
    if set(mapping.keys()) != set(range(1, EXPECTED_NODE_COUNT + 1)):
        raise ValueError(
            f"Expected nodes 1..{EXPECTED_NODE_COUNT}, got {len(mapping)} entries"
        )
    return mapping


def _load_coords(path: Path) -> dict[int, tuple[float, float, float]]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    reader = csv.DictReader(lines)
    if not reader.fieldnames:
        raise ValueError(f"Empty coords CSV: {path}")
    fields = {name.strip().lower(): name for name in reader.fieldnames}
    node_col = fields.get("node_no") or fields.get("node")
    x_col = fields.get("mni_x")
    y_col = fields.get("mni_y")
    z_col = fields.get("mni_z")
    if not all([node_col, x_col, y_col, z_col]):
        raise ValueError(f"Coords CSV missing required columns: {reader.fieldnames}")
    coords: dict[int, tuple[float, float, float]] = {}
    for row in reader:
        raw_node = (row.get(node_col or "") or "").strip()
        if not raw_node:
            continue
        node_id = int(float(raw_node))
        coords[node_id] = (
            float(row[x_col or ""]),
            float(row[y_col or ""]),
            float(row[z_col or ""]),
        )
    if set(coords.keys()) != set(range(1, EXPECTED_NODE_COUNT + 1)):
        raise ValueError(
            f"Expected coord nodes 1..{EXPECTED_NODE_COUNT}, got {len(coords)} entries"
        )
    return coords


def prepare_shen268(
    *,
    output_dir: Path,
    reference_mask: Path,
    source_nifti: Path | None = None,
    network_csv: Path | None = None,
    coords_csv: Path | None = None,
    min_voxels: int = MIN_VOXELS_PER_PARCEL,
    max_centroid_diff_mm: float = 10.0,
) -> dict[str, Any]:
    """Build and validate ``Shen268_MNI152NLin6Asym_2mm.nii.gz`` and metadata."""
    output_dir = output_dir.expanduser().resolve()
    reference_mask = reference_mask.expanduser().resolve()
    if not reference_mask.is_file():
        raise FileNotFoundError(f"Reference mask not found: {reference_mask}")
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="shen268_prep_") as tmp_str:
        tmp_dir = Path(tmp_str)
        src_nifti_path, src_nifti_origin = _download_if_needed(
            source_nifti, DEFAULT_SOURCE_NIFTI_URL, tmp_dir / "shen_1mm.nii.gz"
        )
        net_csv_path, net_csv_origin = _download_if_needed(
            network_csv, DEFAULT_NETWORK_CSV_URL, tmp_dir / "networklabels.csv"
        )
        coords_csv_path, coords_csv_origin = _download_if_needed(
            coords_csv, DEFAULT_COORDS_CSV_URL, tmp_dir / "coords.csv"
        )

        network_map = _load_network_labels(net_csv_path)
        coords_map = _load_coords(coords_csv_path)

        ref_img = nib.load(str(reference_mask))
        src_img = nib.load(str(source_nifti if source_nifti is not None else src_nifti_path))
        src_qcode = int(src_img.header["qform_code"])
        src_scode = int(src_img.header["sform_code"])
        if src_qcode <= 0 and src_scode <= 0:
            raise ValueError(
                f"Source NIfTI lacks valid qform and sform header codes: {src_nifti_path}"
            )
        src_axcodes = list(nib.aff2axcodes(src_img.affine))
        ref_mask_bool = np.asarray(ref_img.get_fdata()) > 0
        resampled_img = resample_to_img(
            src_img,
            ref_img,
            interpolation="nearest",
            force_resample=True,
            copy_header=True,
        )
        raw_data = np.asarray(resampled_img.get_fdata(), dtype=np.float64)
        if not np.all(np.isfinite(raw_data)):
            raise ValueError("Resampled Shen 268 volume contains non-finite values")
        data_int = np.rint(raw_data).astype(np.int16)

        unique_vals = set(int(v) for v in np.unique(data_int))
        expected_vals = set(range(0, EXPECTED_NODE_COUNT + 1))
        if unique_vals != expected_vals:
            missing = sorted(expected_vals - unique_vals)
            extra = sorted(unique_vals - expected_vals)
            raise ValueError(
                f"Resampled atlas label mismatch: missing={missing[:10]} (n={len(missing)}), "
                f"extra={extra[:10]} (n={len(extra)})"
            )

        out_affine = np.asarray(ref_img.affine, dtype=np.float64)
        spatial_code = int(ref_img.header["sform_code"]) or int(ref_img.header["qform_code"]) or 4
        out_header = ref_img.header.copy()
        out_header.set_data_dtype(np.int16)
        out_header.set_qform(out_affine, code=spatial_code)
        out_header.set_sform(out_affine, code=spatial_code)
        out_img = nib.Nifti1Image(data_int, out_affine, header=out_header)

        out_nifti = output_dir / "Shen268_MNI152NLin6Asym_2mm.nii.gz"
        nib.save(out_img, str(out_nifti))

        # Recompute centroids and voxel counts on the saved 2 mm volume.
        voxel_counts: dict[int, int] = {}
        in_mask_counts: dict[int, int] = {}
        centroid_diffs_mm: list[float] = []
        tsv_rows: list[dict[str, Any]] = []
        network_counts: dict[str, int] = {name: 0 for name in FINN_2015_NETWORKS.values()}

        for idx in range(1, EXPECTED_NODE_COUNT + 1):
            vox_ijk = np.argwhere(data_int == idx)
            count = int(vox_ijk.shape[0])
            in_mask_count = int(np.sum(ref_mask_bool[data_int == idx]))
            if count < min_voxels:
                raise ValueError(
                    f"Parcel {idx} has only {count} voxels after 2 mm resampling "
                    f"(minimum required: {min_voxels})"
                )
            if in_mask_count < min_voxels:
                raise ValueError(
                    f"Parcel {idx} has only {in_mask_count} in-mask voxels after 2 mm resampling "
                    f"(minimum required: {min_voxels})"
                )
            voxel_counts[idx] = count
            in_mask_counts[idx] = in_mask_count
            mean_ijk = vox_ijk.mean(axis=0)
            est_xyz = out_affine[:3, :3] @ mean_ijk + out_affine[:3, 3]
            ref_xyz = coords_map[idx]
            diff_mm = float(np.linalg.norm(est_xyz - np.asarray(ref_xyz)))
            centroid_diffs_mm.append(diff_mm)

            net_id = network_map[idx]
            net_name = FINN_2015_NETWORKS[net_id]
            network_counts[net_name] += 1
            tsv_rows.append(
                {
                    "index": idx,
                    "label": f"Shen268_{net_name}_{idx:03d}",
                    "network_id": net_id,
                    "network": net_name,
                    "mni_x": f"{est_xyz[0]:.2f}",
                    "mni_y": f"{est_xyz[1]:.2f}",
                    "mni_z": f"{est_xyz[2]:.2f}",
                    "voxel_count_2mm": count,
                    "voxel_count_in_mask_2mm": in_mask_count,
                }
            )

        max_diff = float(np.max(centroid_diffs_mm))
        median_diff = float(np.median(centroid_diffs_mm))
        if max_centroid_diff_mm > 0 and max_diff > max_centroid_diff_mm:
            raise ValueError(
                f"Max centroid deviation {max_diff:.2f} mm exceeds limit "
                f"{max_centroid_diff_mm:.2f} mm (possible template misalignment)"
            )

        out_tsv = output_dir / "Shen268_labels.tsv"
        fieldnames = [
            "index",
            "label",
            "network_id",
            "network",
            "mni_x",
            "mni_y",
            "mni_z",
            "voxel_count_2mm",
            "voxel_count_in_mask_2mm",
        ]
        with out_tsv.open("w", encoding="utf-8", newline="\n") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(tsv_rows)

        nonzero_total = int(np.sum(data_int > 0))
        overlap_total = int(np.sum((data_int > 0) & ref_mask_bool))
        mask_overlap_fraction = round(overlap_total / nonzero_total, 6) if nonzero_total else 0.0
        counts_arr = np.asarray(list(voxel_counts.values()), dtype=np.int64)
        in_mask_arr = np.asarray(list(in_mask_counts.values()), dtype=np.int64)
        validation: dict[str, Any] = {
            "atlas": "Shen268",
            "space": "MNI152NLin6Asym",
            "resolution_mm": 2.0,
            "shape": [int(x) for x in data_int.shape],
            "affine": [[float(v) for v in row] for row in out_affine],
            "axcodes": list(nib.aff2axcodes(out_affine)),
            "dtype": str(data_int.dtype),
            "qform_code": int(out_img.header["qform_code"]),
            "sform_code": int(out_img.header["sform_code"]),
            "source_qform_code": src_qcode,
            "source_sform_code": src_scode,
            "source_axcodes": src_axcodes,
            "mask_overlap_fraction": mask_overlap_fraction,
            "n_parcels": EXPECTED_NODE_COUNT,
            "network_counts": network_counts,
            "voxel_count_min": int(counts_arr.min()),
            "voxel_count_median": float(np.median(counts_arr)),
            "voxel_count_max": int(counts_arr.max()),
            "voxel_count_in_mask_min": int(in_mask_arr.min()),
            "centroid_diff_mm_median": round(median_diff, 3),
            "centroid_diff_mm_max": round(max_diff, 3),
            "software": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
                "nibabel": nib.__version__,
                "scipy": scipy.__version__,
            },
            "inputs": {
                "source_nifti": {
                    "origin": src_nifti_origin,
                    "sha256": _sha256_file(src_nifti_path),
                },
                "network_csv": {
                    "origin": net_csv_origin,
                    "sha256": _sha256_file(net_csv_path),
                },
                "coords_csv": {
                    "origin": coords_csv_origin,
                    "sha256": _sha256_file(coords_csv_path),
                },
                "reference_mask": {
                    "name": reference_mask.name,
                    "sha256": _sha256_file(reference_mask),
                },
            },
            "outputs": {
                "nifti": {
                    "name": out_nifti.name,
                    "sha256": _sha256_file(out_nifti),
                },
                "labels_tsv": {
                    "name": out_tsv.name,
                    "sha256": _sha256_file(out_tsv),
                },
            },
        }
        out_json = output_dir / "validation.json"
        out_json.write_text(json.dumps(validation, indent=2) + "\n", encoding="utf-8")
        return validation


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare Finn/Shen 268 volumetric atlas in MNI152NLin6Asym 2 mm space."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Destination directory for Shen268_MNI152NLin6Asym_2mm.nii.gz, labels TSV, and validation JSON.",
    )
    parser.add_argument(
        "--reference-mask",
        type=Path,
        required=True,
        help="Reference 2 mm MNI152NLin6Asym brain mask NIfTI defining target grid/affine.",
    )
    parser.add_argument("--source-nifti", type=Path, default=None, help="Optional local 1 mm Shen 268 NIfTI.")
    parser.add_argument("--network-csv", type=Path, default=None, help="Optional local Finn 2015 network CSV.")
    parser.add_argument("--coords-csv", type=Path, default=None, help="Optional local xilin_268parc_labels.csv.")
    parser.add_argument(
        "--min-voxels",
        type=int,
        default=MIN_VOXELS_PER_PARCEL,
        help="Minimum voxel count required per parcel after 2 mm resampling.",
    )
    parser.add_argument(
        "--max-centroid-diff-mm",
        type=float,
        default=10.0,
        help="Maximum allowed deviation (mm) between resampled and published parcel centroids.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    summary = prepare_shen268(
        output_dir=args.output_dir,
        reference_mask=args.reference_mask,
        source_nifti=args.source_nifti,
        network_csv=args.network_csv,
        coords_csv=args.coords_csv,
        min_voxels=args.min_voxels,
        max_centroid_diff_mm=args.max_centroid_diff_mm,
    )
    print(
        f"Prepared Shen268 atlas: {summary['n_parcels']} parcels, "
        f"shape={summary['shape']}, "
        f"voxels[min/med/max]={summary['voxel_count_min']}/"
        f"{summary['voxel_count_median']:.1f}/{summary['voxel_count_max']}, "
        f"centroid_diff_mm[med/max]={summary['centroid_diff_mm_median']}/"
        f"{summary['centroid_diff_mm_max']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
