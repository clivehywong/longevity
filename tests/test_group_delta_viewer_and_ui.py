"""Tests for Delta/ANCOVA viewer discovery and HPC wrapper --kind delta forwarding."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import hpc_submit_group_level as hpc_grp  # noqa: E402
from neuconn_app.utils.connectivity_workflow import ConnectivityWorkflowManager  # noqa: E402


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_group_viewer_discovers_delta_cov_and_2x2(tmp_path: Path) -> None:
    viewer = _load_module(
        REPO_ROOT / "neuconn_app" / "pages_connectivity" / "03_Group_Seed_Connectivity.py",
        "group_seed_viewer_under_test",
    )
    seed_dir = "atlas-4S256Parcels_parcel-LH_Hippocampus"
    meas_dir = (
        tmp_path / "derivatives" / "connectivity" / "fc" / "group" / "seed" / seed_dir / "measure-pearson"
    )
    for model_name, prefix in [("2x2_mixed", "randomise"), ("delta_cov-age-fd-sex", "delta")]:
        rdir = meas_dir / model_name / "randomise_outputs"
        rdir.mkdir(parents=True)
        for k in (1, 2):
            nib.save(nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.float32), np.eye(4)), str(rdir / f"{prefix}_tstat{k}.nii.gz"))
            nib.save(nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.float32), np.eye(4)), str(rdir / f"{prefix}_tfce_corrp_tstat{k}.nii.gz"))
    (meas_dir / "delta_cov-age-fd-sex" / "metadata.json").write_text(
        json.dumps({"covariates": ["age", "fd", "sex"], "n_walking": 20, "n_control": 20, "residual_df": 35})
    )

    df = viewer._scan_group_results.__wrapped__(str(tmp_path), "fc", 0)
    assert set(df["model_dir"]) == {"2x2_mixed", "delta_cov-age-fd-sex"}
    assert viewer._list_contrasts(
        tmp_path, "fc", seed_dir, "pearson", "randomise", model_dir="delta_cov-age-fd-sex"
    ) == [1, 2]


def test_hpc_group_wrapper_supports_delta_and_covariates(tmp_path: Path) -> None:
    assert "delta" in hpc_grp.KIND_CHOICES
    script = hpc_grp.generate_mixed_design_script(
        bids_root="/remote/project",
        seed="atlas-4S256Parcels:LH_Hippocampus",
        pipeline="fc",
        measure="pearson",
        n_perms=5000,
        correction="TFCE",
        canonical_csv="/remote/project/bids/participants.tsv",
        is_delta=True,
        covariates="age,fd,sex",
        participants_tsv="/remote/project/bids/participants.tsv",
    )
    assert "group_delta_stats.py" in script
    assert "--covariates age,fd,sex" in script
    assert "--participants-tsv /remote/project/bids/participants.tsv" in script

    mat_cmd = hpc_grp.build_xcpd_group_command(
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
        covariates="age,fd,sex",
        participants_tsv="/remote/project/bids/participants.tsv",
    )
    assert "--covariates age,fd,sex" in mat_cmd
    assert "--participants-tsv /remote/project/bids/participants.tsv" in mat_cmd

    mgr = ConnectivityWorkflowManager(
        {"hpc": {"remote_paths": {"base": "/remote/project"}, "host": "example.invalid", "user": "alice"}}
    )
    cmd = mgr.build_group_level_command(
        {
            "kind": "delta",
            "bids_root": "/remote/project",
            "seed": "atlas-4S256Parcels:LH_Hippocampus",
            "pipeline": "fc",
            "measure": "pearson",
            "covariates": "age,fd,sex",
            "participants_tsv": "/remote/project/bids/participants.tsv",
        }
    )
    assert "--kind delta" in cmd
    assert "--covariates age,fd,sex" in cmd
    assert "--participants-tsv /remote/project/bids/participants.tsv" in cmd

    # Verify build_xcpd_group_command rejects 'delta'/'mixed_design' and voxel+covariates.
    import pytest
    for bad_kind in ("delta", "mixed_design"):
        with pytest.raises(ValueError, match="build_xcpd_group_command"):
            hpc_grp.build_xcpd_group_command(
                kind=bad_kind, bids_root="/r", pipeline="fc", measure="pearson",
                contrast="c", method="nbs", group_csv="/g", out="/o",
            )
    with pytest.raises(ValueError, match="does not support --covariates"):
        hpc_grp.build_xcpd_group_command(
            kind="voxel", bids_root="/r", pipeline="fc", measure="alff",
            contrast="c", method="tfce", group_csv="/g", out="/o", covariates="age",
        )
    with pytest.raises(ValueError, match="exactly one of seed or stat_map"):
        hpc_grp.generate_mixed_design_script(
            bids_root="/r", seed="", pipeline="fc", measure="pearson",
            n_perms=100, correction="TFCE", canonical_csv="/g", is_delta=True,
        )


def test_delta_local_validate_enables_submit_with_partial_participants_table(
    tmp_path: Path,
) -> None:
    """Delta + Local must enable Submit when all selected subjects are valid even
    if unselected participants.tsv rows (e.g. third arms/incomplete) lack z-maps."""
    from streamlit.testing.v1 import AppTest

    bids_dir = tmp_path / "bids"
    bids_dir.mkdir(parents=True)
    participants_tsv = bids_dir / "participants.tsv"
    participants_tsv.write_text(
        "participant_id\tgroup\tAge\tGender\n"
        "sub-901\tControl\t65\tF\n"
        "sub-902\tControl\t67\tM\n"
        "sub-903\tWalking\t64\tF\n"
        "sub-904\tWalking\t66\tM\n"
        "sub-905\tResistant\t68\tF\n",
        encoding="utf-8",
    )

    seed_dir = "atlas-4S256Parcels_parcel-LH_Hippocampus"
    zeros = np.zeros((91, 109, 91), dtype=np.float32)
    zimg = nib.Nifti1Image(zeros, np.eye(4))
    for sub in ("sub-901", "sub-902", "sub-903", "sub-904"):
        for ses in ("ses-01", "ses-02"):
            sdir = (
                tmp_path
                / "derivatives"
                / "connectivity"
                / "fc"
                / sub
                / ses
                / "seed"
                / seed_dir
            )
            sdir.mkdir(parents=True)
            nib.save(
                zimg,
                str(sdir / f"{sub}_{ses}_measure-pearson_seed-to-voxel_zmap.nii.gz"),
            )

    page_path = (
        REPO_ROOT
        / "neuconn_app"
        / "pages_connectivity_submit"
        / "04_submit_group_stats.py"
    )
    at = AppTest.from_file(str(page_path), default_timeout=30)
    at.session_state["config"] = {
        "project_root": str(tmp_path),
        "paths": {"bids_dir": str(bids_dir), "bids_root": str(tmp_path)},
    }
    at.session_state["submit_group_mixed_canonical_csv"] = str(participants_tsv)
    at.run()
    assert not at.exception

    # Switch to Mixed-Design Group Analysis -> Manual seed -> Delta -> Local.
    at.selectbox(key="submit_group_template_widget").set_value(
        "Mixed-Design Group Analysis (pre/post × 2 groups)"
    ).run()
    assert not at.exception

    seed_src = at.radio(key="submit_group_mixed_seed_source")
    manual_opt = [o for o in seed_src.options if "Manual" in o][0]
    seed_src.set_value(manual_opt).run()
    at.text_area(key="submit_group_mixed_seeds_manual").set_value(
        "atlas-4S256Parcels:LH_Hippocampus"
    ).run()
    at.radio(key="submit_group_mixed_correction_widget").set_value("Delta").run()
    at.radio(key="submit_group_mixed_execution_widget").set_value("Local").run()
    assert not at.exception

    at.button(key="submit_group_mixed_validate").click().run()
    assert not at.exception

    assert at.session_state["submit_group_mixed_zmaps_valid"] is True
    val_summary = at.session_state["submit_group_mixed_validation_result"]
    assert val_summary["valid_count"] == 8
    assert val_summary["error_count"] == 2  # sub-905 missing both sessions
    submit_btn = at.button(key="submit_group_mixed_submit")
    assert submit_btn.disabled is False
