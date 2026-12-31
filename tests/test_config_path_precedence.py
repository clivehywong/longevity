"""Hermetic tests for config path precedence, deep template expansion, and XCP-D defaults."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.config import (  # noqa: E402
    ConfigValidationError,
    expand_config_vars,
    hydrate_config,
    load_config,
)
import utils.config as config_utils  # noqa: E402

EXPECTED_BUILTIN_ATLASES = [
    "4S256Parcels",
    "4S456Parcels",
    "Glasser",
    "Gordon",
    "Tian",
]


def test_explicit_template_paths_win_over_stray_func_preprocessing_dir(
    tmp_path: Path,
) -> None:
    """Explicit YAML ${...} paths survive hydration even when stray func/ exists."""
    (tmp_path / "derivatives" / "preprocessing" / "fmriprep").mkdir(parents=True)
    (tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc").mkdir(parents=True)
    (tmp_path / "derivatives" / "func" / "preprocessing" / "fmriprep").mkdir(
        parents=True
    )

    cfg_path = tmp_path / "project.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "project_root": str(tmp_path),
                "project": {"name": "Synthetic Study"},
                "paths": {
                    "bids_dir": "${project_root}/bids",
                    "derivatives_dir": "${project_root}/derivatives",
                    "preprocessing_dir": "${derivatives_dir}/preprocessing",
                    "func_preprocessing_dir": "${preprocessing_dir}",
                    "fmriprep_dir": "${preprocessing_dir}/fmriprep",
                    "xcpd_dir": "${preprocessing_dir}/xcpd",
                    "xcpd_fc_dir": "${xcpd_dir}/fc",
                    "xcpd_fc_gsr_dir": "${xcpd_dir}/fc_gsr",
                    "xcpd_ec_dir": "${xcpd_dir}/ec",
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = load_config(str(cfg_path))
    paths = loaded["paths"]
    expected_base = str(tmp_path / "derivatives" / "preprocessing")
    assert paths["preprocessing_dir"] == expected_base
    assert paths["func_preprocessing_dir"] == expected_base
    assert paths["fmriprep_dir"] == f"{expected_base}/fmriprep"
    assert paths["xcpd_dir"] == f"{expected_base}/xcpd"
    assert paths["xcpd_fc_dir"] == f"{expected_base}/xcpd/fc"
    assert paths["xcpd_fc_gsr_dir"] == f"{expected_base}/xcpd/fc_gsr"
    assert paths["xcpd_ec_dir"] == f"{expected_base}/xcpd/ec"
    for key in (
        "preprocessing_dir",
        "func_preprocessing_dir",
        "fmriprep_dir",
        "xcpd_dir",
        "xcpd_fc_dir",
        "xcpd_fc_gsr_dir",
        "xcpd_ec_dir",
    ):
        assert "${" not in paths[key], f"unresolved template in paths.{key}: {paths[key]}"


def test_derive_project_paths_prefers_legacy_when_func_lacks_xcpd(
    tmp_path: Path,
) -> None:
    """Sparse config falls back to legacy layout when func/preprocessing lacks xcpd."""
    (tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc").mkdir(parents=True)
    (tmp_path / "derivatives" / "func" / "preprocessing" / "fmriprep").mkdir(
        parents=True
    )

    derived = config_utils.project_config.derive_project_paths(tmp_path)
    expected_base = str(tmp_path / "derivatives" / "preprocessing")
    assert derived["preprocessing_dir"] == expected_base
    assert derived["func_preprocessing_dir"] == expected_base
    assert derived["fmriprep_dir"] == f"{expected_base}/fmriprep"
    assert derived["xcpd_fc_dir"] == f"{expected_base}/xcpd/fc"


def test_derive_project_paths_prefers_func_when_func_has_xcpd(
    tmp_path: Path,
) -> None:
    """Modality-organized layout still wins when it actually contains xcpd outputs."""
    (tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc").mkdir(parents=True)
    (tmp_path / "derivatives" / "func" / "preprocessing" / "xcpd" / "fc").mkdir(
        parents=True
    )

    derived = config_utils.project_config.derive_project_paths(tmp_path)
    expected_base = str(tmp_path / "derivatives" / "func" / "preprocessing")
    assert derived["preprocessing_dir"] == expected_base
    assert derived["func_preprocessing_dir"] == expected_base
    assert derived["xcpd_fc_dir"] == f"{expected_base}/xcpd/fc"


def test_expand_config_vars_resolves_deep_chains() -> None:
    """Five-level ${var} chains expand to a fixed point with no leftover tokens."""
    expanded = expand_config_vars(
        {
            "root": "/synthetic/root",
            "paths": {
                "a": "${root}/a",
                "b": "${a}/b",
                "c": "${b}/c",
                "d": "${c}/d",
                "e": "${d}/e",
            },
        }
    )
    assert expanded["paths"]["e"] == "/synthetic/root/a/b/c/d/e"
    assert "${" not in expanded["paths"]["e"]


def test_longevity_config_hydrates_all_xcpd_paths_without_templates() -> None:
    """Project YAML resolves all preprocessing/XCP-D paths cleanly and uses 5 built-in atlases."""
    cfg_path = REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"
    loaded = load_config(str(cfg_path))
    paths = loaded["paths"]

    for key, suffix in (
        ("preprocessing_dir", "/derivatives/preprocessing"),
        ("func_preprocessing_dir", "/derivatives/preprocessing"),
        ("fmriprep_dir", "/derivatives/preprocessing/fmriprep"),
        ("xcpd_dir", "/derivatives/preprocessing/xcpd"),
        ("xcpd_fc_dir", "/derivatives/preprocessing/xcpd/fc"),
        ("xcpd_fc_gsr_dir", "/derivatives/preprocessing/xcpd/fc_gsr"),
        ("xcpd_ec_dir", "/derivatives/preprocessing/xcpd/ec"),
    ):
        value = paths[key]
        assert "${" not in value, f"unresolved template in paths.{key}: {value}"
        assert "/derivatives/func/preprocessing" not in value, (
            f"unexpected func/preprocessing redirect in paths.{key}: {value}"
        )
        assert value.endswith(suffix), f"paths.{key}={value!r} does not end with {suffix!r}"

    for pipeline in ("fc", "fc_gsr", "ec"):
        assert loaded["xcpd"][pipeline]["atlases"] == EXPECTED_BUILTIN_ATLASES

    # Also verify sparse hydration default matches the 5 built-ins.
    sparse = hydrate_config({"project_root": "/synthetic/project"})
    for pipeline in ("fc", "fc_gsr", "ec"):
        assert sparse["xcpd"][pipeline]["atlases"] == EXPECTED_BUILTIN_ATLASES


def test_default_config_hydrates_self_referential_project_root() -> None:
    """Hydrating default_config.yaml with a synthetic project_root expands all paths."""
    raw = yaml.safe_load(
        (REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml").read_text(
            encoding="utf-8"
        )
    )
    raw["project_root"] = "/synthetic/default-reset-root"
    hydrated = hydrate_config(raw)
    paths = hydrated["paths"]
    assert paths["project_root"] == "/synthetic/default-reset-root"
    assert paths["bids_dir"] == "/synthetic/default-reset-root/bids"
    assert (
        paths["fmriprep_dir"]
        == "/synthetic/default-reset-root/derivatives/func/preprocessing/fmriprep"
    )
    for key in ("project_root", "bids_dir", "derivatives_dir", "fmriprep_dir", "xcpd_fc_dir"):
        assert "${" not in paths[key], f"unresolved template in paths.{key}: {paths[key]}"


def test_derive_project_paths_ignores_empty_func_xcpd_dir(tmp_path: Path) -> None:
    """An empty func/preprocessing/xcpd/ directory does not displace populated legacy xcpd."""
    (tmp_path / "derivatives" / "preprocessing" / "xcpd" / "fc").mkdir(parents=True)
    (tmp_path / "derivatives" / "func" / "preprocessing" / "xcpd").mkdir(parents=True)

    derived = config_utils.project_config.derive_project_paths(tmp_path)
    expected_base = str(tmp_path / "derivatives" / "preprocessing")
    assert derived["preprocessing_dir"] == expected_base
    assert derived["xcpd_fc_dir"] == f"{expected_base}/xcpd/fc"


def test_expand_config_vars_rejects_simple_cycle() -> None:
    """Simple cyclic ${var} references raise ValueError / ConfigValidationError."""
    with pytest.raises(ValueError):
        expand_config_vars({"paths": {"a": "${b}/x", "b": "${a}/y"}})
    with pytest.raises(ConfigValidationError):
        hydrate_config(
            {"project_root": "/synthetic/root", "paths": {"a": "${b}/x", "b": "${a}/y"}}
        )


def test_expand_config_vars_rejects_doubling_cycle() -> None:
    """Doubling ${var} bombs trip the expansion cap immediately instead of exhausting RAM."""
    with pytest.raises(ValueError):
        expand_config_vars({"paths": {"a": "${b}${b}", "b": "${a}${a}"}})
    with pytest.raises(ConfigValidationError):
        hydrate_config(
            {"project_root": "/synthetic/root", "paths": {"a": "${b}${b}", "b": "${a}${a}"}}
        )

