"""No live checkout may be implied by the cerebellar tools.

Covers:
* no hardcoded live path anywhere in the three scripts;
* ``--live-root`` / ``--templateflow-root`` have no defaults;
* running without them records ``live_root_used: null`` and never reaches into a
  live checkout.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ._support import REPO, SCRIPTS

SCRIPT_NAMES = (
    "fetch_cerebellar_atlases.py",
    "validate_and_qc.py",
    "verify_grids_and_readiness.py",
)


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_no_hardcoded_live_path(name: str) -> None:
    source = (SCRIPTS / name).read_text()
    assert "/home/clivewong" not in source, f"{name} still hardcodes a live path"
    assert "proj/longevity" not in source, f"{name} still hardcodes a live checkout"


def test_live_root_arguments_have_no_default(grid_module, validate_module) -> None:
    grid_args = grid_module.build_parser().parse_args([])
    assert grid_args.live_root is None
    assert grid_args.templateflow_root is None

    validate_args = validate_module.build_parser().parse_args([])
    assert validate_args.live_root is None


def test_validate_module_starts_without_live_root(validate_module) -> None:
    assert validate_module.LIVE_ROOT is None
    assert validate_module.LOCAL_SRC is None


def test_grid_pass_without_live_root_records_null(synthetic_pack: Path, tmp_path: Path) -> None:
    out = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "verify_grids_and_readiness.py"),
         "--pack", str(synthetic_pack), "--docs-out", str(out)],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert result.returncode == 0, result.stderr[-2000:]

    grid = json.loads((out / "grid_verification.json").read_text())
    assert grid["live_root_used"] is None
    assert grid["templateflow_root_used"] is None

    readiness = json.loads((out / "qsirecon_readiness.json").read_text())
    assert readiness["live_root_used"] is None
    assert readiness["target_available"] is False
    assert readiness["declared_versions"]["available"] is False
    assert readiness["actual_output_versions"]["available"] is False
    assert all(v["qsirecon_ready_as_is"] is False for v in readiness["volumes"].values())

    # no reference may point at a real live checkout or TemplateFlow cache
    refs = json.loads((out / "reference_grids.json").read_text())["references"]
    for ref in refs.values():
        assert "/home/clivewong" not in ref["path"]


def test_validate_pass_without_live_root_skips_live_checks(
    synthetic_pack: Path, tmp_path: Path
) -> None:
    out = tmp_path / "docs"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "validate_and_qc.py"),
         "--pack", str(synthetic_pack), "--docs-out", str(out)],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert result.returncode == 0, result.stderr[-2000:]

    summary = json.loads((out / "validation_summary.json").read_text())
    assert summary["live_root_used"] is None
    skipped = [c for c in summary["checks"] if c.get("skipped")]
    assert skipped, "live-dependent checks must be recorded as skipped, not failed"
    assert all(c["pass"] is None for c in skipped)
    assert all(isinstance(c.get("reason"), str) and c["reason"] for c in skipped)
    assert any("--live-root" in c["reason"] for c in skipped)
