"""Project-root resolution for the connectivity viewer pages.

``utils.connectivity_viewer`` and ``utils.xcpd_outputs.XcpdDiscovery`` both
resolve ``<root>/derivatives/...``. The argument those helpers take is therefore
the **project root** — never ``paths.bids_dir`` (the BIDS subdirectory, which
has no ``derivatives/`` of its own) and never the current working directory.

Every test here builds three deliberately distinct trees — a project root, its
``bids/`` subdirectory and an unrelated working directory — each carrying its
own decoy ``derivatives/connectivity`` tree with a different subject. A
regression that reads the wrong root therefore surfaces as the *wrong subject*,
not merely as an empty page.

Run:
    python -m pytest tests/test_network_viewer_paths.py -v
"""

from __future__ import annotations

import importlib.util
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.connectivity_viewer import (  # noqa: E402
    list_available_atlases_network,
    list_available_measures,
    network_dir,
    relmat_path,
    resolve_project_root,
)

# ---------------------------------------------------------------------------
# Synthetic trees
# ---------------------------------------------------------------------------

PIPELINE = "fc"
SESSION = "ses-01"
ATLAS = "DemoAtlas"

#: The subject that lives under the real project root.
PROJECT_SUBJECT = "sub-901"
#: The subject the buggy ``paths.bids_dir`` root would have found.
BIDS_DECOY_SUBJECT = "sub-902"
#: The subject a current-working-directory root would have found.
CWD_DECOY_SUBJECT = "sub-957"

PAGE_MODULES = (
    "network_connectivity",
    "02_Seed_Connectivity",
    "04_Group_Results_Summary",
)


def _write_relmat(root: Path, subject: str) -> Path:
    directory = (
        root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / subject
        / SESSION
        / "network"
        / f"atlas-{ATLAS}"
    )
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (
        f"{subject}_{SESSION}_atlas-{ATLAS}_measure-pearson_relmat-z.tsv"
    )
    path.write_text("Node\tA\tB\n0\t1.0\t0.2\n1\t0.2\t1.0\n", encoding="utf-8")
    return path


@pytest.fixture
def trees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A project root, its BIDS subdirectory and an unrelated working directory."""

    project = tmp_path / "project"
    bids = project / "bids"
    cwd = tmp_path / "unrelated-cwd"

    _write_relmat(project, PROJECT_SUBJECT)
    _write_relmat(bids, BIDS_DECOY_SUBJECT)
    _write_relmat(cwd, CWD_DECOY_SUBJECT)

    # The working directory is deliberately unrelated to the project, so any
    # current-directory fallback would read the CWD decoy.
    monkeypatch.chdir(cwd)

    return SimpleNamespace(
        project=project.resolve(),
        bids=bids.resolve(),
        cwd=cwd.resolve(),
    )


def _config(trees: SimpleNamespace) -> dict:
    """A hydrated-shape config whose ``bids_dir`` is the BIDS subdirectory."""

    return {
        "project_root": str(trees.project),
        "project": {"root": str(trees.project)},
        "paths": {
            "project_root": str(trees.project),
            "bids_dir": str(trees.bids),
            "derivatives_dir": str(trees.project / "derivatives"),
        },
    }


def _load_page(name: str):
    path = REPO_ROOT / "neuconn_app" / "pages_connectivity" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"page_under_test_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# resolve_project_root
# ---------------------------------------------------------------------------


def test_resolves_the_project_root_not_the_bids_dir_or_the_cwd(
    trees: SimpleNamespace,
) -> None:
    root = resolve_project_root(_config(trees))

    assert root == trees.project
    assert root != trees.bids
    assert root != trees.cwd


def test_bids_dir_alone_still_resolves_its_parent_not_the_bids_dir(
    trees: SimpleNamespace,
) -> None:
    """``paths.bids_dir`` names the BIDS directory; the root is its parent."""

    config = {"paths": {"bids_dir": str(trees.bids)}}

    root = resolve_project_root(config)

    assert root == trees.project
    assert root != trees.bids


def test_derivatives_dir_alone_resolves_the_project_root(
    trees: SimpleNamespace,
) -> None:
    config = {"paths": {"derivatives_dir": str(trees.project / "derivatives")}}

    assert resolve_project_root(config) == trees.project


@pytest.mark.parametrize("config", [None, {}, "not-a-mapping", 0])
def test_without_a_config_the_cwd_is_never_used(
    trees: SimpleNamespace, config: object
) -> None:
    root = resolve_project_root(config)  # type: ignore[arg-type]

    assert root != trees.cwd
    assert root != trees.bids
    # The documented fallback is the repository root, derived from the module
    # location — deterministic, and never the process working directory.
    assert root == REPO_ROOT.resolve()


# ---------------------------------------------------------------------------
# Downstream helper contract
# ---------------------------------------------------------------------------


def test_helpers_resolved_from_the_project_root_read_the_project_tree(
    trees: SimpleNamespace,
) -> None:
    root = resolve_project_root(_config(trees))

    assert list_available_atlases_network(root, PIPELINE, PROJECT_SUBJECT, SESSION) == [
        ATLAS
    ]
    assert list_available_measures(
        root, PIPELINE, PROJECT_SUBJECT, SESSION, ATLAS
    ) == ["pearson"]

    path = relmat_path(root, PIPELINE, PROJECT_SUBJECT, SESSION, ATLAS, "pearson")
    assert path.is_file()
    assert trees.project in path.parents


def test_the_decoy_trees_are_reachable_only_from_the_wrong_root(
    trees: SimpleNamespace,
) -> None:
    """Guard: the decoys really would be found, so the tests above can fail."""

    assert list_available_atlases_network(
        trees.bids, PIPELINE, BIDS_DECOY_SUBJECT, SESSION
    ) == [ATLAS]
    assert list_available_atlases_network(
        trees.cwd, PIPELINE, CWD_DECOY_SUBJECT, SESSION
    ) == [ATLAS]


def test_the_project_root_is_the_derivatives_root_for_network_dir(
    trees: SimpleNamespace,
) -> None:
    root = resolve_project_root(_config(trees))

    assert network_dir(root, PIPELINE, PROJECT_SUBJECT, SESSION, ATLAS) == (
        trees.project
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / PROJECT_SUBJECT
        / SESSION
        / "network"
        / f"atlas-{ATLAS}"
    )


# ---------------------------------------------------------------------------
# The three viewer pages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", PAGE_MODULES)
def test_page_uses_the_canonical_resolver(name: str) -> None:
    module = _load_page(name)

    assert hasattr(module, "resolve_project_root"), (
        f"{name} does not import the canonical project-root resolver"
    )

    source = inspect.getsource(module.render)
    assert "resolve_project_root(" in source, (
        f"{name}.render() does not resolve the project root canonically"
    )
    # The defect: reading the derivatives root from the BIDS path key, or
    # falling back to a directory derived from the module location.
    assert 'get("bids_dir"' not in source
    assert "parents[2]" not in source
    assert "parents[3]" not in source


@pytest.mark.parametrize("name", PAGE_MODULES)
def test_page_resolves_the_project_root_from_the_session_config(
    name: str, trees: SimpleNamespace
) -> None:
    module = _load_page(name)

    assert module.resolve_project_root(_config(trees)) == trees.project
