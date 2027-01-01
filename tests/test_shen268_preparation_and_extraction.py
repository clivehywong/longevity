"""Hermetic tests for Shen 268 atlas preparation and BOLD parcel extraction."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT))

import compute_network_connectivity_xcpd as net_conn  # noqa: E402
import prepare_shen268_atlas as prep  # noqa: E402
from neuconn_app.utils.local_connectivity_runner import LocalConnectivityRunner  # noqa: E402
from neuconn_app.utils.seed_catalog import _infer_network  # noqa: E402
from neuconn_app.utils.xcpd_outputs import (  # noqa: E402
    discover_atlas_ids,
    discover_custom_volumetric_atlases,
)


def _make_mni_affine() -> np.ndarray:
    return np.array(
        [
            [-2.0, 0.0, 0.0, 90.0],
            [0.0, 2.0, 0.0, -126.0],
            [0.0, 0.0, 2.0, -72.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def test_infer_network_shen268() -> None:
    assert _infer_network("Shen268", "Shen268_DefaultMode_003") == "DefaultMode"
    assert _infer_network("Shen268", "Shen268_SubcorticalCerebellum_002") == "SubcorticalCerebellum"
    assert _infer_network("Shen268", "Shen268_VisualAssociation_268") == "VisualAssociation"
    assert _infer_network("Shen268", "UnrecognizedLabel") is None


def test_prepare_shen268_offline_synthetic(tmp_path: Path) -> None:
    """Verify 268-parcel nearest-neighbor resampling, labels TSV, and validation JSON."""
    ref_affine = _make_mni_affine()
    ref_shape = (91, 109, 91)
    ref_mask_data = np.ones(ref_shape, dtype=np.uint8)
    ref_img = nib.Nifti1Image(ref_mask_data, ref_affine)
    ref_img.header.set_qform(ref_affine, code=4)
    ref_img.header.set_sform(ref_affine, code=4)
    ref_path = tmp_path / "ref_mask.nii.gz"
    nib.save(ref_img, str(ref_path))

    # Place 268 disjoint 2x2x2 blocks inside the 2 mm grid.
    src_data = np.zeros(ref_shape, dtype=np.int16)
    coords_rows: list[dict[str, object]] = []
    net_rows: list[dict[str, object]] = []
    expected_counts = [29, 34, 20, 90, 50, 18, 9, 18]
    net_ids: list[int] = []
    for net_id, cnt in enumerate(expected_counts, start=1):
        net_ids.extend([net_id] * cnt)

    idx = 1
    for gz in range(10, 40, 3):
        for gy in range(10, 60, 3):
            for gx in range(10, 50, 3):
                if idx > 268:
                    break
                src_data[gx : gx + 2, gy : gy + 2, gz : gz + 2] = idx
                mean_ijk = np.array([gx + 0.5, gy + 0.5, gz + 0.5])
                xyz = ref_affine[:3, :3] @ mean_ijk + ref_affine[:3, 3]
                coords_rows.append(
                    {
                        "Node_No": idx,
                        "MNI_X": f"{xyz[0]:.2f}",
                        "MNI_Y": f"{xyz[1]:.2f}",
                        "MNI_Z": f"{xyz[2]:.2f}",
                        "Lobe": 1,
                        "IGNORE": 1,
                        "Network": 1,
                        "BrodLabel": 10,
                    }
                )
                net_rows.append({"Node": idx, "Network": net_ids[idx - 1]})
                idx += 1
            if idx > 268:
                break
        if idx > 268:
            break
    assert idx == 269

    src_img = nib.Nifti1Image(src_data, ref_affine)
    src_img.header.set_qform(ref_affine, code=4)
    src_img.header.set_sform(ref_affine, code=4)
    src_path = tmp_path / "src_shen.nii.gz"
    nib.save(src_img, str(src_path))

    net_csv = tmp_path / "networklabels.csv"
    with net_csv.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["Node", "Network"])
        w.writeheader()
        w.writerows(net_rows)

    coords_csv = tmp_path / "coords.csv"
    with coords_csv.open("w", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=["Node_No", "MNI_X", "MNI_Y", "MNI_Z", "Lobe", "IGNORE", "Network", "BrodLabel"],
        )
        w.writeheader()
        w.writerows(coords_rows)

    out_dir = tmp_path / "atlases" / "shen268"
    summary = prep.prepare_shen268(
        output_dir=out_dir,
        reference_mask=ref_path,
        source_nifti=src_path,
        network_csv=net_csv,
        coords_csv=coords_csv,
        min_voxels=5,
    )

    assert summary["n_parcels"] == 268
    assert summary["shape"] == [91, 109, 91]
    assert summary["dtype"] == "int16"
    assert summary["network_counts"]["MedialFrontal"] == 29
    assert summary["network_counts"]["SubcorticalCerebellum"] == 90
    assert (out_dir / "Shen268_MNI152NLin6Asym_2mm.nii.gz").is_file()
    assert (out_dir / "Shen268_labels.tsv").is_file()
    loaded = json.loads((out_dir / "validation.json").read_text())
    assert loaded["centroid_diff_mm_max"] < 0.01

    discovered = discover_custom_volumetric_atlases(tmp_path)
    assert "Shen268" in discovered


def test_extract_parcel_timeseries_matches_naive_loop_and_runs_end_to_end(tmp_path: Path) -> None:
    """Verify bincount extraction matches naive loop and keeps xcpd read-only."""
    affine = _make_mni_affine()
    shape = (8, 8, 8)
    n_t = 40
    rng = np.random.default_rng(123)

    # Create 4 parcels on a small synthetic grid matching BOLD geometry.
    atlas_data = np.zeros(shape, dtype=np.int16)
    atlas_data[1:3, 1:3, 1:3] = 1
    atlas_data[3:5, 1:3, 1:3] = 2
    atlas_data[1:3, 3:5, 1:3] = 3
    atlas_data[5:7, 5:7, 5:7] = 4  # intentionally outside mask to test NaN handling

    atlas_dir = tmp_path / "atlases" / "shen268"
    atlas_dir.mkdir(parents=True)
    atlas_nifti = atlas_dir / "Shen268_MNI152NLin6Asym_2mm.nii.gz"
    nib.save(nib.Nifti1Image(atlas_data, affine), str(atlas_nifti))

    labels_tsv = atlas_dir / "Shen268_labels.tsv"
    labels = [
        "Shen268_MedialFrontal_001",
        "Shen268_Frontoparietal_002",
        "Shen268_DefaultMode_003",
        "Shen268_Motor_004",
    ]
    pd.DataFrame({"index": [1, 2, 3, 4], "label": labels}).to_csv(
        labels_tsv, sep="\t", index=False
    )

    mask_data = np.zeros(shape, dtype=np.uint8)
    mask_data[0:5, 0:5, 0:5] = 1
    mask_path = tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    nib.save(nib.Nifti1Image(mask_data, affine), str(mask_path))

    bold_data = rng.normal(100.0, 10.0, size=(*shape, n_t)).astype(np.float32)
    # Add shared signal to parcels 1 and 2 so Pearson r > 0.
    sig = rng.normal(0.0, 25.0, size=n_t).astype(np.float32)
    bold_data[1:3, 1:3, 1:3, :] += sig
    bold_data[3:5, 1:3, 1:3, :] += sig

    func_dir = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / "sub-901" / "ses-01" / "func"
    func_dir.mkdir(parents=True)
    bold_path = func_dir / "sub-901_ses-01_task-rest_space-MNI152NLin6Asym_res-2_desc-denoised_bold.nii.gz"
    nib.save(nib.Nifti1Image(bold_data, affine), str(bold_path))
    xcpd_before = sorted(p.name for p in func_dir.iterdir())

    ts, out_labels, meta = net_conn.extract_parcel_timeseries_from_bold(
        bold_path, atlas_nifti, labels_tsv, brain_mask_path=mask_path
    )
    assert out_labels == labels
    assert meta["n_empty_parcels"] == 1

    # Compare parcels 1..3 against naive voxel averaging loop.
    for col_i, parcel_id in enumerate((1, 2, 3)):
        vox = (atlas_data == parcel_id) & (mask_data > 0)
        naive_mean = bold_data[vox].astype(np.float64).mean(axis=0)
        np.testing.assert_allclose(ts[:, col_i], naive_mean, rtol=1e-6, atol=1e-5)
    assert np.all(np.isnan(ts[:, 3]))

    # Verify custom volumetric atlas appears in discover_atlas_ids when denoised BOLD exists.
    assert discover_atlas_ids(tmp_path, "fc", include_custom_volumetric=True) == ["Shen268"]
    assert discover_atlas_ids(tmp_path, "fc", include_custom_volumetric=False) == []

    # Run CLI driver end-to-end and verify cached TSV + relmat-z + untouched xcpd/.
    out_root = tmp_path / "derivatives" / "connectivity"
    net_conn.run(
        bids_root=tmp_path,
        subject="sub-901",
        session="ses-01",
        pipeline="fc",
        atlases=["Shen268"],
        measures=["pearson"],
        out_root=out_root,
        tr=0.8,
        force=False,
    )
    net_dir = out_root / "fc" / "sub-901" / "ses-01" / "network" / "atlas-Shen268"
    assert (net_dir / "sub-901_ses-01_atlas-Shen268_desc-mean_timeseries.tsv").is_file()
    relmat_z = pd.read_csv(
        net_dir / "sub-901_ses-01_atlas-Shen268_measure-pearson_relmat-z.tsv",
        sep="\t",
        index_col=0,
    )
    assert relmat_z.shape == (4, 4)
    assert relmat_z.iloc[0, 1] > 1.0  # strong positive Fisher-z from shared signal
    meta_json = json.loads((net_dir / "sub-901_ses-01_atlas-Shen268_meta.json").read_text())
    assert meta_json["timeseries_source"] == "volumetric_dseg_from_xcpd_denoised_bold"
    assert sorted(p.name for p in func_dir.iterdir()) == xcpd_before


def test_extract_refuses_mismatched_affine(tmp_path: Path) -> None:
    affine_a = _make_mni_affine()
    affine_b = affine_a.copy()
    affine_b[0, 3] += 10.0

    atlas_nifti = tmp_path / "atlas.nii.gz"
    bold_nifti = tmp_path / "bold.nii.gz"
    labels_tsv = tmp_path / "labels.tsv"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.int16), affine_a), str(atlas_nifti))
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4, 10), dtype=np.float32), affine_b), str(bold_nifti))
    pd.DataFrame({"index": [1], "label": ["Shen268_Motor_001"]}).to_csv(labels_tsv, sep="\t", index=False)

    with pytest.raises(ValueError, match="affine"):
        net_conn.extract_parcel_timeseries_from_bold(bold_nifti, atlas_nifti, labels_tsv)


def test_local_connectivity_runner_network_plan_and_command(tmp_path: Path) -> None:
    items = LocalConnectivityRunner.plan_network(
        subjects_sessions={"sub-901": ["ses-01", "ses-02"]},
        atlases=["Shen268"],
        measures=["pearson"],
        bids_root=str(tmp_path),
        out_root="derivatives/connectivity",
        pipeline="fc",
    )
    assert len(items) == 2
    cmd = LocalConnectivityRunner.build_network_command(items[0])
    assert "--atlas" in cmd and "Shen268" in cmd
    assert "--subject" in cmd and "sub-901" in cmd
    assert str(cmd[1]).endswith("compute_network_connectivity_xcpd.py")


def test_ras_bold_las_atlas_producer_to_consumer_and_nan_isolation(tmp_path: Path) -> None:
    """Losslessly aligns LAS atlas/mask to RAS BOLD, isolates empty parcel across measures, and feeds group_matrix_stats."""
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
    import group_matrix_stats as gms

    shape = (6, 6, 6)
    n_t = 40
    # RAS BOLD vs LAS atlas & mask occupying identical world grid.
    ras_aff = np.array([[2, 0, 0, -5], [0, 2, 0, -5], [0, 0, 2, -5], [0, 0, 0, 1]], dtype=np.float64)
    las_aff = np.array([[-2, 0, 0, 5], [0, 2, 0, -5], [0, 0, 2, -5], [0, 0, 0, 1]], dtype=np.float64)

    # In LAS coords, parcel 1 at i=0..1 maps to RAS i=4..5; parcel 4 is outside mask (empty).
    atlas_las = np.zeros(shape, dtype=np.int16)
    atlas_las[0:2, 1:3, 1:3] = 1
    atlas_las[2:4, 1:3, 1:3] = 2
    atlas_las[4:6, 1:3, 1:3] = 3
    atlas_las[0:2, 4:6, 4:6] = 4

    mask_las = np.zeros(shape, dtype=np.uint8)
    mask_las[:, 0:4, 0:4] = 1

    atlas_dir = tmp_path / "atlases" / "shen268"
    atlas_dir.mkdir(parents=True)
    nib.save(nib.Nifti1Image(atlas_las, las_aff), str(atlas_dir / "Shen268_MNI152NLin6Asym_2mm.nii.gz"))
    nib.save(nib.Nifti1Image(mask_las, las_aff), str(tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"))
    labels = ["Shen268_MedialFrontal_001", "Shen268_Frontoparietal_002", "Shen268_DefaultMode_003", "Shen268_Motor_004"]
    pd.DataFrame({"index": [1, 2, 3, 4], "label": labels}).to_csv(atlas_dir / "Shen268_labels.tsv", sep="\t", index=False)

    rng = np.random.default_rng(77)
    bids_dir = tmp_path / "bids"
    bids_dir.mkdir()
    subjects = [f"sub-{901 + i}" for i in range(6)]
    pd.DataFrame({"participant_id": subjects, "group": ["Walking"] * 3 + ["Control"] * 3}).to_csv(
        bids_dir / "participants.tsv", sep="\t", index=False
    )

    out_root = tmp_path / "derivatives" / "connectivity"
    for sub in subjects:
        for ses in ("ses-01", "ses-02"):
            fdir = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / sub / ses / "func"
            fdir.mkdir(parents=True)
            bold_ras = rng.normal(100.0, 5.0, size=(*shape, n_t)).astype(np.float32)
            # Drive RAS i=4..5 (== LAS parcel 1) and RAS i=2..3 (== LAS parcel 2) together.
            shared = rng.normal(0.0, 15.0, size=n_t).astype(np.float32)
            bold_ras[4:6, 1:3, 1:3, :] += shared
            bold_ras[2:4, 1:3, 1:3, :] += shared
            bold_path = fdir / f"{sub}_{ses}_task-rest_space-MNI152NLin6Asym_res-2_desc-denoised_bold.nii.gz"
            nib.save(nib.Nifti1Image(bold_ras, ras_aff), str(bold_path))
            net_conn.run(
                bids_root=tmp_path,
                subject=sub,
                session=ses,
                pipeline="fc",
                atlases=["Shen268"],
                measures=["pearson", "partial_correlation", "mutual_information", "wpli"],
                out_root=out_root,
                tr=0.8,
                force=False,
            )

    # Verify empty parcel (idx 3) stays strictly NaN while healthy 3x3 submatrix is finite across all measures.
    ndir = out_root / "fc" / "sub-901" / "ses-01" / "network" / "atlas-Shen268"
    pz = pd.read_csv(ndir / "sub-901_ses-01_atlas-Shen268_measure-pearson_relmat-z.tsv", sep="\t", index_col=0).to_numpy()
    assert pz[0, 1] > 1.0  # proves RAS<->LAS flip mapped parcel 1 accurately
    for m, suf in [("partial_correlation", "relmat-z"), ("mutual_information", "relmat"), ("wpli", "relmat")]:
        mat = pd.read_csv(ndir / f"sub-901_ses-01_atlas-Shen268_measure-{m}_{suf}.tsv", sep="\t", index_col=0).to_numpy()
        assert np.all(np.isfinite(mat[:3, :3])), f"{m} healthy submatrix poisoned"
        assert np.all(np.isnan(mat[3, :])) and np.all(np.isnan(mat[:, 3])), f"{m} empty parcel not NaN"

    # Producer -> consumer check: group_matrix_stats reads real relmat-z.tsv files directly.
    res = gms.run_group_matrix_stats(
        bids_root=tmp_path,
        pipeline="fc",
        kind="network",
        atlas="Shen268",
        seed_id=None,
        measure="pearson",
        contrast="ses-02_minus_ses-01",
        method="paired_t_fdr",
        threshold=3.1,
        n_permutations=100,
        alpha=0.05,
        group_csv=bids_dir / "participants.tsv",
        out_dir=tmp_path / "group_out",
    )
    assert res["n_tested_edges"] == 3  # 3 healthy pairs; 3 involving empty parcel excluded
    assert res["n_excluded_invalid_edges"] == 3
