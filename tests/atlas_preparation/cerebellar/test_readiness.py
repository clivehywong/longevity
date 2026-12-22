"""QSIRecon readiness regressions."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ._support import REPO, SCRIPTS, TARGET_SHAPE


def _run(pack: Path, out: Path, live: Path | None) -> dict:
    cmd = [sys.executable, str(SCRIPTS / "verify_grids_and_readiness.py"),
           "--pack", str(pack), "--docs-out", str(out)]
    if live is not None:
        cmd += ["--live-root", str(live)]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(REPO))
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads((out / "qsirecon_readiness.json").read_text())


def test_target_grid_comes_from_the_live_qsirecon_atlas(
    synthetic_pack: Path, synthetic_live_root: Path, tmp_path: Path
) -> None:
    readiness = _run(synthetic_pack, tmp_path / "docs", synthetic_live_root)
    assert readiness["target_available"] is True
    assert readiness["target_space"] == "MNI152NLin2009cAsym"
    assert readiness["target_shape"] == list(TARGET_SHAPE)
    assert readiness["target_orientation"] == "RAS"


def test_nothing_in_the_pack_is_ready_as_is(
    synthetic_pack: Path, synthetic_live_root: Path, tmp_path: Path
) -> None:
    readiness = _run(synthetic_pack, tmp_path / "docs", synthetic_live_root)
    assert readiness["volumes"], "the synthetic pack must contain volumes"
    assert all(v["qsirecon_ready_as_is"] is False for v in readiness["volumes"].values())
    for rel, rec in readiness["volumes"].items():
        assert rec["identical_to_target_grid"] is False
        assert rec["required_step"] != "none"


def test_required_step_mentions_the_nonlinear_warp_for_mni_anatomy(
    synthetic_pack: Path, synthetic_live_root: Path, tmp_path: Path
) -> None:
    readiness = _run(synthetic_pack, tmp_path / "docs", synthetic_live_root)
    mni = readiness["volumes"]["king2019-mdtb10/atl-MDTB10_space-MNI_dseg.nii"]
    assert "nonlinear warp" in mni["required_step"]
    assert "affine-only resample is a documented fallback" in mni["required_step"]

    suit = readiness["volumes"]["king2019-mdtb10/atl-MDTB10_space-SUIT_dseg.nii"]
    assert "SUIT deformation field" in suit["required_step"]


def test_4S456_block_applies_to_4S456_only(
    synthetic_pack: Path, synthetic_live_root: Path, tmp_path: Path
) -> None:
    readiness = _run(synthetic_pack, tmp_path / "docs", synthetic_live_root)
    block = readiness["existing_4S456_cerebellar_labels"]
    assert block["cerebellar_label_range"] == [447, 456]
    assert "4S456Parcels only" in block["applies_to"]
    assert "no LongevitySchaefer400TianCer directory" in block["applies_to"]


def test_readiness_is_unavailable_without_live_root(synthetic_pack: Path, tmp_path: Path) -> None:
    readiness = _run(synthetic_pack, tmp_path / "docs", None)
    assert readiness["target_available"] is False
    assert all(v["qsirecon_ready_as_is"] is False for v in readiness["volumes"].values())
    assert all("--live-root" in v["required_step"] for v in readiness["volumes"].values())
