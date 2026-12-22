"""Fixtures for the cerebellar atlas-preparation tests.

The tests are hermetic: they build a small synthetic pack and a small synthetic
"live root" in ``tmp_path`` and run the real scripts against those, so the staged
pack in ``atlases/cerebellum`` is never written to by a test.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from ._support import (
    MNI_C_AFFINE,
    MNI_C_SHAPE,
    MNISYM_C_AFFINE,
    MNISYM_C_SHAPE,
    SUIT_AFFINE,
    SUIT_LAS_AFFINE,
    SUIT_SHAPE,
    TARGET_AFFINE,
    TARGET_SHAPE,
    load_module,
    write_nifti,
)


@pytest.fixture(scope="session")
def grid_module():
    return load_module("verify_grids_and_readiness")


@pytest.fixture(scope="session")
def validate_module():
    return load_module("validate_and_qc")


@pytest.fixture()
def synthetic_pack(tmp_path: Path) -> Path:
    """A minimal but structurally complete pack."""
    pack = tmp_path / "pack"
    write_nifti(pack / "templates/tpl-MNI152NLin6AsymC_T1w.nii", MNI_C_AFFINE, MNI_C_SHAPE)
    write_nifti(pack / "templates/tpl-MNI152NLin2009cSymC_T1w.nii", MNISYM_C_AFFINE, MNISYM_C_SHAPE)
    write_nifti(pack / "templates/tpl-SUIT_T1w.nii", SUIT_AFFINE, SUIT_SHAPE)

    # an atlas whose space-MNI file sits on the SUIT lattice (the real trap)
    atlas = pack / "king2019-mdtb10"
    write_nifti(atlas / "atl-MDTB10_space-MNI_dseg.nii", SUIT_AFFINE, SUIT_SHAPE)
    write_nifti(atlas / "atl-MDTB10_space-SUIT_dseg.nii", SUIT_LAS_AFFINE, SUIT_SHAPE)
    (atlas / "atl-MDTB10.lut").write_text(
        "\n".join(f"{i} 0.1 0.2 0.3 Region{i}" for i in range(1, 11)) + "\n"
    )

    # an atlas that is blocked upstream (Buckner17 space-MNI)
    b17 = pack / "buckner2011-17net"
    write_nifti(b17 / "atl-Buckner17_space-MNI_dseg.nii", SUIT_AFFINE, SUIT_SHAPE)

    fetch = pack / "_fetch"
    fetch.mkdir(parents=True, exist_ok=True)
    (fetch / "fetch_manifest.json").write_text(json.dumps(
        {"source_repository": "test", "pinned_commit": "test", "file_count": 0, "files": []},
        indent=2) + "\n")
    return pack


@pytest.fixture()
def synthetic_live_root(tmp_path: Path) -> Path:
    """A stand-in live checkout: config, QSIRecon dataset description, 4S456 atlas."""
    live = tmp_path / "live"
    cfg_dir = live / "neuconn_app/config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "longevity_config.yaml").write_text(
        "qsiprep:\n"
        "  version: \"9.9.9\"\n"
        "qsirecon:\n"
        "  version: \"8.8.8\"\n"
        "  recon_spec: \"test_spec\"\n"
        "  atlases:\n"
        "    - TestAtlas\n"
        "hpc:\n"
        "  singularity_images:\n"
        "    qsiprep: \"/opt/qsiprep-test.sif\"\n"
        "    qsirecon: \"/opt/qsirecon-test.sif\"\n"
    )
    qsi = live / "derivatives/preprocessing/qsirecon"
    (qsi / "atlases/atlas-4S456Parcels").mkdir(parents=True, exist_ok=True)
    write_nifti(
        qsi / "atlases/atlas-4S456Parcels/atlas-4S456Parcels_space-MNI152NLin2009cAsym_res-01_dseg.nii.gz",
        TARGET_AFFINE, TARGET_SHAPE, fill=0, dtype=np.uint16)
    (qsi / "dataset_description.json").write_text(json.dumps(
        {"GeneratedBy": [{"Name": "qsirecon", "Version": "7.7.7.dev0+test"},
                         {"Name": "qsiprep", "Version": "6.6.6"}]}, indent=2) + "\n")
    return live
