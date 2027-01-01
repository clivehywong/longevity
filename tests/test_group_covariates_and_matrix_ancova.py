"""Hermetic tests for privacy-safe covariates, Delta ANCOVA, and matrix Freedman–Lane GLM."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import group_covariate_utils as gcov  # noqa: E402
import group_matrix_stats as gms  # noqa: E402
from neuconn_app.scripts.group_delta_stats import DeltaStatsRunner  # noqa: E402
from neuconn_app.utils.group_matrix_results import (  # noqa: E402
    canonical_run_relpath,
    discover_runs,
    load_run,
    public_report_metadata,
)


def _write_synthetic_cohort(
    root: Path,
    *,
    n_walk: int = 8,
    n_ctrl: int = 8,
    missing_age_sub: str | None = None,
) -> tuple[Path, list[str]]:
    """Create synthetic participants.tsv (with dummy Name column) + XCP-D motion TSVs."""
    rng = np.random.default_rng(7)
    bids_dir = root / "bids"
    bids_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    subjects = []
    for i in range(n_walk + n_ctrl):
        sub = f"sub-{901 + i}"
        subjects.append(sub)
        grp = "Walking" if i < n_walk else "Control"
        age = float(np.nan) if sub == missing_age_sub else float(60 + rng.integers(0, 15))
        sex = "F" if i % 3 != 0 else "M"
        rows.append(
            {
                "participant_id": sub,
                "Name": f"SYNTHETIC_PRIVATE_TOKEN_{i}",
                "Age": age,
                "Gender": sex,
                "group": grp,
            }
        )
        for ses in ("ses-01", "ses-02"):
            func_dir = root / "derivatives" / "preprocessing" / "xcpd" / "fc" / sub / ses / "func"
            func_dir.mkdir(parents=True, exist_ok=True)
            fd_vals = rng.uniform(0.08, 0.30, size=20)
            pd.DataFrame({"framewise_displacement": fd_vals}).to_csv(
                func_dir / f"{sub}_{ses}_task-rest_motion.tsv",
                sep="\t",
                index=False,
            )

    tsv_path = bids_dir / "participants.tsv"
    pd.DataFrame(rows).to_csv(tsv_path, sep="\t", index=False)
    return tsv_path, subjects


def test_participants_loader_never_loads_name_column(tmp_path: Path) -> None:
    tsv_path, _ = _write_synthetic_cohort(tmp_path, n_walk=4, n_ctrl=4)
    df = gcov.load_participants_covariates(tsv_path)
    assert "Name" not in df.columns
    assert "name" not in [c.lower() for c in df.columns]
    assert {"subject_id", "group", "age", "sex"}.issubset(df.columns)
    assert "SYNTHETIC_PRIVATE_TOKEN" not in df.to_csv(index=False)


def test_delta_ancova_design_demeaning_exclusion_and_rank_guard(tmp_path: Path) -> None:
    tsv_path, subjects = _write_synthetic_cohort(
        tmp_path, n_walk=5, n_ctrl=5, missing_age_sub="sub-905"
    )
    design = gcov.build_delta_ancova_design(
        subjects=subjects,
        groups=None,
        covariates="fd,age,sex",
        bids_root=tmp_path,
        pipeline="fc",
        participants_tsv=tsv_path,
        two_group=True,
    )
    assert design.design_columns == ["Walking", "Control", "age", "fd", "sex"]
    assert design.design_matrix.shape == (9, 5)
    assert design.residual_df == 4
    assert design.excluded_missing_covariates == [{"subject_id": "sub-905", "missing": ["age"]}]
    # Covariates must be strictly grand-mean centered.
    np.testing.assert_allclose(design.design_matrix[:, 2:].mean(axis=0), 0.0, atol=1e-12)
    np.testing.assert_allclose(design.contrast_matrix[0], [1, -1, 0, 0, 0])
    np.testing.assert_allclose(design.contrast_matrix[1], [-1, 1, 0, 0, 0])

    # Rank deficiency (constant sex) must fail closed.
    bad_tsv = tmp_path / "bids" / "all_female.tsv"
    df_bad = pd.read_csv(tsv_path, sep="\t")
    df_bad["Gender"] = "F"
    df_bad.to_csv(bad_tsv, sep="\t", index=False)
    with pytest.raises(ValueError, match="rank-deficient"):
        gcov.build_delta_ancova_design(
            subjects=subjects,
            groups=None,
            covariates="sex",
            bids_root=tmp_path,
            pipeline="fc",
            participants_tsv=bad_tsv,
            two_group=True,
        )


def test_delta_stats_runner_with_stub_fsl_randomise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Execute DeltaStatsRunner end-to-end with stub fslmaths/fslmerge/randomise."""
    tsv_path, subjects = _write_synthetic_cohort(
        tmp_path, n_walk=5, n_ctrl=5, missing_age_sub="sub-905"
    )
    mask_dir = tmp_path / "atlases"
    mask_dir.mkdir(parents=True)
    affine = np.eye(4)
    mask_path = mask_dir / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    nib.save(nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.uint8), affine), str(mask_path))

    seed_id = "atlas-4S256Parcels_parcel-LH_Hippocampus"
    for sub in subjects:
        for ses in ("ses-01", "ses-02"):
            sdir = tmp_path / "derivatives" / "connectivity" / "fc" / sub / ses / "seed" / seed_id
            sdir.mkdir(parents=True)
            zmap = sdir / f"{sub}_{ses}_seed-{seed_id}_measure-pearson_seed-to-voxel_zmap.nii.gz"
            nib.save(nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), affine), str(zmap))

    # Install stub FSL binaries logging randomise CLI args.
    stub_bin = tmp_path / "stub_fsl"
    stub_bin.mkdir()
    args_log = tmp_path / "randomise_args.txt"

    def _write_stub(name: str, body: str) -> None:
        p = stub_bin / name
        p.write_text("#!/usr/bin/env python3\n" + body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    _write_stub(
        "fslmaths",
        "import shutil, sys; shutil.copyfile(sys.argv[1], sys.argv[-1])\n",
    )
    _write_stub(
        "fslmerge",
        "import nibabel as nib, numpy as np, sys\n"
        "out = sys.argv[2]; imgs = [nib.load(p).get_fdata() for p in sys.argv[3:]]\n"
        "nib.save(nib.Nifti1Image(np.stack(imgs, axis=-1), np.eye(4)), out)\n",
    )
    _write_stub(
        "randomise",
        f"import nibabel as nib, numpy as np, sys\n"
        f"open({str(args_log)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        "out_prefix = sys.argv[sys.argv.index('-o') + 1]\n"
        "for k in (1, 2):\n"
        "    nib.save(nib.Nifti1Image(np.zeros((4,4,4), dtype=np.float32), np.eye(4)), f'{out_prefix}_tstat{k}.nii.gz')\n"
        "    nib.save(nib.Nifti1Image(np.zeros((4,4,4), dtype=np.float32), np.eye(4)), f'{out_prefix}_tfce_corrp_tstat{k}.nii.gz')\n",
    )
    monkeypatch.setenv("PATH", f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    runner = DeltaStatsRunner(
        bids_root=str(tmp_path),
        seed="atlas-4S256Parcels:LH_Hippocampus",
        pipeline="fc",
        measure="pearson",
        n_perm=200,
        mask_path=str(mask_path),
        canonical_order_csv=str(tsv_path),
        participants_tsv=str(tsv_path),
        correction="TFCE",
        covariates="fd,age,sex",
    )
    assert runner.run() is True

    expected_dir = (
        tmp_path
        / "derivatives"
        / "connectivity"
        / "fc"
        / "group"
        / "seed"
        / seed_id
        / "measure-pearson"
        / "delta_cov-age-fd-sex"
    )
    assert expected_dir.is_dir()
    rand_args = args_log.read_text()
    assert "-D" not in rand_args.split()
    assert "-T" in rand_args.split()
    assert "-n 200" in rand_args
    assert "--seed=42" in rand_args.split()

    meta = json.loads((expected_dir / "metadata.json").read_text())
    assert meta["covariates"] == ["age", "fd", "sex"]
    assert meta["design_columns"] == ["Walking", "Control", "age", "fd", "sex"]
    assert meta["n_walking"] == 4  # sub-905 excluded for missing age
    assert meta["n_control"] == 5
    assert meta["residual_df"] == 4
    assert meta["rng_seed"] == 42
    assert meta["mask_policy_compliant"] is True
    assert isinstance(meta["mask_sha256"], str) and len(meta["mask_sha256"]) == 64
    assert meta["excluded_fslmaths_failed"] == []
    assert "SYNTHETIC_PRIVATE_TOKEN" not in json.dumps(meta)


def test_matrix_ancova_matches_scipy_ols_and_detects_planted_nbs(tmp_path: Path) -> None:
    """Verify exact OLS t-stats, Freedman–Lane determinism, NBS detection, and viewer discovery."""
    tsv_path, subjects = _write_synthetic_cohort(tmp_path, n_walk=12, n_ctrl=12)
    rng = np.random.default_rng(2027)
    n_parcels = 12
    labels = [f"Shen268_Motor_{i + 1:03d}" for i in range(n_parcels)]
    ri, ci = np.triu_indices(n_parcels, k=1)

    # Plant strong Walking > Control delta effect in a 5-node clique (nodes 0..4).
    clique_edges = {(a, b) for a in range(5) for b in range(a + 1, 5)}

    for idx, sub in enumerate(subjects):
        is_walk = idx < 12
        for ses_i, ses in enumerate(("ses-01", "ses-02")):
            ndir = tmp_path / "derivatives" / "connectivity" / "fc" / sub / ses / "network" / "atlas-Shen268"
            ndir.mkdir(parents=True)
            mat = np.eye(n_parcels)
            noise = rng.normal(0.0, 0.25, size=len(ri))
            if ses_i == 1 and is_walk:
                for e_idx, (r, c) in enumerate(zip(ri, ci)):
                    if (int(r), int(c)) in clique_edges:
                        noise[e_idx] += 1.6
            mat[ri, ci] = noise
            mat[ci, ri] = noise
            df = pd.DataFrame(mat, index=labels, columns=labels)
            df.index.name = "Node"
            df.to_csv(
                ndir / f"{sub}_{ses}_atlas-Shen268_measure-pearson_relmat-z.tsv",
                sep="\t",
            )

    rel_out_fdr = canonical_run_relpath(
        "fc", "Shen268", "pearson", "walking_minus_control_delta", "paired_t_fdr",
        covariates=("fd", "age", "sex"),
    )
    assert "walking_minus_control_delta_cov-age-fd-sex/paired_t_fdr/" in rel_out_fdr

    out_fdr = tmp_path / rel_out_fdr
    res_fdr = gms.run_group_matrix_stats(
        bids_root=tmp_path,
        pipeline="fc",
        kind="network",
        atlas="Shen268",
        seed_id=None,
        measure="pearson",
        contrast="walking_minus_control_delta",
        method="paired_t_fdr",
        threshold=3.1,
        n_permutations=200,
        alpha=0.05,
        group_csv=tsv_path,
        participants_tsv=tsv_path,
        covariates="fd,age,sex",
        out_dir=out_fdr,
        rng_seed=42,
    )

    # Cross-check exact OLS t-statistics against independent scipy/numpy reference.
    X1, X2, _, subs_loaded = gms.load_paired_matrices(
        bids_root=tmp_path,
        pipeline="fc",
        kind="network",
        atlas="Shen268",
        seed_id=None,
        measure="pearson",
        contrast="walking_minus_control_delta",
        group_csv=tsv_path,
    )
    diffs, _, _ = gms.extract_edge_diffs(X1, X2, "network")
    design = gcov.build_delta_ancova_design(
        subjects=subs_loaded,
        groups=None,
        covariates="fd,age,sex",
        bids_root=tmp_path,
        pipeline="fc",
        participants_tsv=tsv_path,
        two_group=True,
    )
    idx_map = {s: i for i, s in enumerate(subs_loaded)}
    Y_ref = diffs[[idx_map[s] for s in design.subjects]]
    X_ref = design.design_matrix
    c_ref = np.array([1.0, -1.0, 0.0, 0.0, 0.0])
    beta_ref, _, _, _ = np.linalg.lstsq(X_ref, Y_ref, rcond=None)
    resid = Y_ref - X_ref @ beta_ref
    df_ref = X_ref.shape[0] - X_ref.shape[1]
    s2 = np.sum(resid ** 2, axis=0) / df_ref
    c_var = float(c_ref @ np.linalg.inv(X_ref.T @ X_ref) @ c_ref)
    t_ref = (c_ref @ beta_ref) / np.sqrt(s2 * c_var)
    np.testing.assert_allclose(res_fdr["t"], t_ref, rtol=1e-9, atol=1e-9)
    assert res_fdr["df"] == df_ref == 19
    assert int(res_fdr["rejected"].sum()) >= len(clique_edges)

    # Verify NBS detects the planted 5-node clique with Freedman–Lane permutation.
    rel_out_nbs = canonical_run_relpath(
        "fc", "Shen268", "pearson", "walking_minus_control_delta", "nbs",
        covariates=("fd", "age", "sex"),
    )
    out_nbs = tmp_path / rel_out_nbs
    res_nbs_1 = gms.run_group_matrix_stats(
        bids_root=tmp_path,
        pipeline="fc",
        kind="network",
        atlas="Shen268",
        seed_id=None,
        measure="pearson",
        contrast="walking_minus_control_delta",
        method="nbs",
        threshold=3.1,
        n_permutations=300,
        alpha=0.05,
        group_csv=tsv_path,
        participants_tsv=tsv_path,
        covariates="fd,age,sex",
        out_dir=out_nbs,
        rng_seed=42,
    )
    res_nbs_2 = gms.run_group_matrix_stats(
        bids_root=tmp_path,
        pipeline="fc",
        kind="network",
        atlas="Shen268",
        seed_id=None,
        measure="pearson",
        contrast="walking_minus_control_delta",
        method="nbs",
        threshold=3.1,
        n_permutations=300,
        alpha=0.05,
        group_csv=tsv_path,
        participants_tsv=tsv_path,
        covariates="fd,age,sex",
        out_dir=out_nbs,
        rng_seed=42,
    )
    np.testing.assert_allclose(res_nbs_1["p_corr"], res_nbs_2["p_corr"])
    assert any(c["size"] >= 10 and c["p"] < 0.01 for c in res_nbs_1["components"])

    # Verify viewer discovery and privacy-safe report metadata whitelist.
    runs = discover_runs(tmp_path, "fc")
    assert len(runs) == 2
    bundle = load_run(out_nbs)
    pub_meta = public_report_metadata(bundle.report)
    assert pub_meta["covariates"] == "age, fd, sex"
    assert pub_meta["n_walking"] == 12
    assert pub_meta["n_control"] == 12
    assert pub_meta["df"] == 19
    assert "subjects" not in pub_meta
    assert "excluded_missing_covariates" not in pub_meta
    assert "SYNTHETIC_PRIVATE_TOKEN" not in json.dumps(bundle.report)

    # Confirm analytic p-value matches scipy survival function exactly.
    p_expected = 2.0 * stats.t.sf(np.abs(t_ref), df=df_ref)
    np.testing.assert_allclose(res_fdr["p_uncorr"], p_expected, rtol=1e-10, atol=1e-12)


def test_one_sample_fd_only_without_group_column(tmp_path: Path) -> None:
    """One-sample ses-02_minus_ses-01 with covariates='fd' works without a group column."""
    rng = np.random.default_rng(11)
    bids_dir = tmp_path / "bids"
    bids_dir.mkdir(parents=True)
    subjects = [f"sub-{901 + i}" for i in range(8)]
    pd.DataFrame({"participant_id": subjects}).to_csv(
        bids_dir / "participants.tsv", sep="\t", index=False
    )
    for sub in subjects:
        for ses in ("ses-01", "ses-02"):
            fdir = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / sub / ses / "func"
            fdir.mkdir(parents=True)
            pd.DataFrame({"framewise_displacement": rng.uniform(0.1, 0.3, size=10)}).to_csv(
                fdir / f"{sub}_{ses}_task-rest_motion.tsv", sep="\t", index=False
            )
    design = gcov.build_delta_ancova_design(
        subjects=subjects,
        groups=None,
        covariates="fd",
        bids_root=tmp_path,
        pipeline="fc",
        two_group=False,
    )
    assert design.design_columns == ["Intercept", "fd"]
    assert design.design_matrix.shape == (8, 2)
    assert design.residual_df == 6


def test_directional_nbs_and_valid_edge_bh_fdr() -> None:
    """Opposite-sign edges do not merge in NBS, and invalid edges are excluded from BH-FDR m."""
    rng = np.random.default_rng(101)
    n_sub, n_parcels = 16, 6
    ri, ci = gms.upper_tri_indices(n_parcels)
    n_edges = len(ri)
    diffs = rng.normal(0.0, 0.1, size=(n_sub, n_edges))
    # Edge (0,1) strong positive, edge (1,2) strong negative (must NOT merge into size-2 component).
    e01 = next(e for e, (r, c) in enumerate(zip(ri, ci)) if (r, c) == (0, 1))
    e12 = next(e for e, (r, c) in enumerate(zip(ri, ci)) if (r, c) == (1, 2))
    diffs[:, e01] += 2.0
    diffs[:, e12] -= 2.0
    nbs = gms.run_nbs(diffs, n_parcels, True, threshold=3.1, n_permutations=100, alpha=0.05, seed=42)
    sizes = [c["size"] for c in nbs["components"]]
    signs = {c["sign"] for c in nbs["components"]}
    assert signs == {"pos", "neg"}
    assert max(sizes) == 1  # separated by sign, not merged into 2

    # Inject a zero-variance edge (index 0) and confirm BH-FDR uses m = n_edges - 1.
    diffs_zv = rng.normal(0.0, 0.2, size=(n_sub, 4))
    diffs_zv[:, 0] = 0.0
    diffs_zv[:, 1] += 0.25
    res = gms.run_paired_t_fdr(diffs_zv, alpha=0.05)
    assert res["n_tested_edges"] == 3
    assert res["n_excluded_invalid_edges"] == 1
    assert res["p_corr"][0] == 1.0
    assert bool(res["rejected"][0]) is False
    # Verify exact match to BH-FDR computed on the 3 valid edges alone.
    from statsmodels.stats.multitest import fdrcorrection

    _, expected_q = fdrcorrection(res["p_uncorr"][1:], alpha=0.05)
    np.testing.assert_allclose(res["p_corr"][1:], expected_q, rtol=1e-12, atol=1e-12)


def test_glm_excludes_constant_nonzero_and_exact_nuisance_edges() -> None:
    """Direct-residual QR solver rejects constant=3.7, pure-group/offset, and exact-nuisance edges."""
    rng = np.random.default_rng(314)
    n_walk, n_ctrl = 6, 6
    n_obs = n_walk + n_ctrl
    walk = np.array([1.0] * n_walk + [0.0] * n_ctrl)
    ctrl = 1.0 - walk
    age = rng.normal(0.0, 5.0, size=n_obs)
    age -= age.mean()
    fd = rng.normal(0.0, 0.05, size=n_obs)
    fd -= fd.mean()
    sex = np.array([0.5, -0.5] * 6)
    sex -= sex.mean()
    X_two = np.column_stack([walk, ctrl, age, fd, sex])
    c_two = np.array([1.0, -1.0, 0.0, 0.0, 0.0])
    X_one = np.column_stack([np.ones(n_obs), age, fd, sex])
    c_one = np.array([1.0, 0.0, 0.0, 0.0])

    col_const = np.full(n_obs, 3.7)
    col_nuis = 2.0 * age + 3.0 * fd + 0.5
    col_grp_perfect = 1e6 + np.where(walk > 0.5, 1.0, -1.0)
    col_good = 0.3 * walk + rng.normal(0.0, 0.2, size=n_obs)
    Y = np.column_stack([col_const, col_nuis, col_grp_perfect, col_good])

    r_two = gms.run_paired_t_fdr(Y, design_mat=X_two, contrast_vec=c_two, is_two_group=True, n_permutations=20, seed=42)
    assert r_two["n_tested_edges"] == 1
    assert r_two["n_excluded_invalid_edges"] == 3
    np.testing.assert_allclose(r_two["t"][:3], 0.0)
    np.testing.assert_allclose(r_two["p_uncorr"][:3], 1.0)
    assert np.isfinite(r_two["t"][3]) and r_two["t"][3] != 0.0

    r_one = gms.run_paired_t_fdr(Y, design_mat=X_one, contrast_vec=c_one, is_two_group=False, n_permutations=20, seed=42)
    assert bool(r_one["t"][0] == 0.0 and r_one["p_uncorr"][0] == 1.0)
    assert bool(r_one["t"][1] == 0.0 and r_one["p_uncorr"][1] == 1.0)
    assert r_one["n_tested_edges"] == 2
    assert r_one["n_excluded_invalid_edges"] == 2
