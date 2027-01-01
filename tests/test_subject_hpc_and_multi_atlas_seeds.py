"""Hermetic tests for Subject/Group HPC readiness and multi-atlas seed/network support.

Uses ONLY synthetic subject IDs (sub-901+), temporary directories, stub SLURM
binaries, and real local rsync. Zero git history, zero HPC, zero real data.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import compute_network_connectivity_xcpd as net_mod  # noqa: E402
import compute_seed_connectivity_xcpd as seed_mod  # noqa: E402
import hpc_submit_group_level as hpc_grp  # noqa: E402
import hpc_submit_subject_level as hpc_sub  # noqa: E402
import stage_project_volumetric_atlases as stager  # noqa: E402
from neuconn_app.utils.connectivity_download import (  # noqa: E402
    _seed_dir_name,
    download_network_results,
)
from neuconn_app.utils.connectivity_workflow import ConnectivityWorkflowManager  # noqa: E402
from neuconn_app.utils.hpc import HPCConfig  # noqa: E402
from neuconn_app.utils.seed_catalog import SeedCatalog  # noqa: E402
from neuconn_app.utils.seed_viz import cli_token_to_seed_dir_name  # noqa: E402


def _make_ras_and_las_affines(shape: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray]:
    ras = np.diag([2.0, 2.0, 2.0, 1.0])
    ras[:3, 3] = [-4.0, -4.0, -4.0]
    las = ras.copy()
    las[0, 0] = -2.0
    las[0, 3] = ras[0, 3] + 2.0 * (shape[0] - 1)
    return ras, las


def test_slash_safe_seed_output_id_consistent_across_modules() -> None:
    token = "atlas-BN_Atlas_246:A9/46d_L"
    parsed = seed_mod._parse_seed_spec(token)
    assert seed_mod._seed_output_id(parsed) == "atlas-BN_Atlas_246_parcel-A9_46d_L"
    assert cli_token_to_seed_dir_name(token) == "atlas-BN_Atlas_246_parcel-A9_46d_L"
    assert _seed_dir_name(token) == "atlas-BN_Atlas_246_parcel-A9_46d_L"
    # Unchanged for ordinary labels without slashes.
    plain = "atlas-4S256Parcels:LH_Hippocampus"
    assert seed_mod._seed_output_id(seed_mod._parse_seed_spec(plain)) == "atlas-4S256Parcels_parcel-LH_Hippocampus"
    assert cli_token_to_seed_dir_name(plain) == "atlas-4S256Parcels_parcel-LH_Hippocampus"
    assert _seed_dir_name(plain) == "atlas-4S256Parcels_parcel-LH_Hippocampus"


def test_stage_project_volumetric_atlases_offline(tmp_path: Path) -> None:
    shape = (6, 6, 6)
    ras, las = _make_ras_and_las_affines(shape)
    vol = np.zeros(shape, dtype=np.int16)
    vol[1, 1, 1] = 1
    vol[2, 2, 2] = 2
    vol[3, 3, 3] = 3
    src_442 = tmp_path / "src442.nii.gz"
    lbl_442 = tmp_path / "src442_labels.txt"
    nib.save(nib.Nifti1Image(vol, ras), str(src_442))
    lbl_442.write_text("1\taHIP-rh\n2\tLH_Vis_1\n3\tCerebellar_Region1\n", encoding="utf-8")

    src_19 = tmp_path / "src19.nii.gz"
    lbl_19 = tmp_path / "src19_labels.txt"
    nib.save(nib.Nifti1Image(vol, las), str(src_19))
    lbl_19.write_text("1\tCtx-Vis\n2\tSub-Default\n3\tCb-Motor\n", encoding="utf-8")

    mask = tmp_path / "mask.nii.gz"
    nib.save(nib.Nifti1Image(np.ones(shape, dtype=np.uint8), las), str(mask))

    rc = stager.main(
        [
            "--project-root", str(tmp_path),
            "--mask", str(mask),
            "--longevity442-nifti", str(src_442),
            "--longevity442-labels", str(lbl_442),
            "--difumo19-nifti", str(src_19),
            "--difumo19-labels", str(lbl_19),
            "--skip-shape-check",
        ]
    )
    assert rc == 0
    df442 = pd.read_csv(tmp_path / "atlases/longevity_442/LongevitySchaefer400TianCer_labels.tsv", sep="\t")
    assert list(df442["network"]) == ["Subcortex_aHIP", "Vis", "Cerebellar"]
    df19 = pd.read_csv(tmp_path / "atlases/difumo19/DiFuMo19_labels.tsv", sep="\t")
    assert list(df19["network"]) == ["Ctx", "Sub", "Cb"]
    val = json.loads((tmp_path / "atlases/longevity_442/validation.json").read_text(encoding="utf-8"))
    assert val["mask_overlap_fraction"] == 1.0
    assert val["qform_code"] == 4 and val["sform_code"] == 4


def test_name_column_network_extraction_and_volumetric_seed_catalog(tmp_path: Path) -> None:
    shape = (4, 4, 4)
    n_t = 24
    ras, las = _make_ras_and_las_affines(shape)
    rng = np.random.default_rng(7)

    # Synthetic BN_Atlas_246-style atlas using 'name' column and slash parcel label, stored LAS.
    atlas_dir = tmp_path / "atlases" / "bn_synth"
    atlas_dir.mkdir(parents=True)
    dseg_ras = np.zeros(shape, dtype=np.int16)
    dseg_ras[0:2, 0:2, 0:2] = 1
    dseg_ras[2:4, 0:2, 0:2] = 2
    dseg_las = np.flip(dseg_ras, axis=0)
    dseg_path = atlas_dir / "BN_Atlas_246_MNI152NLin6Asym_2mm.nii.gz"
    nib.save(nib.Nifti1Image(dseg_las, las), str(dseg_path))
    labels_tsv = atlas_dir / "BN_Atlas_246_labels.tsv"
    labels_tsv.write_text(
        "index\tname\tyeo_7network\n"
        "1\tA9/46d_L\tFrontoparietal\n"
        "2\tA4ll_R\tSomatomotor\n",
        encoding="utf-8",
    )
    mask_path = tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    nib.save(nib.Nifti1Image(np.ones(shape, dtype=np.uint8), las), str(mask_path))

    # Create synthetic XCP-D session with unsmoothed denoised_bold, smoothed denoisedSmoothed_bold, and TSV.
    func_dir = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / "sub-901" / "ses-01" / "func"
    func_dir.mkdir(parents=True)
    sig1 = np.sin(np.linspace(0, 6.0, n_t))
    sig2 = np.cos(np.linspace(0, 6.0, n_t))
    bold_unsm = rng.normal(0.0, 0.05, size=(*shape, n_t)).astype(np.float32)
    bold_unsm[0:2, 0:2, 0:2, :] += sig1
    bold_unsm[2:4, 0:2, 0:2, :] += sig2
    unsm_path = func_dir / "sub-901_ses-01_task-rest_space-MNI152NLin6Asym_res-2_desc-denoised_bold.nii.gz"
    nib.save(nib.Nifti1Image(bold_unsm, ras), str(unsm_path))
    # Distinct smoothed BOLD so we can verify seed extraction uses unsmoothed denoised_bold.
    bold_sm = rng.normal(0.0, 1.0, size=(*shape, n_t)).astype(np.float32)
    sm_path = func_dir / "sub-901_ses-01_task-rest_space-MNI152NLin6Asym_res-2_desc-denoisedSmoothed_bold.nii.gz"
    nib.save(nib.Nifti1Image(bold_sm, ras), str(sm_path))
    # One XCP-D mean timeseries TSV so seed-to-parcel runs cleanly too.
    tsv_path = func_dir / "sub-901_ses-01_task-rest_space-MNI152NLin6Asym_atlas-4S256Parcels_stat-mean_timeseries.tsv"
    pd.DataFrame({"LH_Vis_1": sig1, "RH_Vis_1": sig2}).to_csv(tsv_path, sep="\t", index=False)

    # 1. Network extraction accepts 'name' column + lossless LAS->RAS reorientation.
    ts, labels, meta = net_mod.extract_parcel_timeseries_from_bold(
        unsm_path, dseg_path, labels_tsv, brain_mask_path=mask_path
    )
    assert labels == ["A9/46d_L", "A4ll_R"]
    assert ts.shape == (n_t, 2)
    assert meta["atlas_reoriented_to_bold"] is True
    assert np.corrcoef(ts[:, 0], sig1)[0, 1] > 0.99

    # 2. SeedCatalog surfaces both XCP-D TSV atlas and volumetric atlas with networks.
    cat = SeedCatalog(tmp_path, xcpd_pipeline="fc")
    assert set(cat.list_atlases()) == {"4S256Parcels", "BN_Atlas_246"}
    assert cat.list_networks("BN_Atlas_246") == ["Frontoparietal", "Somatomotor"]
    bn_seed = cat.get_seed("atlas-BN_Atlas_246_parcel-A9_46d_L")
    assert bn_seed.parcel_label == "A9/46d_L"

    # 3. compute_seed_connectivity_xcpd handles volumetric slash parcel cleanly without nested dirs.
    out_root = tmp_path / "derivatives" / "connectivity"
    seed_mod.run(
        bids_root=tmp_path,
        subject="sub-901",
        session="ses-01",
        pipeline="fc",
        seed_specs=["atlas-BN_Atlas_246:A9/46d_L"],
        measures=["pearson"],
        bold_variant="denoisedSmoothed",
        out_root=out_root,
        tr=0.8,
    )
    expected_dir = out_root / "fc" / "sub-901" / "ses-01" / "seed" / "atlas-BN_Atlas_246_parcel-A9_46d_L"
    assert expected_dir.is_dir()
    assert list(expected_dir.glob("*_seed-to-voxel_zmap.nii.gz"))
    s2p = list(expected_dir.glob("*_seed-to-parcel.tsv"))
    assert len(s2p) == 1
    df_s2p = pd.read_csv(s2p[0], sep="\t")
    # Unsmoothed seed correlated against sig1 TSV column must be > 0.99 (not ~0 from smoothed noise!).
    assert float(df_s2p["LH_Vis_1"].iloc[0]) > 0.99
    meta_files = list(expected_dir.glob("*_meta.json"))
    assert len(meta_files) == 1
    meta_json = json.loads(meta_files[0].read_text(encoding="utf-8"))
    prov = meta_json["seed_extraction_provenance"]
    assert prov["n_valid_parcel_voxels"] > 0
    assert prov["denoised_bold_path"].endswith("desc-denoised_bold.nii.gz")
    assert prov["seed_mask_source"] == "project_dilated_mni"


def test_rendered_slurm_scripts_syntax_and_directives(tmp_path: Path) -> None:
    sub_script = hpc_sub.generate_xcpd_subject_script(
        analysis="seed",
        pipeline="fc",
        measures="pearson",
        seeds=["atlas-BN_Atlas_246:A9/46d_L"],
        atlases=None,
        bids_root="/remote/project",
        out_root="derivatives/connectivity",
        session_pairs=[("sub-901", "ses-01")],
        partition="shared_cpu",
        account="test_acct",
        bold_variant="denoised",
    )
    assert "#SBATCH --account=test_acct" in sub_script
    assert "#SBATCH --partition=shared_cpu" in sub_script
    assert "umask 002" in sub_script
    assert "source /etc/profile" in sub_script
    assert "conda activate connectivity" in sub_script
    assert "--bold denoised" in sub_script
    p_sub = tmp_path / "sub.sh"
    p_sub.write_text(sub_script, encoding="utf-8")
    subprocess.run(["bash", "-n", str(p_sub)], check=True)

    grp_script = hpc_grp.generate_xcpd_group_script(
        kind="matrix",
        bids_root="/remote/project",
        pipeline="fc",
        measure="pearson",
        contrast="walking_minus_control_delta",
        method="nbs",
        group_csv="/remote/project/bids/participants.tsv",
        out="derivatives/connectivity/fc/group/network/atlas-Shen268/measure-pearson/walking_minus_control_delta_cov-age-fd-sex/nbs/",
        matrix_kind="network",
        atlas="Shen268",
        account="test_acct",
        partition="shared_cpu",
        covariates="age,fd,sex",
        participants_tsv="/remote/project/bids/participants.tsv",
    )
    assert "#SBATCH --account=test_acct" in grp_script
    assert "#SBATCH --chdir=/remote/project" in grp_script
    assert "module load fsl/6.0.7" in grp_script
    assert "umask 002" in grp_script
    p_grp = tmp_path / "grp.sh"
    p_grp.write_text(grp_script, encoding="utf-8")
    subprocess.run(["bash", "-n", str(p_grp)], check=True)

    # Workflow manager forwards --account and --bold.
    mgr = ConnectivityWorkflowManager(
        {"hpc": {"remote_paths": {"base": "/remote/project"}, "host": "example.invalid", "user": "alice"}}
    )
    cmd = mgr.build_subject_level_command(
        "seed_connectivity",
        {"pipeline": "fc", "seeds": ["atlas-4S256Parcels:LH_Hippocampus"], "account": "test_acct", "bold_variant": "denoised"},
        ["sub-901"],
    )
    assert "--account test_acct" in cmd
    assert "--bold denoised" in cmd


def test_network_submit_page_uses_remote_base_and_real_rsync_download(tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    # Seed local XCP-D discovery so atlas discovery populates cleanly.
    func = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / "sub-901" / "ses-01" / "func"
    func.mkdir(parents=True)
    (func / "sub-901_ses-01_task-rest_space-MNI152NLin6Asym_atlas-4S256Parcels_stat-mean_timeseries.tsv").write_text(
        "P1\tP2\n0.1\t0.2\n", encoding="utf-8"
    )

    page_path = REPO_ROOT / "neuconn_app" / "pages_connectivity_submit" / "03_submit_network_connectivity.py"
    at = AppTest.from_file(str(page_path), default_timeout=30)
    at.session_state["config"] = {
        "project_root": str(tmp_path),
        "paths": {"project_root": str(tmp_path), "bids_dir": str(tmp_path / "bids")},
        "hpc": {
            "host": "example.invalid",
            "user": "alice",
            "port": 2222,
            "remote_paths": {"base": "/remote/proj"},
            "slurm": {"account": "test_acct", "partition": "shared_cpu"},
        },
    }
    at.run()
    assert not at.exception
    at.button(key="submit_network_preview_btn").click().run()
    assert not at.exception
    preview = at.session_state["submit_network_last_command"]
    assert "/remote/proj/script/hpc_submit_subject_level.py" in preview
    assert "--bids-root /remote/proj" in preview
    assert "--account test_acct" in preview
    assert "--partition shared_cpu" in preview
    assert str(tmp_path) not in preview

    # Real local rsync test for download_network_results.
    remote_root = tmp_path / "remote_conn"
    local_root = tmp_path / "local_proj"
    rel_file = Path("sub-901/ses-01/network/atlas-4S256Parcels/sub-901_ses-01_atlas-4S256Parcels_measure-pearson_relmat-z.tsv")
    (remote_root / rel_file).parent.mkdir(parents=True)
    (remote_root / rel_file).write_text("idx\tP1\nP1\t1.0\n", encoding="utf-8")
    # Unrelated atlas must NOT be pulled.
    other_file = Path("sub-901/ses-01/network/atlas-Other/sub-901_ses-01_atlas-Other_measure-pearson_relmat-z.tsv")
    (remote_root / other_file).parent.mkdir(parents=True)
    (remote_root / other_file).write_text("idx\tP1\nP1\t1.0\n", encoding="utf-8")

    cfg = HPCConfig(host="example.invalid", user="alice", port=22, remote_base="/remote/proj")
    res = download_network_results(
        submission_id="subm-1",
        pipeline="fc",
        atlases=["4S256Parcels"],
        subjects=["sub-901"],
        hpc_config=cfg,
        local_bids_root=local_root,
        remote_src_override=remote_root,
    )
    assert res == {"sub-901": True}
    assert (local_root / "derivatives" / "connectivity" / "fc" / rel_file).is_file()
    assert not (local_root / "derivatives" / "connectivity" / "fc" / other_file).exists()


def test_volumetric_seed_fails_closed_on_missing_denoised_bold_and_zero_voxels(tmp_path: Path) -> None:
    shape = (4, 4, 4)
    n_t = 12
    ras, _ = _make_ras_and_las_affines(shape)
    atlas_dir = tmp_path / "atlases" / "zero_synth"
    atlas_dir.mkdir(parents=True)
    dseg = np.zeros(shape, dtype=np.int16)
    dseg[1, 1, 1] = 1
    nib.save(nib.Nifti1Image(dseg, ras), str(atlas_dir / "ZeroSynth_MNI152NLin6Asym_2mm.nii.gz"))
    (atlas_dir / "ZeroSynth_labels.tsv").write_text("index\tlabel\n1\tROI_One\n", encoding="utf-8")
    mask_path = tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    nib.save(nib.Nifti1Image(np.ones(shape, dtype=np.uint8), ras), str(mask_path))

    func_dir = tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc" / "sub-902" / "ses-01" / "func"
    func_dir.mkdir(parents=True)
    sm_path = func_dir / "sub-902_ses-01_task-rest_space-MNI152NLin6Asym_res-2_desc-denoisedSmoothed_bold.nii.gz"
    sm_data = np.ones((*shape, n_t), dtype=np.float32)
    sm_img = nib.Nifti1Image(sm_data, ras)
    nib.save(sm_img, str(sm_path))

    out_missing = seed_mod.XcpdOutputs(
        subject="sub-902",
        session="ses-01",
        pipeline="fc",
        func_dir=func_dir,
        figures_dir=func_dir,
        alff_map=None,
        reho_map=None,
        motion_tsv=None,
        outliers_tsv=None,
        design_tsv=None,
        denoised_bold=None,
        denoised_smoothed_bold=sm_path,
    )
    with pytest.raises(FileNotFoundError, match="refusing to fall back to smoothed BOLD"):
        seed_mod._extract_volumetric_parcel_timeseries(
            "ZeroSynth", "ROI_One", tmp_path, out_missing, sm_data, sm_img
        )

    # Constant denoised_bold yields 0 non-constant voxels -> fail closed with ValueError.
    unsm_path = func_dir / "sub-902_ses-01_task-rest_space-MNI152NLin6Asym_res-2_desc-denoised_bold.nii.gz"
    nib.save(nib.Nifti1Image(np.full((*shape, n_t), 5.0, dtype=np.float32), ras), str(unsm_path))
    out_const = seed_mod.XcpdOutputs(
        subject="sub-902",
        session="ses-01",
        pipeline="fc",
        func_dir=func_dir,
        figures_dir=func_dir,
        alff_map=None,
        reho_map=None,
        motion_tsv=None,
        outliers_tsv=None,
        design_tsv=None,
        denoised_bold=unsm_path,
        denoised_smoothed_bold=sm_path,
    )
    with pytest.raises(ValueError, match="0 finite non-constant"):
        seed_mod._extract_volumetric_parcel_timeseries(
            "ZeroSynth", "ROI_One", tmp_path, out_const, None, None
        )


def test_group_mixed_script_and_workflow_command_forward_account(tmp_path: Path) -> None:
    mixed_script = hpc_grp.generate_mixed_design_script(
        bids_root="/remote/project",
        seed="atlas-4S256Parcels_parcel-LH_Hippocampus",
        pipeline="fc",
        measure="pearson",
        n_perms=500,
        correction="tfce",
        canonical_csv="/remote/project/group.csv",
        partition="shared_cpu",
        account="test_acct",
        is_delta=True,
        covariates="age,fd,sex",
        participants_tsv="/remote/project/bids/participants.tsv",
    )
    assert "#SBATCH --account=test_acct" in mixed_script
    assert "#SBATCH --partition=shared_cpu" in mixed_script
    assert "umask 002" in mixed_script
    p_mixed = tmp_path / "mixed.sh"
    p_mixed.write_text(mixed_script, encoding="utf-8")
    subprocess.run(["bash", "-n", str(p_mixed)], check=True)

    mgr = ConnectivityWorkflowManager(
        {"hpc": {"remote_paths": {"base": "/remote/project"}, "host": "example.invalid", "user": "alice"}}
    )
    grp_cmd = mgr.build_group_level_command(
        {
            "bids_root": "/remote/project",
            "pipeline": "fc",
            "measure": "pearson",
            "account": "test_acct",
            "partition": "shared_cpu",
        }
    )
    assert "--account test_acct" in grp_cmd


def test_slurm_and_download_injection_and_empty_guards(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="account"):
        hpc_sub.generate_xcpd_subject_script(
            analysis="network",
            pipeline="fc",
            measures="pearson",
            seeds=None,
            atlases=["4S256Parcels"],
            bids_root="/remote/project",
            out_root="derivatives/connectivity",
            session_pairs=[("sub-901", "ses-01")],
            account="bad\n#SBATCH --mail-user=x",
        )
    with pytest.raises(ValueError, match="partition"):
        hpc_grp.generate_xcpd_group_script(
            kind="matrix",
            bids_root="/remote/project",
            pipeline="fc",
            measure="pearson",
            contrast="walking_minus_control_delta",
            method="nbs",
            group_csv="/remote/project/bids/participants.tsv",
            out="derivatives/out",
            partition="shared_cpu;id",
        )
    with pytest.raises(ValueError, match="newlines"):
        hpc_grp.generate_mixed_design_script(
            bids_root="/remote/project\nrm -rf /",
            seed="s1",
            pipeline="fc",
            measure="pearson",
            n_perms=10,
            correction="tfce",
            canonical_csv="/remote/project/group.csv",
        )

    cfg = HPCConfig(host="example.invalid", user="alice", port=22, remote_base="/remote/proj")
    with pytest.raises(ValueError, match="non-empty"):
        download_network_results(
            submission_id="subm-1",
            pipeline="fc",
            atlases=[],
            subjects=["sub-901"],
            hpc_config=cfg,
            local_bids_root=tmp_path,
            remote_src_override=tmp_path,
        )
    with pytest.raises(ValueError, match="Unsafe atlas"):
        download_network_results(
            submission_id="subm-1",
            pipeline="fc",
            atlases=["4S256*"],
            subjects=["sub-901"],
            hpc_config=cfg,
            local_bids_root=tmp_path,
            remote_src_override=tmp_path,
        )
    with pytest.raises(ValueError, match="remote_base"):
        download_network_results(
            submission_id="subm-1",
            pipeline="fc",
            atlases=["4S256Parcels"],
            subjects=["sub-901"],
            hpc_config=HPCConfig(host="example.invalid", user="alice", port=22, remote_base=""),
            local_bids_root=tmp_path,
        )


def test_network_submit_atlas_dir_validation_and_seed_chgrp_quoting() -> None:
    import importlib.util
    from unittest.mock import MagicMock, patch

    net_path = REPO_ROOT / "neuconn_app" / "pages_connectivity_submit" / "03_submit_network_connectivity.py"
    spec = importlib.util.spec_from_file_location("net_submit_mod", net_path)
    assert spec and spec.loader
    net_page = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(net_page)
    assert net_page._validate_atlas_dir("atlas-4S256Parcels") == "atlas-4S256Parcels"
    for bad in ("atlas-foo*", "atlas-../x", "4S256Parcels", "atlas-a b", "atlas-a;id"):
        with pytest.raises(ValueError):
            net_page._validate_atlas_dir(bad)

    seed_path = REPO_ROOT / "neuconn_app" / "pages_connectivity_submit" / "02_submit_seed_connectivity.py"
    spec2 = importlib.util.spec_from_file_location("seed_submit_mod", seed_path)
    assert spec2 and spec2.loader
    seed_page = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(seed_page)

    executed: list[str] = []
    mock_conn = MagicMock()
    mock_conn.execute.side_effect = lambda cmd, **kw: (executed.append(cmd) or ("", "", 0))
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for _name, local_rel, _remote_rel in seed_page.STATIC_FILE_MANIFEST:
            p = root / local_rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok", encoding="utf-8")
        cfg = {
            "hpc": {
                "host": "example.invalid",
                "user": "alice",
                "port": 2222,
                "remote_paths": {"base": "/remote/proj dir"},
                "slurm": {"account": "test_acct", "file_group": "grp_ok"},
            }
        }
        with patch("utils.hpc.HPCConnection", return_value=mock_conn):
            res = seed_page._upload_static_files_to_hpc(str(root), cfg)
        assert all(r.status == "ok" for r in res)
        assert executed and all("'/remote/proj dir/" in cmd for cmd in executed)
        assert all("chgrp -R grp_ok " in cmd for cmd in executed)


def test_rendered_slurm_bootstrap_survives_unbound_profile_and_enforces_strict_mode_after(
    tmp_path: Path,
) -> None:
    import os

    stub_profile = tmp_path / "stub_profile.sh"
    stub_profile.write_text('echo "${UNBOUND_PROFILE_VAR}" >/dev/null\n', encoding="utf-8")

    fake_home = tmp_path / "home"
    fsl_conf = fake_home / "fsl" / "etc" / "fslconf"
    fsl_conf.mkdir(parents=True)
    (fsl_conf / "fsl.sh").write_text('echo "${UNBOUND_FSL_VAR}" >/dev/null\n', encoding="utf-8")

    scripts = {
        "subject": hpc_sub.generate_xcpd_subject_script(
            analysis="network",
            pipeline="fc",
            measures="pearson",
            seeds=None,
            atlases=["DiFuMo19"],
            bids_root="/remote/project",
            out_root="derivatives/connectivity",
            session_pairs=[("sub-901", "ses-01")],
            partition="shared_cpu",
            account="test_acct",
        ),
        "group": hpc_grp.generate_xcpd_group_script(
            kind="matrix",
            bids_root="/remote/project",
            pipeline="fc",
            measure="pearson",
            contrast="walking_minus_control_delta",
            method="nbs",
            group_csv="/remote/project/bids/participants.tsv",
            out="derivatives/out",
            partition="shared_cpu",
            account="test_acct",
        ),
        "mixed": hpc_grp.generate_mixed_design_script(
            bids_root="/remote/project",
            seed="s1",
            pipeline="fc",
            measure="pearson",
            n_perms=10,
            correction="tfce",
            canonical_csv="/remote/project/group.csv",
            partition="shared_cpu",
            account="test_acct",
        ),
    }

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(fake_home),
    }
    for name, body in scripts.items():
        marker = "set -euo pipefail"
        assert marker in body, f"{name} script missing {marker!r}"
        prefix = body.split(marker, 1)[0] + marker + "\n"
        prefix = prefix.replace("/etc/profile", str(stub_profile))
        p_ok = tmp_path / f"{name}_boot.sh"
        p_ok.write_text(prefix + "echo BOOT_OK\n", encoding="utf-8")
        res_ok = subprocess.run(["bash", str(p_ok)], env=env, capture_output=True, text=True)
        assert res_ok.returncode == 0, f"{name} bootstrap failed: {res_ok.stderr}"
        assert "BOOT_OK" in res_ok.stdout

        p_strict = tmp_path / f"{name}_strict.sh"
        p_strict.write_text(prefix + ': "$MUST_FAIL_UNBOUND_AFTER_BOOTSTRAP"\n', encoding="utf-8")
        res_strict = subprocess.run(["bash", str(p_strict)], env=env, capture_output=True, text=True)
        assert res_strict.returncode != 0, f"{name} did not enforce set -u after bootstrap!"

    # Explicit conda_env must still fail closed if activation fails under set +eu.
    for name, body in {
        "subject": hpc_sub.generate_xcpd_subject_script(
            analysis="network",
            pipeline="fc",
            measures="pearson",
            seeds=None,
            atlases=["DiFuMo19"],
            bids_root="/remote/project",
            out_root="derivatives/connectivity",
            session_pairs=[("sub-901", "ses-01")],
            conda_env="missing_env",
        ),
        "group": hpc_grp.generate_xcpd_group_script(
            kind="matrix",
            bids_root="/remote/project",
            pipeline="fc",
            measure="pearson",
            contrast="walking_minus_control_delta",
            method="nbs",
            group_csv="/remote/project/bids/participants.tsv",
            out="derivatives/out",
            conda_env="missing_env",
        ),
        "mixed": hpc_grp.generate_mixed_design_script(
            bids_root="/remote/project",
            seed="s1",
            pipeline="fc",
            measure="pearson",
            n_perms=10,
            correction="tfce",
            canonical_csv="/remote/project/group.csv",
            conda_env="missing_env",
        ),
    }.items():
        prefix = (body.split("set -euo pipefail", 1)[0] + "set -euo pipefail\n").replace(
            "/etc/profile", str(stub_profile)
        )
        p_miss = tmp_path / f"{name}_missing_env.sh"
        p_miss.write_text(prefix + "echo SHOULD_NOT_REACH\n", encoding="utf-8")
        res_miss = subprocess.run(["bash", str(p_miss)], env=env, capture_output=True, text=True)
        assert res_miss.returncode != 0, f"{name} did not fail closed for missing explicit conda_env!"
        assert "SHOULD_NOT_REACH" not in res_miss.stdout


def test_refresh_status_aggregates_all_slurm_array_tasks(tmp_path: Path) -> None:
    from neuconn_app.utils.connectivity_workflow import (
        ConnectivitySubmission,
        ConnectivityWorkflowState,
    )

    class _StubConn:
        def __init__(self, responses: list[tuple[str, str, int]]) -> None:
            self._responses = list(responses)
            self.commands: list[str] = []

        def execute(self, command: str, timeout: int = 30) -> tuple[str, str, int]:
            self.commands.append(command)
            return self._responses.pop(0)

    def _run(responses: list[tuple[str, str, int]]) -> tuple[str, list[str]]:
        conn = _StubConn(responses)
        mgr = ConnectivityWorkflowManager(
            {
                "paths": {"project_root": str(tmp_path), "bids_dir": str(tmp_path / "bids")},
                "hpc": {"remote_paths": {"base": "/remote/proj"}, "host": "example.invalid", "user": "alice"},
            },
            connection=conn,
        )
        st = ConnectivityWorkflowState()
        st.add(
            ConnectivitySubmission(
                submission_id="subm-arr",
                analysis_type="network_connectivity",
                status="submitted",
                submitted_at="2027-01-01T00:00:00",
                job_id="62609",
                subjects=["sub-901"],
                options={"pipeline": "fc", "atlases": ["DiFuMo19"]},
                output_dir=None,
                execution_mode="hpc",
            )
        )
        mgr.save_state(st)
        return mgr.refresh_status("subm-arr"), conn.commands

    status, cmds = _run([("COMPLETED\nRUNNING\nPENDING\n", "", 0)])
    assert status == "running"
    assert cmds[0] == "sacct -j 62609 -X --noheader --format=State --parsable2"
    assert "head -n 1" not in cmds[0]

    assert _run([("COMPLETED\nPENDING\n", "", 0)])[0] == "running"
    assert _run([("PENDING\nPENDING\n", "", 0)])[0] == "submitted"
    assert _run([("COMPLETED\nFAILED\nCOMPLETED\n", "", 0)])[0] == "failed"
    assert _run([("COMPLETED\nCANCELLED by 1002\n", "", 0)])[0] == "cancelled"
    assert _run([("COMPLETED\nCOMPLETED\nCOMPLETED\n", "", 0)])[0] == "completed"

    fb_status, fb_cmds = _run([("", "sacct unavailable", 1), ("PENDING\nRUNNING\n", "", 0)])
    assert fb_status == "running"
    assert fb_cmds[1] == "squeue -h -j 62609 -o %T"
    assert "head -n 1" not in fb_cmds[1]
