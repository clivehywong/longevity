"""Tests for the unified XCP-D seed catalog (seed_catalog.py refactor).

Covers:
  - 5 atlases discovered from an XCP-D probe directory
  - Correct parcel counts per atlas
  - Network inference for Schaefer-style, Gordon, and Tian labels
  - Deterministic seed IDs
  - Custom NIfTI ROI loading from roi_config.json
  - Sphere factory (Seed.sphere) and SeedCatalog.add_sphere
  - Query / atlas / network filters
  - Graceful degradation when bids_root is missing
  - group_by_network grouping

The atlas parcels come from the hermetic synthetic project built by
``tests/seed_catalog_fixtures.py``: it writes the same XCP-D file layout and the
real atlas label vocabularies, so discovery, label parsing, parcel counts,
network inference, seed IDs, filtering and grouping are all exercised without
any ambient atlas pack or XCP-D output.  The opt-in coverage against a real
project's XCP-D outputs lives in
``tests/test_seed_catalog_real_data_integration.py``; what the synthetic
fixture does and does not prove is documented in
``docs/developer/seed-catalog-test-fixtures.md``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "neuconn_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from neuconn_app.utils.seed_catalog import Seed, SeedCatalog  # noqa: E402
from tests.seed_catalog_fixtures import (  # noqa: E402
    ATLAS_IDS,
    EXPECTED_PARCEL_COUNTS,
    PIPELINE,
    SESSION,
    SUBJECT,
    atlas_labels,
    build_xcpd_project,
    func_dir,
    timeseries_filename,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def project_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A synthetic project root holding one XCP-D probe subject/session."""
    root = tmp_path_factory.mktemp("seed_catalog_project")
    build_xcpd_project(root)
    return root


@pytest.fixture(scope="module")
def catalog(project_root: Path) -> SeedCatalog:
    """Catalog loaded from the hermetic synthetic XCP-D project."""
    return SeedCatalog(project_root)


@pytest.fixture()
def roi_catalog(tmp_path: Path) -> SeedCatalog:
    """Catalog backed by a temp directory with a synthetic roi_config.json."""
    (tmp_path / "neuconn_app").mkdir()
    roi_entries = [
        {
            "id": "motor_L",
            "name": "Left Motor Cortex",
            "nifti_path": "rois/motor_L.nii.gz",
        },
        {
            "id": "hippocampus",
            "name": "Hippocampus",
            "nifti_path": "rois/hipp.nii.gz",
        },
        {
            # Entry without nifti_path — should be skipped
            "id": "no_nifti",
            "name": "No NIfTI",
        },
    ]
    (tmp_path / "neuconn_app" / "roi_config.json").write_text(
        json.dumps({"rois": roi_entries})
    )
    return SeedCatalog(tmp_path)


# ---------------------------------------------------------------------------
# Fixture fidelity
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("atlas", ATLAS_IDS)
def test_fixture_reconstructs_the_real_parcel_count(atlas: str) -> None:
    """The synthetic label tables must carry the real atlas parcel counts."""
    assert len(atlas_labels(atlas)) == EXPECTED_PARCEL_COUNTS[atlas]


def test_fixture_tree_is_a_real_xcpd_tree(project_root: Path) -> None:
    """The independent XCP-D output reader must see the same atlases and labels."""
    from utils.xcpd_outputs import XcpdDiscovery

    outputs = XcpdDiscovery(project_root, pipeline=PIPELINE).get(
        SUBJECT, SESSION, PIPELINE
    )
    assert outputs.list_atlases() == sorted(ATLAS_IDS)
    for atlas in ATLAS_IDS:
        assert outputs.parcel_labels(atlas) == atlas_labels(atlas)


def test_probe_dir_is_the_discovery_source(project_root: Path, catalog: SeedCatalog) -> None:
    """Discovery must resolve the fixture's ``func`` directory, not invent one."""
    assert catalog._find_probe_tsv_dir() == func_dir(project_root).resolve()


def test_other_stat_slots_and_sidecars_are_ignored(
    project_root: Path, catalog: SeedCatalog
) -> None:
    """``stat-alff_bold`` tables and JSON sidecars exist on disk but carry no parcels."""
    directory = func_dir(project_root)
    assert sorted(p.name for p in directory.glob("*_stat-alff_bold.tsv"))
    assert sorted(p.name for p in directory.glob("*_stat-mean_timeseries.json"))
    assert catalog.list_atlases() == sorted(ATLAS_IDS)
    assert {s.source for s in catalog.get_seeds()} == {"xcpd_atlas_parcel"}


@pytest.mark.parametrize("atlas", ATLAS_IDS)
def test_parcel_index_matches_column_position(atlas: str, catalog: SeedCatalog) -> None:
    labels = atlas_labels(atlas)
    seeds = catalog.get_seeds(atlas=atlas)
    assert [s.parcel_label for s in seeds] == labels
    assert [s.parcel_index for s in seeds] == list(range(len(labels)))
    assert all(s.id == f"atlas-{atlas}_parcel-{s.parcel_label}" for s in seeds)


def test_seed_ids_are_unique(catalog: SeedCatalog) -> None:
    seeds = catalog.get_seeds()
    assert len({s.id for s in seeds}) == len(seeds)
    assert len(seeds) == sum(EXPECTED_PARCEL_COUNTS[atlas] for atlas in ATLAS_IDS)


# ---------------------------------------------------------------------------
# Atlas discovery
# ---------------------------------------------------------------------------

def test_five_atlases_discovered(catalog: SeedCatalog) -> None:
    atlases = set(catalog.list_atlases())
    expected = {"4S256Parcels", "4S456Parcels", "Glasser", "Gordon", "Tian"}
    assert expected.issubset(atlases), f"Missing atlases: {expected - atlases}"


def test_4s256_parcel_count(catalog: SeedCatalog) -> None:
    assert len(catalog.get_seeds(atlas="4S256Parcels")) == 256


def test_4s456_parcel_count(catalog: SeedCatalog) -> None:
    assert len(catalog.get_seeds(atlas="4S456Parcels")) == 456


def test_glasser_parcel_count(catalog: SeedCatalog) -> None:
    assert len(catalog.get_seeds(atlas="Glasser")) == 360


def test_gordon_parcel_count(catalog: SeedCatalog) -> None:
    assert len(catalog.get_seeds(atlas="Gordon")) == 333


def test_tian_parcel_count(catalog: SeedCatalog) -> None:
    assert len(catalog.get_seeds(atlas="Tian")) >= 16


# ---------------------------------------------------------------------------
# Network inference
# ---------------------------------------------------------------------------

def test_network_inference_4s256_vis(catalog: SeedCatalog) -> None:
    vis_seeds = [
        s for s in catalog.get_seeds(atlas="4S256Parcels")
        if s.parcel_label and s.parcel_label.startswith("LH_Vis_")
    ]
    assert vis_seeds, "Expected Vis seeds in 4S256Parcels"
    assert all(s.network == "Vis" for s in vis_seeds)


def test_network_inference_gordon_default(catalog: SeedCatalog) -> None:
    default_seeds = catalog.get_seeds(atlas="Gordon", network="Default")
    assert default_seeds, "Expected Default-network seeds in Gordon"


def test_network_inference_tian_hip(catalog: SeedCatalog) -> None:
    hip_seeds = catalog.get_seeds(atlas="Tian", network="HIP")
    assert hip_seeds, "Expected HIP seeds in Tian atlas"


def test_glasser_network_none(catalog: SeedCatalog) -> None:
    glasser_seeds = catalog.get_seeds(atlas="Glasser")
    # Glasser labels carry no network info → all should be None
    assert all(s.network is None for s in glasser_seeds)


def test_network_inference_4s_region_tagged_label(catalog: SeedCatalog) -> None:
    """``LH_Cont_Par_1`` keeps the base network, not the region tag."""
    seed = catalog.get_seed("atlas-4S256Parcels_parcel-LH_Cont_Par_1")
    assert seed.network == "Cont"
    assert catalog.get_seed("atlas-4S256Parcels_parcel-LH_Default_PFC_2").network == "Default"


def test_network_inference_4s_noncortical_labels(catalog: SeedCatalog) -> None:
    """Dash-style and two-segment 4S subcortical labels carry no network."""
    assert catalog.get_seed("atlas-4S256Parcels_parcel-LH-Pu").network is None
    assert catalog.get_seed("atlas-4S256Parcels_parcel-LH_Hippocampus").network is None


def test_network_inference_4s_cerebellar_region(catalog: SeedCatalog) -> None:
    """``<Struct>_Region<n>`` labels fall back to the structure name."""
    seed = catalog.get_seed("atlas-4S256Parcels_parcel-Cerebellar_Region1")
    assert seed.network == "Cerebellar"


def test_gordon_none_network_token_is_a_network_name(catalog: SeedCatalog) -> None:
    """Gordon ships parcels literally named ``L_None_*``; the token is kept verbatim."""
    seed = catalog.get_seed("atlas-Gordon_parcel-L_None_1")
    assert seed.network == "None"
    assert "None" in catalog.list_networks("Gordon")


# ---------------------------------------------------------------------------
# Deterministic seed IDs
# ---------------------------------------------------------------------------

def test_seed_id_format(catalog: SeedCatalog) -> None:
    seed = catalog.get_seed("atlas-4S256Parcels_parcel-LH_Vis_1")
    assert seed.atlas == "4S256Parcels"
    assert seed.parcel_label == "LH_Vis_1"
    assert seed.parcel_index == 0  # first column


def test_seed_id_stable_across_lookups(catalog: SeedCatalog) -> None:
    sid = "atlas-Gordon_parcel-L_Default_1"
    seed = catalog.get_seed(sid)
    assert seed.id == sid
    assert seed.source == "xcpd_atlas_parcel"


def test_unknown_seed_id_raises(catalog: SeedCatalog) -> None:
    with pytest.raises(KeyError):
        catalog.get_seed("atlas-4S256Parcels_parcel-LH_Vis_999")


# ---------------------------------------------------------------------------
# Custom NIfTI ROIs
# ---------------------------------------------------------------------------

def test_custom_nifti_count(roi_catalog: SeedCatalog) -> None:
    seeds = roi_catalog.get_seeds(source="custom_nifti_roi")
    # Only entries with nifti_path are loaded (2 out of 3)
    assert len(seeds) == 2


def test_custom_nifti_roi_source(roi_catalog: SeedCatalog) -> None:
    seed = roi_catalog.get_seed("custom_nifti-motor_L")
    assert seed.source == "custom_nifti_roi"
    assert seed.name == "Left Motor Cortex"
    assert seed.nifti_path is not None


def test_custom_nifti_relative_path_resolved(roi_catalog: SeedCatalog) -> None:
    seed = roi_catalog.get_seed("custom_nifti-hippocampus")
    # Relative path should be resolved against bids_root
    assert seed.nifti_path is not None
    assert seed.nifti_path.is_absolute()


# ---------------------------------------------------------------------------
# Sphere factory
# ---------------------------------------------------------------------------

def test_sphere_static_factory() -> None:
    s = Seed.sphere("PCC", -6, -52, 26, radius_mm=8)
    assert s.source == "sphere"
    assert s.coords_mm == (-6.0, -52.0, 26.0)
    assert s.radius_mm == 8.0
    assert "PCC" in s.id


def test_sphere_default_radius() -> None:
    s = Seed.sphere("mPFC", 0, 52, -6)
    assert s.radius_mm == 6.0


def test_add_sphere_to_catalog() -> None:
    cat = SeedCatalog(Path("/nonexistent/path"))
    seed = cat.add_sphere("mPFC", 0, 52, -6)
    assert cat.get_seed(seed.id) is seed
    sphere_seeds = cat.get_seeds(source="sphere")
    assert len(sphere_seeds) == 1


def test_add_sphere_idempotent() -> None:
    cat = SeedCatalog(Path("/nonexistent/path"))
    s1 = cat.add_sphere("PCC", -6, -52, 26)
    s2 = cat.add_sphere("PCC", -6, -52, 26)
    assert s1 is s2
    assert len(cat.get_seeds(source="sphere")) == 1


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def test_query_filter(catalog: SeedCatalog) -> None:
    results = catalog.get_seeds(query="LH_Vis")
    assert results
    assert all("Vis" in (s.parcel_label or "") for s in results)


def test_query_filter_is_case_insensitive(catalog: SeedCatalog) -> None:
    assert [s.id for s in catalog.get_seeds(query="lh_vis")] == [
        s.id for s in catalog.get_seeds(query="LH_Vis")
    ]


def test_atlas_filter_exclusive(catalog: SeedCatalog) -> None:
    seeds = catalog.get_seeds(atlas="Gordon")
    assert all(s.atlas == "Gordon" for s in seeds)


def test_network_filter(catalog: SeedCatalog) -> None:
    seeds = catalog.get_seeds(atlas="4S256Parcels", network="Vis")
    assert seeds
    assert all(s.network == "Vis" for s in seeds)


def test_source_filter_is_exclusive(catalog: SeedCatalog) -> None:
    seeds = catalog.get_seeds(source="xcpd_atlas_parcel")
    assert seeds
    assert all(s.source == "xcpd_atlas_parcel" for s in seeds)


def test_nonexistent_atlas_returns_empty(catalog: SeedCatalog) -> None:
    assert catalog.get_seeds(atlas="NonexistentAtlas") == []


# ---------------------------------------------------------------------------
# Graceful degradation
# ---------------------------------------------------------------------------

def test_missing_bids_root_empty_catalog() -> None:
    cat = SeedCatalog(Path("/this/path/does/not/exist"))
    assert cat.get_seeds() == []
    assert cat.list_atlases() == []
    assert cat.list_sources() == []


def test_project_without_xcpd_outputs_is_empty(tmp_path: Path) -> None:
    cat = SeedCatalog(tmp_path)
    assert cat.get_seeds() == []
    assert cat.list_atlases() == []


# ---------------------------------------------------------------------------
# group_by_network
# ---------------------------------------------------------------------------

def test_group_by_network_4s256(catalog: SeedCatalog) -> None:
    grouped = catalog.group_by_network("4S256Parcels")
    assert "Vis" in grouped
    assert any("Som" in k for k in grouped), f"No SomMot-like network in {list(grouped)}"
    assert all(len(v) > 0 for v in grouped.values())


def test_group_by_network_tian(catalog: SeedCatalog) -> None:
    grouped = catalog.group_by_network("Tian")
    assert "HIP" in grouped
    assert "THA" in grouped


def test_group_by_network_collects_unlabelled_seeds(catalog: SeedCatalog) -> None:
    grouped = catalog.group_by_network("4S256Parcels")
    assert "unknown" in grouped
    assert all(s.network is None for s in grouped["unknown"])
    assert grouped["unknown"], "the 4S non-cortical parcels must land in 'unknown'"
    assert list(catalog.group_by_network("Glasser")) == ["unknown"]


def test_group_by_network_is_sorted_by_name(catalog: SeedCatalog) -> None:
    grouped = catalog.group_by_network("4S256Parcels")
    assert list(grouped) == sorted(grouped)


def test_list_networks_gordon(catalog: SeedCatalog) -> None:
    networks = catalog.list_networks("Gordon")
    assert "Default" in networks
    assert isinstance(networks, list)
    assert networks == sorted(networks)


def test_list_networks_tian(catalog: SeedCatalog) -> None:
    networks = catalog.list_networks("Tian")
    assert {"HIP", "THA"} <= set(networks)
    assert networks == sorted(networks)


def test_list_networks_glasser_is_empty(catalog: SeedCatalog) -> None:
    assert catalog.list_networks("Glasser") == []


# ---------------------------------------------------------------------------
# Deterministic file naming
# ---------------------------------------------------------------------------

def test_timeseries_filename_matches_xcpd_naming() -> None:
    assert timeseries_filename("4S256Parcels") == (
        f"{SUBJECT}_{SESSION}_task-rest_space-MNI152NLin6Asym"
        "_atlas-4S256Parcels_stat-mean_timeseries.tsv"
    )
