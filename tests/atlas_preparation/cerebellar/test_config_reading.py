"""Declared pipeline versions must come from YAML, never from literals."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ._support import REPO, SCRIPTS


def test_versions_are_parsed_from_yaml(grid_module, synthetic_live_root: Path) -> None:
    out = grid_module.read_declared_versions(synthetic_live_root)
    assert out["available"] is True
    assert out["config_path"].endswith("neuconn_app/config/longevity_config.yaml")
    assert out["qsiprep"]["version"] == "9.9.9"
    assert out["qsirecon"]["version"] == "8.8.8"
    assert out["qsiprep"]["image"] == "/opt/qsiprep-test.sif"
    assert out["qsirecon"]["image"] == "/opt/qsirecon-test.sif"
    assert out["qsirecon"]["recon_spec"] == "test_spec"
    assert out["qsirecon"]["atlases"] == ["TestAtlas"]
    assert out["missing_keys"] == []


def test_missing_keys_are_reported_not_filled(grid_module, tmp_path: Path) -> None:
    live = tmp_path / "live2"
    cfg = live / "neuconn_app/config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "longevity_config.yaml").write_text("qsiprep: {}\nqsirecon: {}\n")

    out = grid_module.read_declared_versions(live)
    assert out["available"] is True
    assert out["qsiprep"]["version"] is None
    assert out["qsirecon"]["version"] is None
    assert "qsiprep.version" in out["missing_keys"]
    assert "qsirecon.version" in out["missing_keys"]


def test_no_live_root_means_no_versions(grid_module) -> None:
    out = grid_module.read_declared_versions(None)
    assert out["available"] is False
    assert "--live-root" in out["reason"]
    assert out["qsiprep"]["version"] is None


def test_actual_output_versions_are_separate_evidence(grid_module, synthetic_live_root: Path) -> None:
    declared = grid_module.read_declared_versions(synthetic_live_root)
    actual = grid_module.read_actual_output_versions(synthetic_live_root)
    assert actual["available"] is True
    names = {g["Name"]: g["Version"] for g in actual["generated_by"]}
    assert names["qsirecon"] == "7.7.7.dev0+test"
    # the two sources disagree, and both are kept
    assert declared["qsirecon"]["version"] != names["qsirecon"]


def test_end_to_end_records_both_version_sources(
    synthetic_pack: Path, synthetic_live_root: Path, tmp_path: Path
) -> None:
    out = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "verify_grids_and_readiness.py"),
         "--pack", str(synthetic_pack),
         "--docs-out", str(out),
         "--live-root", str(synthetic_live_root)],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert result.returncode == 0, result.stderr[-2000:]
    readiness = json.loads((out / "qsirecon_readiness.json").read_text())
    assert readiness["live_root_used"] == str(synthetic_live_root)
    assert readiness["declared_versions"]["qsirecon"]["version"] == "8.8.8"
    assert readiness["actual_output_versions"]["available"] is True
    assert "declared_versions" in readiness and "actual_output_versions" in readiness
