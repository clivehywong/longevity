"""Focused tests for the durable LOCAL pTFCE tool configuration.

These tests read the concrete values from the YAML configuration; no absolute
user path, no real subject identifier and no secret appears in this file.

What is asserted:

* ``default_config.yaml`` keeps every pTFCE tool key **empty** (no default
  path is shipped);
* ``longevity_config.yaml`` -- the one sanctioned place for concrete values --
  configures absolute, durable tool paths that live **outside** the repository
  (external binaries / R libraries stay out of git);
* the application code never defaults a pTFCE tool path;
* the builder resolves a usable :class:`PTFCEConfig` from the project config,
  with the repository-shipped generic R script;
* when the configured durable R library is present on this machine, the
  installed pTFCE version is exactly the pinned ``0.2.2.1``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PINNED_PTFCE_VERSION,
    PTFCEConfig,
)
from neuconn_app.utils.group_voxel_builder_ui import (  # noqa: E402
    PTFCE_OPTIONAL_TOOL_KEYS,
    PTFCE_REQUIRED_TOOL_KEYS,
    missing_ptfce_tool_keys,
    ptfce_config_from_app_config,
    ptfce_tool_display,
)

DEFAULT_CONFIG = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
PROJECT_CONFIG = REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"

ALL_KEYS = (*PTFCE_REQUIRED_TOOL_KEYS, *PTFCE_OPTIONAL_TOOL_KEYS)


def _external_tools(path: Path) -> dict:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    section = payload.get("external_tools")
    assert isinstance(section, dict), f"{path.name} has no external_tools section"
    return section


def test_default_config_keeps_every_ptfce_tool_empty() -> None:
    tools = _external_tools(DEFAULT_CONFIG)
    for key in ALL_KEYS:
        assert key in tools, f"{key} must be declared in default_config.yaml"
        assert str(tools[key]) == "", (
            f"default_config.yaml must not ship a default pTFCE tool path for {key}"
        )


def test_project_config_points_at_absolute_durable_tools() -> None:
    tools = _external_tools(PROJECT_CONFIG)
    for key in ALL_KEYS:
        value = str(tools.get(key, "") or "").strip()
        assert value, f"{key} must be configured in longevity_config.yaml"
        assert Path(value).is_absolute(), f"{key} must be an absolute path: {value!r}"
        assert "${" not in value, f"{key} must not be an unexpanded template"
        resolved = Path(value).expanduser().resolve()
        assert REPO_ROOT not in resolved.parents and resolved != REPO_ROOT, (
            f"{key} must point outside the repository so no external binary or R "
            f"library is committed: {value!r}"
        )
        assert "tmp/" not in value, (
            f"{key} must not point into the ephemeral tmp/ tree: {value!r}"
        )


def test_project_config_satisfies_the_builder_requirement() -> None:
    config = {"external_tools": _external_tools(PROJECT_CONFIG)}
    assert missing_ptfce_tool_keys(config) == []
    ptfce = ptfce_config_from_app_config(config, alpha=0.05)
    assert ptfce is not None
    assert ptfce.rscript == str(config["external_tools"]["ptfce_rscript"]).strip()
    assert ptfce.smoothest == str(config["external_tools"]["ptfce_smoothest"]).strip()
    assert ptfce.r_library == str(config["external_tools"]["ptfce_r_library"]).strip()
    # the R script is never configurable: it is the repo-shipped generic script
    assert Path(ptfce.resolved().r_script) == REPO_ROOT / "script" / "run_ptfce_map.R"
    display = ptfce_tool_display(config)
    for key in ALL_KEYS:
        assert display[key] != "(not configured)"


def test_app_code_never_defaults_a_ptfce_tool_path() -> None:
    from neuconn_app.config import ensure_project_defaults

    hydrated = ensure_project_defaults({"project_root": str(REPO_ROOT)})
    tools = hydrated["external_tools"]
    for key in ALL_KEYS:
        assert key in tools
        assert str(tools[key]) == "", (
            f"application code must not default a path for {key}"
        )


def test_loaded_project_config_carries_the_configured_tools() -> None:
    from neuconn_app.utils.config import load_config

    config = load_config(str(PROJECT_CONFIG))
    tools = config["external_tools"]
    for key in ALL_KEYS:
        assert str(tools[key]).strip(), f"{key} lost during config merge / expansion"


def test_configured_library_declares_the_pinned_ptfce_version() -> None:
    tools = _external_tools(PROJECT_CONFIG)
    library = Path(str(tools["ptfce_r_library"]).strip())
    description = library / "pTFCE" / "DESCRIPTION"
    if not description.is_file():
        pytest.skip(
            "the configured durable R library is not installed on this machine"
        )
    fields = {}
    for line in description.read_text(encoding="utf-8").splitlines():
        if ":" in line:
            name, _, value = line.partition(":")
            fields.setdefault(name.strip(), value.strip())
    assert fields.get("Package") == "pTFCE"
    assert fields.get("Version") == PINNED_PTFCE_VERSION
    for dependency in ("oro.nifti", "mmand"):
        assert (library / dependency / "DESCRIPTION").is_file(), (
            f"{dependency} must be installed in the durable library"
        )


def test_ptfce_config_defaults_are_not_consulted_for_tool_paths() -> None:
    """The adapter defaults are only a fallback: the app always configures."""
    default = PTFCEConfig()
    assert default.rscript == "Rscript"
    assert default.smoothest == "smoothest"
    assert default.r_library is None
    assert default.pinned_ptfce_version == PINNED_PTFCE_VERSION
