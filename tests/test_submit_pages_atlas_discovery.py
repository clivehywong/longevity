"""Atlas discovery on the connectivity submit pages.

Both pages used to fall back to the hardcoded ``KNOWN_ATLASES`` list when no
XCP-D outputs were found, which offered atlases that had no data behind them.
They now list only the atlas IDs actually present in XCP-D outputs, and show an
explicit empty state (with manual entry) when nothing is on disk.

Run:
    python -m pytest tests/test_submit_pages_atlas_discovery.py -q
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "neuconn_app"
PAGES_DIR = APP_DIR / "pages_connectivity_submit"

sys.path.insert(0, str(APP_DIR))

PAGE_FILES = {
    "network": PAGES_DIR / "03_submit_network_connectivity.py",
    "group": PAGES_DIR / "04_submit_group_stats.py",
}

SPACE = "MNI152NLin6Asym"


def _load_module(key: str):
    """Import a page module by path, stubbing streamlit only for the import.

    The stub is removed again afterwards so this module does not leak a fake
    ``streamlit`` into ``sys.modules`` for the rest of the session.
    """
    import unittest.mock as mock

    stubbed = "streamlit" not in sys.modules
    previous = sys.modules.get("streamlit")
    if stubbed:
        st_mock = mock.MagicMock()
        st_mock.cache_data = lambda **kw: (lambda fn: fn)
        st_mock.cache_resource = lambda **kw: (lambda fn: fn)
        sys.modules["streamlit"] = st_mock

    path = PAGE_FILES[key]
    spec = importlib.util.spec_from_file_location(f"page_atlas_{key}", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    try:
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    finally:
        if stubbed:
            sys.modules.pop("streamlit", None)
            if previous is not None:
                sys.modules["streamlit"] = previous
    return module


def _write_timeseries(func_dir: Path, atlas: str, n_parcels: int = 3) -> None:
    func_dir.mkdir(parents=True, exist_ok=True)
    header = "\t".join(f"{atlas}_{i}" for i in range(1, n_parcels + 1))
    (func_dir / (
        f"sub-001_ses-01_task-rest_space-{SPACE}_atlas-{atlas}_stat-mean_timeseries.tsv"
    )).write_text(header + "\n" + "\t".join(["0.1"] * n_parcels) + "\n")


def _project_with_atlases(tmp_path: Path, atlases: list[str]) -> Path:
    root = tmp_path / "project"
    func_dir = root / "derivatives/preprocessing/xcpd/fc/sub-001/ses-01/func"
    for atlas in atlases:
        _write_timeseries(func_dir, atlas)
    return root


# ---------------------------------------------------------------------------
# Source-level guarantees
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", list(PAGE_FILES))
def test_pages_do_not_use_the_hardcoded_atlas_list(key: str) -> None:
    source = PAGE_FILES[key].read_text()
    assert "KNOWN_ATLASES" not in source


@pytest.mark.parametrize("key", list(PAGE_FILES))
def test_pages_use_dynamic_discovery(key: str) -> None:
    source = PAGE_FILES[key].read_text()
    assert "discover_atlas_ids" in source


@pytest.mark.parametrize("key", list(PAGE_FILES))
def test_pages_offer_manual_entry_when_nothing_is_found(key: str) -> None:
    source = PAGE_FILES[key].read_text().lower()
    assert "no xcp-d atlas outputs" in source
    assert "enter manually" in source


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------

def test_network_page_discovers_real_atlas_ids(tmp_path: Path) -> None:
    module = _load_module("network")
    root = _project_with_atlases(tmp_path, ["Yan2023Yeo7", "NettekovenSym32"])
    assert module._discover_atlases(str(root), "fc") == ["NettekovenSym32", "Yan2023Yeo7"]


def test_network_page_returns_nothing_without_outputs(tmp_path: Path) -> None:
    module = _load_module("network")
    assert module._discover_atlases(str(tmp_path / "empty"), "fc") == []


def test_group_page_discovers_real_atlas_ids(tmp_path: Path) -> None:
    module = _load_module("group")
    root = _project_with_atlases(tmp_path, ["Longevity442"])
    assert module._discover_atlas_ids(str(root), "fc") == ["Longevity442"]


def test_group_page_returns_nothing_without_outputs(tmp_path: Path) -> None:
    module = _load_module("group")
    assert module._discover_atlas_ids(str(tmp_path / "empty"), "fc") == []


def test_discovery_never_invents_builtin_atlases(tmp_path: Path) -> None:
    module = _load_module("network")
    root = _project_with_atlases(tmp_path, ["OnlyThisOne"])
    found = module._discover_atlases(str(root), "fc")
    assert found == ["OnlyThisOne"]
