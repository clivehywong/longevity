"""Focused tests for the atomic, backup-taking ``utils.config.save_config``.

Every path lives in ``tmp_path``. No real project configuration is written.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import config as config_module  # noqa: E402
from utils.config import save_config  # noqa: E402
from utils import paths as paths_module  # noqa: E402


def _backups(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.name.endswith(".bak"))


def _temp_leftovers(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.name.endswith(".tmp"))


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_first_save_writes_valid_yaml_and_no_backup(tmp_path: Path) -> None:
    target = tmp_path / "project.yaml"
    save_config({"project": {"name": "Synthetic"}, "n": 1}, str(target))

    assert target.is_file()
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {
        "project": {"name": "Synthetic"},
        "n": 1,
    }
    assert _backups(tmp_path) == []
    assert _temp_leftovers(tmp_path) == []


def test_second_save_creates_a_timestamped_backup_of_the_previous_file(
    tmp_path: Path,
) -> None:
    target = tmp_path / "project.yaml"
    save_config({"n": 1}, str(target))
    original = target.read_text(encoding="utf-8")

    save_config({"n": 2}, str(target))

    backups = _backups(tmp_path)
    assert len(backups) == 1
    backup = backups[0]
    assert backup.name.startswith("project.yaml.")
    assert backup.name.endswith(".bak")
    assert backup.read_text(encoding="utf-8") == original
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"n": 2}


def test_repeated_saves_keep_one_backup_per_save(tmp_path: Path) -> None:
    target = tmp_path / "project.yaml"
    for value in (1, 2, 3):
        save_config({"n": value}, str(target))
    assert len(_backups(tmp_path)) == 2
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"n": 3}


def test_save_preserves_the_existing_file_mode(tmp_path: Path) -> None:
    target = tmp_path / "project.yaml"
    save_config({"n": 1}, str(target))
    os.chmod(target, 0o640)

    save_config({"n": 2}, str(target))

    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_save_creates_missing_parent_directories(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "deeper" / "project.yaml"
    save_config({"n": 1}, str(target))
    assert target.is_file()


# ---------------------------------------------------------------------------
# Failure behaviour
# ---------------------------------------------------------------------------


def test_a_failed_replace_leaves_the_original_intact_and_no_temp_leftover(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "project.yaml"
    save_config({"n": 1}, str(target))
    original = target.read_text(encoding="utf-8")
    original_mode = stat.S_IMODE(target.stat().st_mode)

    def _boom(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(paths_module.os, "replace", _boom)

    with pytest.raises(OSError):
        save_config({"n": 2}, str(target))

    # The original is byte-identical and still valid YAML.
    assert target.read_text(encoding="utf-8") == original
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {"n": 1}
    assert stat.S_IMODE(target.stat().st_mode) == original_mode
    # No half-written temporary file is left behind.
    assert _temp_leftovers(tmp_path) == []


def test_a_failed_serialisation_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "project.yaml"
    save_config({"n": 1}, str(target))
    original = target.read_text(encoding="utf-8")

    def _boom(*args, **kwargs):
        raise ValueError("simulated serialisation failure")

    monkeypatch.setattr(config_module.yaml, "dump", _boom)

    with pytest.raises(ValueError):
        save_config({"n": 2}, str(target))

    assert target.read_text(encoding="utf-8") == original
    assert _temp_leftovers(tmp_path) == []


def test_a_failed_backup_aborts_before_touching_the_target(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "project.yaml"
    save_config({"n": 1}, str(target))
    original = target.read_text(encoding="utf-8")

    def _boom(src, dst, *args, **kwargs):
        raise OSError("simulated backup failure")

    monkeypatch.setattr(config_module.shutil, "copy2", _boom)

    with pytest.raises(OSError):
        save_config({"n": 2}, str(target))

    assert target.read_text(encoding="utf-8") == original
    assert _temp_leftovers(tmp_path) == []


# ---------------------------------------------------------------------------
# Documented behaviour
# ---------------------------------------------------------------------------


def test_save_reformats_yaml_and_drops_comments(tmp_path: Path) -> None:
    """Documented: the file is re-serialised, so comments are not preserved."""

    target = tmp_path / "project.yaml"
    target.write_text("# a comment that must not survive\nn: 1\n", encoding="utf-8")

    save_config({"n": 2}, str(target))

    text = target.read_text(encoding="utf-8")
    assert "a comment that must not survive" not in text
    assert yaml.safe_load(text) == {"n": 2}
    # The previous content is still recoverable from the backup.
    assert "a comment that must not survive" in _backups(tmp_path)[0].read_text(
        encoding="utf-8"
    )
