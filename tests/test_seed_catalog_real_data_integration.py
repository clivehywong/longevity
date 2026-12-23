"""Opt-in real-data integration coverage for the unified seed catalog.

``tests/test_seed_catalog.py`` drives the same discovery, label-parsing,
network-inference, seed-ID, filtering and grouping code paths against a
hermetic synthetic XCP-D tree (see ``tests/seed_catalog_fixtures.py``) and runs
in CI.  This module keeps the original real-data expectations: it reads the
atlas timeseries tables that a real XCP-D run wrote and is skipped unless the
operator opts in.  The exact parcel counts are imported from
``tests/seed_catalog_fixtures.py`` so the two suites cannot drift apart.

Run from the repository root::

    NEUCONN_TEST_REAL_DATA_ROOT=/path/to/project \\
        python -m pytest tests/test_seed_catalog_real_data_integration.py -q

Environment
-----------
``NEUCONN_TEST_REAL_DATA_ROOT``
    Project root that contains ``derivatives/preprocessing/xcpd/<pipeline>/``.
    This is the same opt-in gate ``tests/ingest/conftest.py`` uses.
``NEUCONN_TEST_REAL_XCPD_PIPELINE``
    XCP-D pipeline directory to read (default ``fc``).

A missing environment variable skips these tests, and only these tests.  Once
the opt-in is set, absent XCP-D outputs are a **failure** rather than a skip:
opting in must never silently drop the coverage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.seed_catalog import SeedCatalog  # noqa: E402
from tests.seed_catalog_fixtures import EXPECTED_PARCEL_COUNTS  # noqa: E402

REAL_DATA_ROOT_ENV = "NEUCONN_TEST_REAL_DATA_ROOT"
REAL_XCPD_PIPELINE_ENV = "NEUCONN_TEST_REAL_XCPD_PIPELINE"

#: Atlases whose real parcel count is asserted exactly.  The counts come from
#: ``tests/seed_catalog_fixtures.py`` so the hermetic and the real-data suites
#: can never drift apart.  Tian stays a lower bound: the real label set depends
#: on which Tian scale the project's XCP-D run used.
EXACT_COUNT_ATLASES = ("4S256Parcels", "4S456Parcels", "Glasser", "Gordon")


def _require_real_root() -> tuple[Path, str]:
    """Return ``(project_root, pipeline)`` for the opted-in real project."""

    value = os.environ.get(REAL_DATA_ROOT_ENV, "").strip()
    if not value:
        pytest.skip(
            "real-data integration tests are opt-in; set "
            f"{REAL_DATA_ROOT_ENV} to enable them"
        )
    root = Path(value).expanduser()
    assert root.is_dir(), f"{REAL_DATA_ROOT_ENV} does not point at a directory: {root}"
    pipeline = os.environ.get(REAL_XCPD_PIPELINE_ENV, "").strip() or "fc"
    return root, pipeline


@pytest.fixture(scope="module")
def real_catalog() -> SeedCatalog:
    root, pipeline = _require_real_root()
    catalog = SeedCatalog(root, xcpd_pipeline=pipeline)
    assert catalog.get_seeds(), (
        f"no XCP-D atlas timeseries tables found under {root} for pipeline "
        f"{pipeline!r}; the opt-in root must contain "
        "derivatives/preprocessing/xcpd/<pipeline>/sub-*/ses-*/func/"
    )
    return catalog


@pytest.mark.integration
def test_real_project_atlases_and_parcel_counts(real_catalog: SeedCatalog) -> None:
    atlases = set(real_catalog.list_atlases())
    expected = set(EXACT_COUNT_ATLASES) | {"Tian"}
    assert expected <= atlases, f"Missing atlases: {expected - atlases}"
    for atlas in EXACT_COUNT_ATLASES:
        assert len(real_catalog.get_seeds(atlas=atlas)) == EXPECTED_PARCEL_COUNTS[atlas], atlas
    assert len(real_catalog.get_seeds(atlas="Tian")) >= 16


@pytest.mark.integration
def test_real_project_network_inference(real_catalog: SeedCatalog) -> None:
    vis_seeds = [
        s
        for s in real_catalog.get_seeds(atlas="4S256Parcels")
        if s.parcel_label and s.parcel_label.startswith("LH_Vis_")
    ]
    assert vis_seeds
    assert all(s.network == "Vis" for s in vis_seeds)

    assert real_catalog.get_seeds(atlas="Gordon", network="Default")
    assert real_catalog.get_seeds(atlas="Tian", network="HIP")

    assert all(s.network is None for s in real_catalog.get_seeds(atlas="Glasser"))

    grouped_4s = real_catalog.group_by_network("4S256Parcels")
    assert "Vis" in grouped_4s
    assert any("Som" in key for key in grouped_4s)
    grouped_tian = real_catalog.group_by_network("Tian")
    assert {"HIP", "THA"} <= set(grouped_tian)

    networks = real_catalog.list_networks("Gordon")
    assert isinstance(networks, list)
    assert networks == sorted(networks)
    assert "Default" in networks


@pytest.mark.integration
def test_real_project_seed_ids_and_filters(real_catalog: SeedCatalog) -> None:
    seed = real_catalog.get_seed("atlas-4S256Parcels_parcel-LH_Vis_1")
    assert seed.atlas == "4S256Parcels"
    assert seed.parcel_label == "LH_Vis_1"
    assert seed.parcel_index == 0
    assert seed.source == "xcpd_atlas_parcel"

    gordon = real_catalog.get_seed("atlas-Gordon_parcel-L_Default_1")
    assert gordon.id == "atlas-Gordon_parcel-L_Default_1"
    assert gordon.source == "xcpd_atlas_parcel"

    results = real_catalog.get_seeds(query="LH_Vis")
    assert results
    assert all("Vis" in (s.parcel_label or "") for s in results)
    assert real_catalog.get_seeds(atlas="NonexistentAtlas") == []
