"""Focused tests for the A1 canonical UI page inventory.

Scope: Track A stage A1 only.  These tests do not import or execute any
Streamlit page, do not start the real app, and do not touch the legacy E2E
suite.

What is proven
--------------
1. Exact custom-navigation recall (id -> source path, no more, no less).
2. Deterministic regeneration (byte-identical; committed payload hash matches).
3. No non-existent source paths.
4. No duplicate identifiers across every inventory section.
5. The legacy untracked ``neuconn_app/utils/04_submit_group_stats.py`` is not a
   runtime page, and the evidence for treating it as a legacy/test-only
   candidate holds.
6. ``argparse`` and non-Streamlit calls never contribute a route.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR_PATH = REPO_ROOT / "script" / "generate_ui_page_inventory.py"
BASELINE_PATH = REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"
BASELINE = BASELINE_PATH
APP_ENTRY = REPO_ROOT / "neuconn_app" / "app.py"

LEGACY_DUPLICATE = REPO_ROOT / "neuconn_app" / "utils" / "04_submit_group_stats.py"
LIVE_GROUP_STATS = (
    REPO_ROOT / "neuconn_app" / "pages_connectivity_submit" / "04_submit_group_stats.py"
)

#: Source trees scanned when looking for references to the legacy duplicate.
#: ``docs/`` is deliberately excluded: documentation may legitimately name the
#: duplicate (the Track A handoff note does), and that is not a runtime or test
#: reference.
EVIDENCE_SCAN_ROOTS = ("script", "neuconn_app", "tests", ".github")
EVIDENCE_SCAN_SUFFIXES = frozenset(
    {".py", ".md", ".toml", ".yaml", ".yml", ".json", ".txt", ".cfg", ".ini", ".sh", ".j2"}
)

#: A3-owned files that legitimately name the duplicate path as a *reviewed
#: exclusion record*, not as a runtime or test reference. Excluded from the A1
#: "no runtime/test reference" evidence scan so the A1 claim stays accurate
#: without editing A3-owned files.
A3_OWNED_EXCLUSION_PATHS = frozenset(
    {
        "script/ui_help_registry.py",
        "neuconn_app/config/ui_help/exception_registry.json",
        "neuconn_app/config/ui_help/ratchet_baseline.json",
        "neuconn_app/config/ui_help/high_risk_actions.json",
        "neuconn_app/config/ui_help/page_registry.json",
    }
)


def _is_a3_owned(path: Path) -> bool:
    try:
        rel = path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return False
    return rel in A3_OWNED_EXCLUSION_PATHS or rel.startswith(
        "neuconn_app/config/ui_help/"
    )

#: The one file under ``neuconn_app/tests`` whose *docstring* names the page by
#: bare filename.  It is not a reference to the utils copy (asserted below).
DOCSTRING_ONLY_MENTION = (
    REPO_ROOT / "neuconn_app" / "tests" / "test_submit_group_stats.py"
)

#: Bare module name of the duplicate, used by the synthetic fixtures.  The
#: path-qualified needles below are the only thing the evidence scan looks for,
#: so a synthetic fixture may reuse the bare filename safely.
_LEGACY_STEM = "04_submit_group_stats"
_LEGACY_NAME = _LEGACY_STEM + ".py"

#: Path-qualified needles that mark a *runtime or test* reference to the utils
#: copy.  A bare-filename mention is not a reference (see
#: :func:`test_reported_test_reference_is_docstring_only`).
LEGACY_REFERENCE_NEEDLES = (
    "utils/" + _LEGACY_STEM,
    "utils." + _LEGACY_STEM,
)

#: Minimal synthetic stand-in for the live group-statistics page.  It carries
#: exactly the two content markers the duplicate classifier keys on, so the
#: classification can be proven without depending on a local-only file.
_SYNTHETIC_LIVE_SOURCE = '''"""Synthetic stand-in for the live group-statistics page."""

MODEL_LAYER = "2x2_mixed"


def _scan_hpc_group_stats():
    return []
'''


def _synthetic_legacy_source() -> str:
    """The legacy-shaped variant of :data:`_SYNTHETIC_LIVE_SOURCE`.

    It drops the documented model layer and the HPC rescan section and carries a
    legacy-only tail line, so it differs from the live page in exactly the ways
    :func:`_assert_duplicate_diverges` classifies on.
    """
    return (
        _SYNTHETIC_LIVE_SOURCE.replace('"2x2_mixed"', '"2x2_legacy"').replace(
            "def _scan_hpc_group_stats", "def _scan_legacy"
        )
        + "\n# legacy-only tail line\n"
    )


def _assert_duplicate_diverges(legacy: Path, live: Path) -> None:
    """Assert that ``legacy`` is a legacy duplicate of ``live``, by content.

    Content-based on purpose: it never consults git state or disk presence
    beyond reading the two files it is given, so the same assertions can be run
    against synthetic ``tmp_path`` fixtures in a fresh clone.
    """
    legacy_source = legacy.read_text(encoding="utf-8")
    live_source = live.read_text(encoding="utf-8")

    assert _sha256(legacy) != _sha256(live), "legacy copy is byte-identical"
    assert len(legacy_source.splitlines()) != len(live_source.splitlines())

    # Concrete behavioural divergence: the legacy copy omits the documented
    # model layer, and lacks the HPC rescan section entirely.
    assert '"2x2_mixed"' in live_source
    assert '"2x2_mixed"' not in legacy_source
    assert "def _scan_hpc_group_stats" in live_source
    assert "def _scan_hpc_group_stats" not in legacy_source


def _reference_offenders(root: Path) -> list[str]:
    """Path-qualified references to the utils copy, under ``root``.

    Shared by the real-repository scan and by the synthetic negative controls so
    that both exercise the same scanner.
    """
    offenders: list[str] = []
    this_file = Path(__file__).resolve()

    for root_name in EVIDENCE_SCAN_ROOTS:
        scan_root = root / root_name
        if not scan_root.is_dir():
            continue
        for path in scan_root.rglob("*"):
            if not path.is_file() or path.suffix not in EVIDENCE_SCAN_SUFFIXES:
                continue
            if path == LEGACY_DUPLICATE or path.resolve() == this_file:
                continue
            if _is_a3_owned(path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for needle in LEGACY_REFERENCE_NEEDLES:
                if needle in text:
                    offenders.append(f"{path}: {needle}")

    return offenders

# ---------------------------------------------------------------------------
# Independently derived expectations (NOT read from the generator)
# ---------------------------------------------------------------------------

EXPECTED_CUSTOM_ROUTES = {
    "custom/data-ingest/compare-series": "neuconn_app/pages_ingest/07_compare_series.py",
    "custom/data-ingest/dashboard": "neuconn_app/pages_ingest/00_ingest_dashboard.py",
    "custom/data-ingest/ingest-guide": "neuconn_app/pages_ingest/08_ingest_guide.py",
    "custom/data-ingest/jobs-history": "neuconn_app/pages_ingest/03_jobs.py",
    "custom/data-ingest/mri-protocol": "neuconn_app/pages_ingest/05_mri_protocol.py",
    "custom/data-ingest/participants": "neuconn_app/pages_ingest/04_participants.py",
    "custom/data-ingest/review-commit": "neuconn_app/pages_ingest/02_review_commit.py",
    "custom/data-ingest/upload-dicom": "neuconn_app/pages_ingest/01_upload.py",
    "custom/data-ingest/verify-identity": "neuconn_app/pages_ingest/06_verify_identity.py",
    "custom/data-qc/anatomical/dimension-table": "neuconn_app/pages_general_qc/03_dimension_table.py",
    "custom/data-qc/anatomical/mark-exclude": "neuconn_app/pages_general_qc/04_exclusion_manager.py",
    "custom/data-qc/anatomical/visual-check": "neuconn_app/pages_general_qc/01_anat_visual_check.py",
    "custom/data-qc/dataset-overview": "neuconn_app/pages_general_qc/00_dataset_overview.py",
    "custom/data-qc/diffusion/visual-check": "neuconn_app/pages_general_qc/06_dwi_visual_check.py",
    "custom/data-qc/field-maps/visual-check": "neuconn_app/pages_general_qc/07_fmap_visual_check.py",
    "custom/data-qc/functional/dimension-table": "neuconn_app/pages_general_qc/03_dimension_table.py",
    "custom/data-qc/functional/mark-exclude": "neuconn_app/pages_general_qc/04_exclusion_manager.py",
    "custom/data-qc/functional/visual-check": "neuconn_app/pages_general_qc/05_func_visual_check.py",
    "custom/data-qc/subject-data": "neuconn_app/pages_general_qc/08_subject_data.py",
    "custom/fmri-analysis/group-level/group-results-viewer": "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
    "custom/fmri-analysis/group-level/results-summary": "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
    "custom/fmri-analysis/group-level/submit-group-statistics": "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py",
    "custom/fmri-analysis/preprocessing/fmri-dashboard": "neuconn_app/pages_fmri/preprocessing/00_fmri_dashboard.py",
    "custom/fmri-analysis/preprocessing/fmriprep-qc-reports": "neuconn_app/pages_fmri/preprocessing/02_qc_reports.py",
    "custom/fmri-analysis/preprocessing/fmriprep-submit": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
    "custom/fmri-analysis/preprocessing/preprocessing-guide": "neuconn_app/pages_fmri/preprocessing/08_preprocessing_guide.py",
    "custom/fmri-analysis/preprocessing/xcp-d-pipeline": "neuconn_app/pages_fmri/preprocessing/06_xcpd_pipeline.py",
    "custom/fmri-analysis/preprocessing/xcp-d-qc-reports": "neuconn_app/pages_fmri/preprocessing/07_xcpd_qc_reports.py",
    "custom/fmri-analysis/subject-level/effective-connectivity": "neuconn_app/pages_fmri/subject_level/03_effective_connectivity.py",
    "custom/fmri-analysis/subject-level/functional-analysis-guide": "neuconn_app/pages_connectivity/00_Functional_Analysis_Guide.py",
    "custom/fmri-analysis/subject-level/local-measures-coverage": "neuconn_app/pages_connectivity_submit/01_local_measures_coverage.py",
    "custom/fmri-analysis/subject-level/local-measures-viewer": "neuconn_app/pages_connectivity/01_fALFF_ReHo.py",
    "custom/fmri-analysis/subject-level/network-viewer": "neuconn_app/pages_connectivity/network_connectivity.py",
    "custom/fmri-analysis/subject-level/seed-connectivity-viewer": "neuconn_app/pages_connectivity/02_Seed_Connectivity.py",
    "custom/fmri-analysis/subject-level/submit-network-connectivity": "neuconn_app/pages_connectivity_submit/03_submit_network_connectivity.py",
    "custom/fmri-analysis/subject-level/submit-seed-connectivity": "neuconn_app/pages_connectivity_submit/02_submit_seed_connectivity.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-dashboard": "neuconn_app/pages_fastsurfer/00_fastsurfer_dashboard.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-upload-t1-prep": "neuconn_app/pages_fastsurfer/01_fastsurfer_upload.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-processing": "neuconn_app/pages_fastsurfer/02_fastsurfer_processing.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-monitoring": "neuconn_app/pages_fastsurfer/03_fastsurfer_monitoring.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-download": "neuconn_app/pages_fastsurfer/04_fastsurfer_download.py",
    "custom/dmri-analysis/preprocessing/fastsurfer-cleanup": "neuconn_app/pages_fastsurfer/05_fastsurfer_cleanup.py",
    "custom/settings": "neuconn_app/pages_settings/settings_page.py",
}

EXPECTED_PLACEHOLDER_IDS = (
    "custom/comparison",
    "custom/data-qc/anatomical/papaya-viewer",
    "custom/data-qc/diffusion/dimension-table",
    "custom/data-qc/diffusion/mark-exclude",
    "custom/data-qc/diffusion/papaya-viewer",
    "custom/data-qc/field-maps/dimension-table",
    "custom/data-qc/field-maps/papaya-viewer",
    "custom/data-qc/functional/papaya-viewer",
    "custom/dmri-analysis/group-level",
    "custom/dmri-analysis/subject-level",
    "custom/fmri-analysis/group-level/graph-theory",
    "custom/fmri-analysis/group-level/roi-analysis",
    "custom/fmri-analysis/group-level/visualization",
    "custom/fmri-analysis/group-level/voxelwise",
    "custom/fmri-analysis/preprocessing/denoising-comparison",
    "custom/fmri-analysis/preprocessing/fmripost-aroma",
    "custom/fmri-analysis/preprocessing/fsl-fix",
    "custom/pipeline-builder",
)

EXPECTED_NATIVE_SLUGS = (
    "General_QC",
    "fMRI",
    "Connectivity",
    "dMRI",
    "Comparison",
    "matrix_demo",
    "Pipeline_Builder",
    "Group_Statistics",
)

EXPECTED_SHARED_RENDERERS = (
    "shared:render_logout_button",
    "shared:render_pipeline_gate_summary",
)

EXPECTED_COUNTS = {
    "custom_routes": 43,
    "custom_unique_source_files": 41,
    "dispatch_sites": 23,
    "native_routes": 0,
    "retired_native_page_modules": 8,
    "placeholder_routes": 18,
    "shared_renderers": 2,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "generate_ui_page_inventory", GENERATOR_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["generate_ui_page_inventory"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator():
    return _load_generator()


@pytest.fixture(scope="module")
def baseline() -> dict:
    assert BASELINE_PATH.is_file(), f"missing committed baseline: {BASELINE_PATH}"
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def _count_dispatch_calls(source: str) -> int:
    tree = ast.parse(source)
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "spec_from_file_location"
    )


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 1. Exact custom-navigation recall
# ---------------------------------------------------------------------------


def test_exact_custom_navigation_recall(baseline: dict) -> None:
    routes = baseline["inventory"]["custom_routes"]
    actual = {route["id"]: route["source_path"] for route in routes}

    missing = sorted(set(EXPECTED_CUSTOM_ROUTES) - set(actual))
    extra = sorted(set(actual) - set(EXPECTED_CUSTOM_ROUTES))
    assert not missing, f"routes missing from inventory: {missing}"
    assert not extra, f"unexpected routes in inventory: {extra}"
    assert actual == EXPECTED_CUSTOM_ROUTES


def test_exact_placeholder_recall(baseline: dict) -> None:
    actual = tuple(route["id"] for route in baseline["inventory"]["placeholder_routes"])
    assert actual == EXPECTED_PLACEHOLDER_IDS


def test_zero_active_native_routes(baseline: dict) -> None:
    """Zero-native policy: no active native routes remain."""
    assert baseline["inventory"]["native_routes"] == []
    assert baseline["inventory"]["counts"]["native_routes"] == 0


def test_retired_native_tombstones_are_recorded_not_dropped(baseline: dict) -> None:
    """8 tombstones; files are DELETED and must not be required to exist."""
    retired = baseline["inventory"]["retired_native_page_modules"]
    assert len(retired) == 8
    slugs = sorted(module["former_url_path"] for module in retired)
    assert slugs == sorted(EXPECTED_NATIVE_SLUGS)
    for module in retired:
        assert module["active"] is False
        assert module["present"] is False
        assert module["kind"] == "retired_native_tombstone"
        assert module["id"].startswith("retired-native:")
        assert module["former_route"] == f"/{module['former_url_path']}"
        assert module["source_path"].startswith("neuconn_app/legacy_pages/")
        assert "DELETED" in module["reason"]
        # The tombstone source file must NOT be required to exist.
        assert not (REPO_ROOT / module["source_path"]).exists()


def test_deleted_retired_files_are_not_hashed_as_inputs(baseline: dict) -> None:
    for entry in baseline["inputs"]:
        assert "legacy_pages" not in entry["path"], entry
        assert entry["path"] != "tests/e2e/fixtures/retired-native-pages.sha256"


def test_exact_shared_renderer_recall(baseline: dict) -> None:
    actual = tuple(
        entry["id"] for entry in baseline["inventory"]["shared_renderers"]
    )
    assert actual == EXPECTED_SHARED_RENDERERS
    for entry in baseline["inventory"]["shared_renderers"]:
        assert entry["reachable_as_route"] is False
        assert entry["review"], "shared renderers must carry an explicit review note"


def test_counts_are_derived_not_provisional(baseline: dict) -> None:
    counts = baseline["inventory"]["counts"]
    for key, expected in EXPECTED_COUNTS.items():
        assert counts[key] == expected, f"{key}: {counts[key]} != {expected}"
    assert counts["custom_routes"] != 765
    assert counts["custom_routes"] != 136


def test_every_dispatch_site_is_accounted_for(baseline: dict) -> None:
    """Recall completeness: no ``spec_from_file_location`` call is dropped."""
    source = APP_ENTRY.read_text(encoding="utf-8")
    call_sites = _count_dispatch_calls(source)
    assert call_sites == EXPECTED_COUNTS["dispatch_sites"]

    sites = baseline["inventory"]["load_sites"]
    assert len(sites) == call_sites
    expanded = sum(site["expanded_routes"] for site in sites)
    assert expanded == EXPECTED_COUNTS["custom_routes"]


def test_option_mismatches_are_empty(baseline: dict) -> None:
    """Every explicit branch label must be a declared sidebar option."""
    assert baseline["inventory"]["option_mismatches"] == []


def test_deep_link_param_recorded(baseline: dict) -> None:
    assert baseline["inventory"]["deep_link_query_params"] == ["ingest_page"]


# ---------------------------------------------------------------------------
# 2. Deterministic regeneration
# ---------------------------------------------------------------------------


def test_regeneration_is_byte_identical(generator) -> None:
    first = generator.generate(REPO_ROOT)
    second = generator.generate(REPO_ROOT)
    assert first == second


def test_committed_baseline_matches_regeneration(generator) -> None:
    committed = BASELINE_PATH.read_text(encoding="utf-8")
    assert committed == generator.generate(REPO_ROOT), (
        "committed baseline is stale; run "
        "'python script/generate_ui_page_inventory.py'"
    )


def test_payload_hash_matches_payload(baseline: dict) -> None:
    payload = {
        key: value
        for key, value in baseline.items()
        if key not in ("environment", "payload_sha256")
    }
    expected = hashlib.sha256(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    assert baseline["payload_sha256"] == expected


def test_recorded_input_hashes_match_disk(baseline: dict) -> None:
    for entry in baseline["inputs"]:
        path = REPO_ROOT / entry["path"]
        assert path.is_file(), f"recorded input missing: {entry['path']}"
        assert _sha256(path) == entry["sha256"], (
            f"input hash drift for {entry['path']}; regenerate the baseline"
        )


def test_generation_command_recorded(baseline: dict) -> None:
    generation = baseline["generation"]
    assert generation["script"] == "script/generate_ui_page_inventory.py"
    assert "generate_ui_page_inventory.py" in generation["command"]
    assert "--check" in generation["check_command"]


# ---------------------------------------------------------------------------
# 3. No non-existent source paths
# ---------------------------------------------------------------------------


def test_no_nonexistent_source_paths(baseline: dict) -> None:
    inventory = baseline["inventory"]
    referenced: set[str] = set()
    for route in inventory["custom_routes"]:
        referenced.add(route["source_path"])
    for route in inventory["native_routes"]:
        referenced.add(route["source_path"])
    for entry in inventory["shared_renderers"]:
        referenced.add(entry["defined_in"])
    referenced.add(inventory["entrypoint"]["source_path"])

    assert referenced, "expected at least one referenced source path"
    missing = sorted(rel for rel in referenced if not (REPO_ROOT / rel).is_file())
    assert not missing, f"inventory references non-existent paths: {missing}"


def test_unreferenced_page_modules_exist(baseline: dict) -> None:
    for rel in baseline["inventory"]["unreferenced_page_modules"]:
        assert (REPO_ROOT / rel).is_file(), f"unreferenced module missing: {rel}"


# ---------------------------------------------------------------------------
# 4. No duplicate identifiers
# ---------------------------------------------------------------------------


def test_no_duplicate_ids(baseline: dict) -> None:
    inventory = baseline["inventory"]
    ids: list[str] = []
    ids.extend(route["id"] for route in inventory["custom_routes"])
    ids.extend(route["id"] for route in inventory["placeholder_routes"])
    ids.extend(route["id"] for route in inventory["native_routes"])
    ids.extend(entry["id"] for entry in inventory["shared_renderers"])

    duplicates = sorted({value for value in ids if ids.count(value) > 1})
    assert not duplicates, f"duplicate inventory identifiers: {duplicates}"


def test_no_duplicate_native_url_paths(baseline: dict) -> None:
    slugs = [route["url_path"] for route in baseline["inventory"]["native_routes"]]
    assert len(slugs) == len(set(slugs))


# ---------------------------------------------------------------------------
# 5. Legacy untracked duplicate exclusion + evidence
# ---------------------------------------------------------------------------


def test_legacy_duplicate_is_not_a_runtime_page(baseline: dict) -> None:
    inventory = baseline["inventory"]
    runtime_paths = {route["source_path"] for route in inventory["custom_routes"]}
    runtime_paths |= {route["source_path"] for route in inventory["native_routes"]}
    runtime_paths |= {
        route.get("source_path")
        for route in inventory["placeholder_routes"]
        if route.get("source_path")
    }

    legacy_rel = "neuconn_app/utils/04_submit_group_stats.py"
    assert legacy_rel not in runtime_paths
    assert not any(path.startswith("neuconn_app/utils/") for path in runtime_paths), (
        "no file under neuconn_app/utils/ may be a runtime page"
    )


def test_legacy_duplicate_differs_from_live_page() -> None:
    """Optional actual-file comparison against the local-only duplicate.

    ``neuconn_app/utils/04_submit_group_stats.py`` is an untracked, local-only
    file that is deliberately never committed, so a fresh clone does not contain
    it.  This comparison is therefore explicitly optional and skips there with a
    named reason; the existence-independent content classification is proven by
    :func:`test_legacy_duplicate_divergence_is_content_based` (synthetic
    fixtures) and the live-page half is proven unconditionally by
    :func:`test_live_group_stats_page_carries_the_documented_model_layer`.
    """
    if not LEGACY_DUPLICATE.is_file():
        pytest.skip(
            "legacy duplicate is an untracked local-only file and is absent "
            "from a fresh clone; synthetic content classification still runs"
        )
    _assert_duplicate_diverges(LEGACY_DUPLICATE, LIVE_GROUP_STATS)


def test_live_group_stats_page_carries_the_documented_model_layer() -> None:
    """The live (tracked) page half of the classification, always checked."""
    assert LIVE_GROUP_STATS.is_file()
    live_source = LIVE_GROUP_STATS.read_text(encoding="utf-8")
    assert '"2x2_mixed"' in live_source
    assert "def _scan_hpc_group_stats" in live_source


def test_legacy_duplicate_divergence_is_content_based(tmp_path: Path) -> None:
    """Classify by content on synthetic fixtures, never by disk/git state.

    The classifier must (a) accept a legacy-shaped copy that really differs from
    the live page and (b) reject a byte-identical copy, so it is a real content
    test rather than a tautology.  This runs identically whether or not the
    local-only duplicate exists on disk.
    """
    legacy = tmp_path / "utils" / _LEGACY_NAME
    live = tmp_path / "pages_connectivity_submit" / _LEGACY_NAME
    legacy.parent.mkdir(parents=True)
    live.parent.mkdir(parents=True)

    legacy.write_text(_synthetic_legacy_source(), encoding="utf-8")
    live.write_text(_SYNTHETIC_LIVE_SOURCE, encoding="utf-8")
    _assert_duplicate_diverges(legacy, live)

    # Negative control: an identical copy is NOT a legacy duplicate.
    identical = tmp_path / "utils" / "identical.py"
    identical.write_text(_SYNTHETIC_LIVE_SOURCE, encoding="utf-8")
    with pytest.raises(AssertionError):
        _assert_duplicate_diverges(identical, live)


def test_legacy_duplicate_classification_is_content_based(tmp_path: Path) -> None:
    """Classify the duplicate by content, not by transient git state.

    The content half is proven on synthetic fixtures (so it survives the file's
    absence from a fresh clone); the reference half is proven on the real
    repository by
    :func:`test_legacy_duplicate_has_no_runtime_or_test_reference`, which is
    existence-independent and always runs.
    """
    legacy = tmp_path / "utils" / _LEGACY_NAME
    live = tmp_path / "pages_connectivity_submit" / _LEGACY_NAME
    legacy.parent.mkdir(parents=True)
    live.parent.mkdir(parents=True)
    legacy.write_text(_synthetic_legacy_source(), encoding="utf-8")
    live.write_text(_SYNTHETIC_LIVE_SOURCE, encoding="utf-8")
    _assert_duplicate_diverges(legacy, live)

    # Reference half: a path-qualified reference to the utils copy is an
    # offender, and a clean tree is not.
    clean_root = tmp_path / "clean"
    (clean_root / "tests").mkdir(parents=True)
    (clean_root / "tests" / "test_ok.py").write_text("x = 1\n", encoding="utf-8")
    assert _reference_offenders(clean_root) == []

    dirty_root = tmp_path / "dirty"
    (dirty_root / "tests").mkdir(parents=True)
    (dirty_root / "tests" / "test_bad.py").write_text(
        "import utils/" + _LEGACY_STEM + "\n", encoding="utf-8"
    )
    offenders = _reference_offenders(dirty_root)
    assert offenders, "a path-qualified reference must be reported"


def test_legacy_duplicate_has_no_runtime_or_test_reference() -> None:
    """No path-qualified reference to the utils copy exists in runtime/test trees.

    Existence-independent: it scans the repository for references, so it holds
    whether or not the local-only duplicate itself is present on disk.
    """
    offenders = _reference_offenders(REPO_ROOT)
    assert not offenders, (
        "found path-qualified references to the legacy duplicate: " + "; ".join(offenders)
    )


def test_reported_test_reference_is_docstring_only() -> None:
    """The handoff's "reported test reference" is a docstring mention, not a load.

    ``neuconn_app/tests/test_submit_group_stats.py`` names the page by bare
    filename in its module docstring but imports only
    ``utils.group_stats_design`` / ``utils.group_stats_validation``.  It never
    imports or dynamically loads any ``04_submit_group_stats`` module.
    """
    assert DOCSTRING_ONLY_MENTION.is_file()
    source = DOCSTRING_ONLY_MENTION.read_text(encoding="utf-8")
    tree = ast.parse(source)

    assert "04_submit_group_stats.py" in source, (
        "expected the bare-filename docstring mention to still exist"
    )

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert not alias.name.startswith("04_submit_group_stats"), (
                    "the docstring-only test now imports the page module"
                )
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "04_submit_group_stats" not in alias.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr != "spec_from_file_location", (
                "the docstring-only test now dynamically loads a page module"
            )

    # Every other bare-filename mention in the runtime/test trees must resolve
    # to the live pages_connectivity_submit copy.
    for root_name in EVIDENCE_SCAN_ROOTS:
        root = REPO_ROOT / root_name
        if not root.is_dir():
            continue
        for path in root.rglob("*.py"):
            if path == LEGACY_DUPLICATE or path.resolve() == Path(__file__).resolve():
                continue
            if _is_a3_owned(path):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if "04_submit_group_stats" not in text:
                continue
            assert "utils/04_submit_group_stats" not in text
            assert "utils.04_submit_group_stats" not in text


# ---------------------------------------------------------------------------
# 6. argparse / non-Streamlit exclusion
# ---------------------------------------------------------------------------


def test_argparse_and_non_streamlit_calls_are_ignored(generator) -> None:
    source = '''
import argparse
import importlib.util
from pathlib import Path

import streamlit as st


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", default="x")
    parser.parse_args()

    not_streamlit = argparse.ArgumentParser()
    not_streamlit.add_argument("--other")

    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(
            "only_page",
            Path(__file__).parent / "pages_x" / "only.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    model = generator.analyze_app_source(source)
    assert [route["id"] for route in model["custom_routes"]] == ["custom/only"]
    assert model["custom_routes"][0]["source_path"] == "neuconn_app/pages_x/only.py"
    assert model["custom_routes"][0]["module_name"] == "only_page"


def test_non_sidebar_widgets_do_not_create_selectors(generator) -> None:
    source = '''
import streamlit as st


def main():
    choice = st.selectbox("Not sidebar", ["A", "B"])
    if choice == "A":
        st.info("no page")
    other = st.sidebar.text_input("Nope")
    st.write(other)


if __name__ == "__main__":
    main()
'''
    model = generator.analyze_app_source(source)
    assert model["custom_routes"] == []
    assert model["placeholder_routes"] == []


# ---------------------------------------------------------------------------
# Native-route evidence validation (A1 reviewer repairs)
# ---------------------------------------------------------------------------


def _good_evidence(generator) -> dict:
    """A minimal zero-native evidence document that must validate cleanly."""
    inventory = _load_json(BASELINE)["inventory"]
    slugs = sorted(
        module["former_url_path"]
        for module in inventory["retired_native_page_modules"]
    )
    routes = [
        {
            "route": f"/{slug}",
            "reachable": False,
            "retired": True,
            "negative_control": False,
            "forbidden_marker": "x",
        }
        for slug in slugs
    ]
    routes.append(
        {
            "route": "/A1NoSuchRouteExists",
            "reachable": False,
            "retired": False,
            "negative_control": True,
            "forbidden_marker": None,
        }
    )
    return {
        "schema_version": generator.EVIDENCE_SCHEMA_VERSION,
        "stage": "A1",
        "policy": "zero_native",
        "status": "passed",
        "streamlit_version": _load_json(BASELINE)["environment"]["streamlit_version"],
        "native_auto_discovery": False,
        "retired_files_present": False,
        "retired_slugs": slugs,
        "routes": routes,
        "main_route_reachable": True,
        "sidebar_nav_link_count": 0,
        "screenshots": [],
        "errors": [],
    }


def _retired_slugs_and_version():
    inventory = _load_json(BASELINE)["inventory"]
    slugs = {
        module["former_url_path"]
        for module in inventory["retired_native_page_modules"]
    }
    version = _load_json(BASELINE)["environment"]["streamlit_version"]
    return slugs, version


def test_good_evidence_validates(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    assert generator._validate_evidence(_good_evidence(generator), slugs, version) == []


def test_stale_status_evidence_is_rejected(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["status"] = "running"
    problems = generator._validate_evidence(document, slugs, version)
    assert any("status" in p for p in problems), problems


def test_incomplete_evidence_is_rejected(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["retired_slugs"] = document["retired_slugs"][:-1]
    problems = generator._validate_evidence(document, slugs, version)
    assert any("retired slugs" in p for p in problems), problems


def test_reachable_retired_route_evidence_is_rejected(generator) -> None:
    """A stale PASS claiming a retired route is reachable must be rejected."""
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    for route in document["routes"]:
        if route["retired"]:
            route["reachable"] = True
            break
    problems = generator._validate_evidence(document, slugs, version)
    assert any("RETIRED route as reachable" in p for p in problems), problems


def test_reachable_negative_control_evidence_is_rejected(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    for route in document["routes"]:
        if route["negative_control"]:
            route["reachable"] = True
    problems = generator._validate_evidence(document, slugs, version)
    assert any("negative control" in p for p in problems), problems


def test_streamlit_version_drift_in_evidence_is_rejected(generator) -> None:
    inventory = _load_json(BASELINE)["inventory"]
    slugs = {route["url_path"] for route in inventory["native_routes"]}

    document = _good_evidence(generator)
    document["streamlit_version"] = "0.0.0"
    problems = generator._validate_evidence(document, slugs, "1.51.0")
    assert any("streamlit_version" in p for p in problems), problems


def test_unrelated_screenshot_entries_are_rejected(generator) -> None:
    """Unrelated/historical artifacts must never enter committed evidence."""
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["status"] = "failed"
    document["screenshots"] = [
        {
            "name": "tests_e2e_test_a4_mechanics.py_test_viewport_is_headless_1920x1080_chromium.png",
            "bytes": 27537,
        }
    ]
    problems = generator._validate_evidence(document, slugs, version)
    assert any("non-probe-owned screenshot" in p for p in problems), problems


def test_passing_evidence_with_failure_captures_is_rejected(generator) -> None:
    """A passing run must record no failure screenshots."""
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["status"] = "passed"
    document["screenshots"] = [{"name": "a1-retired-matrix_demo.png", "bytes": 1024}]
    problems = generator._validate_evidence(document, slugs, version)
    assert any("must record none" in p for p in problems), problems


def test_passing_evidence_with_no_screenshots_validates(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["status"] = "passed"
    document["screenshots"] = []
    assert generator._validate_evidence(document, slugs, version) == []


def test_running_status_cannot_carry_old_screenshots(generator) -> None:
    """A run in progress must not inherit historical captures."""
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["status"] = "running"
    document["screenshots"] = [{"name": "a1-stale.png", "bytes": 10}]
    problems = generator._validate_evidence(document, slugs, version)
    assert any("status" in p for p in problems), problems


def test_evidence_with_errors_is_rejected(generator) -> None:
    slugs, version = _retired_slugs_and_version()
    document = _good_evidence(generator)
    document["errors"] = ["boom"]
    problems = generator._validate_evidence(document, slugs, version)
    assert any("errors" in p for p in problems), problems


# ---------------------------------------------------------------------------
# Native-page privacy metadata (A1 reviewer repairs)
# ---------------------------------------------------------------------------


def test_native_static_notes_never_store_raw_paths(generator) -> None:
    inventory = _load_json(BASELINE)["inventory"]
    for route in inventory["native_routes"]:
        notes = route["static_notes"]
        assert "hardcoded_absolute_paths" not in notes, route["id"]
        assert isinstance(notes["hardcoded_absolute_path_count"], int)
        assert isinstance(notes["has_hardcoded_absolute_paths"], bool)


def test_retired_files_are_deleted() -> None:
    """The retired modules and their directory must no longer exist."""
    assert not (REPO_ROOT / "neuconn_app" / "legacy_pages").exists()
    assert not (
        REPO_ROOT / "tests" / "e2e" / "fixtures" / "retired-native-pages.sha256"
    ).exists()


def test_static_notes_helper_tolerates_missing_files(generator) -> None:
    """Tombstones reference deleted files; analysis must not crash."""
    notes = generator._native_page_static_notes(
        REPO_ROOT / "neuconn_app" / "legacy_pages" / "05_matrix_demo.py"
    )
    assert isinstance(notes, dict)
    assert notes["hardcoded_absolute_path_count"] == 0
    assert notes["has_hardcoded_absolute_paths"] is False
    assert notes["reads_derivatives"] is False


def test_committed_evidence_validates_against_generator(generator) -> None:
    evidence_path = (
        REPO_ROOT / "docs" / "developer" / "ui-native-route-evidence.json"
    )
    if not evidence_path.is_file():
        pytest.skip("no committed native-route evidence artifact")
    slugs, version = _retired_slugs_and_version()
    document = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert generator._validate_evidence(document, slugs, version) == []
    source = '''
import importlib.util
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(module_name, page_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


# ---------------------------------------------------------------------------
# Fail-closed AST negative tests (A1 reviewer repairs)
# ---------------------------------------------------------------------------


def _analyze(generator, body: str):
    return generator.analyze_app_source(body)


def test_unsupported_import_module_dispatch_is_rejected(generator) -> None:
    source = '''
import importlib
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        module = importlib.import_module("pages_x.only")
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError, match="unsupported dispatch idiom"):
        _analyze(generator, source)


def test_unsupported_runpy_dispatch_is_rejected(generator) -> None:
    source = '''
import runpy
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        runpy.run_path("pages_x/only.py")


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError, match="unsupported dispatch idiom"):
        _analyze(generator, source)


def test_allowed_entrypoint_router_is_accepted(generator) -> None:
    """The single default authenticated hidden router shell must be accepted."""
    source = """
import streamlit as st


def _bootstrap():
    require_login()


def main():
    _bootstrap()
    st.write("x")


if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="NeuConn", icon="x", default=True)],
        position="hidden",
    ).run()
"""
    model = generator.analyze_app_source(source)
    assert model["entrypoint_router"]["present"] is True
    assert model["entrypoint_router"]["is_additional_native_route"] is False
    assert model["custom_routes"] == []


@pytest.mark.parametrize(
    "router",
    [
        'st.navigation([st.Page(main, default=True), st.Page(main, title="B")], position="hidden").run()',
        'st.navigation([st.Page(main, default=True)], position="sidebar").run()',
        'st.navigation([st.Page(main, title="A")], position="hidden").run()',
        'st.navigation([st.Page(other, default=True)], position="hidden").run()',
    ],
)
def test_non_conforming_entrypoint_router_is_rejected(generator, router) -> None:
    source = f"""
import streamlit as st


def main():
    st.write("x")


def other():
    st.write("y")


if __name__ == "__main__":
    {router}
"""
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


def test_router_without_bootstrap_call_is_rejected(generator) -> None:
    """The default page must be authenticated: main() must call _bootstrap."""
    source = """
import streamlit as st


def _bootstrap():
    require_login()


def main():
    st.write("x")


if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="N", icon="x", default=True)],
        position="hidden",
    ).run()
"""
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


def test_router_without_run_is_rejected(generator) -> None:
    """st.navigation(...) alone registers pages but never executes one."""
    source = """
import streamlit as st


def _bootstrap():
    require_login()


def main():
    _bootstrap()
    st.write("x")


if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="N", icon="x", default=True)],
        position="hidden",
    )
"""
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


def test_router_with_non_default_page_is_rejected(generator) -> None:
    source = """
import streamlit as st


def _bootstrap():
    require_login()


def main():
    _bootstrap()
    st.write("x")


if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="N", icon="x")],
        position="hidden",
    ).run()
"""
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


def test_allowed_router_requires_bootstrap_and_run(generator) -> None:
    """The exactly-one accepted idiom needs both _bootstrap and .run()."""
    source = """
import streamlit as st


def _bootstrap():
    require_login()


def main():
    _bootstrap()
    st.write("x")


if __name__ == "__main__":
    st.navigation(
        [st.Page(main, title="N", icon="x", default=True)],
        position="hidden",
    ).run()
"""
    model = generator.analyze_app_source(source)
    assert model["entrypoint_router"]["present"] is True


def test_router_outside_main_block_is_rejected(generator) -> None:
    source = """
import streamlit as st


def main():
    st.write("x")


st.navigation([st.Page(main, default=True)], position="hidden").run()
"""
    with pytest.raises(generator.InventoryError):
        generator.analyze_app_source(source)


def test_real_app_records_the_entrypoint_router(baseline: dict) -> None:
    router = baseline["inventory"]["entrypoint_router"]
    assert router["present"] is True
    assert router["mpa_version"] == "v2"
    assert router["pages_directory_ignored"] is True
    assert router["is_additional_native_route"] is False
    assert baseline["inventory"]["counts"]["native_routes"] == 0


def test_unsupported_st_page_dispatch_is_rejected(generator) -> None:
    source = '''
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        st.Page("pages_x/only.py")


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError, match="unsupported dispatch idiom"):
        _analyze(generator, source)


def test_non_importlib_util_owner_is_rejected(generator) -> None:
    source = '''
import streamlit as st


class Fake:
    class util:
        @staticmethod
        def spec_from_file_location(name, path):
            return None


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = Fake.util.spec_from_file_location("only", "pages_x/only.py")
        module = None
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)


def test_dispatch_without_render_pairing_is_rejected(generator) -> None:
    source = '''
import importlib.util
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(
            "only", "pages_x/only.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError, match="module.render"):
        _analyze(generator, source)


def test_match_case_dispatch_is_not_modelled(generator) -> None:
    """A match/case dispatch is not a supported idiom and must not be silently
    treated as an accounted dispatch."""
    source = '''
import importlib.util
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    match category:
        case "Only":
            spec = importlib.util.spec_from_file_location(
                "only", "pages_x/only.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)


def test_non_equality_branch_is_not_a_navigation_branch(generator) -> None:
    source = '''
import importlib.util
import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category in ("Only",):
        spec = importlib.util.spec_from_file_location(
            "only", "pages_x/only.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)


def test_sidebar_alias_is_not_a_navigation_selector(generator) -> None:
    source = '''
import importlib.util
import streamlit as st

side = st.sidebar


def main():
    category = side.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(
            "only", "pages_x/only.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)


def test_unresolved_selector_options_are_rejected(generator) -> None:
    source = '''
import importlib.util
import streamlit as st


def main():
    options = compute_options()
    category = st.sidebar.radio("Select Category:", options, key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(
            "only", "pages_x/only.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    # Selector options cannot be resolved statically; fail closed rather than
    # inventing routes for an unknown option set.
    with pytest.raises(generator.InventoryError, match="selector options"):
        _analyze(generator, source)


def test_utils_page_source_is_rejected(generator) -> None:
    source = '''
import importlib.util
from pathlib import Path

import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["Only"], key="main_category")
    if category == "Only":
        spec = importlib.util.spec_from_file_location(
            "only", Path(__file__).parent / "utils" / "only.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError, match="utils/"):
        _analyze(generator, source)


def test_deferred_branch_gap_fails_closed(generator) -> None:
    """A deferred dispatch bound only in an unreachable branch must not vanish."""
    source = '''
import importlib.util
from pathlib import Path

import streamlit as st


def main():
    category = st.sidebar.radio("Select Category:", ["A", "B"], key="main_category")
    if category == "A":
        page_path = Path(__file__).parent / "pages_x" / "a.py"
        module_name = "a"
    spec = importlib.util.spec_from_file_location(module_name, page_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)


def test_empty_dict_dispatch_is_rejected(generator) -> None:
    source = '''
import importlib.util
from pathlib import Path

import streamlit as st


def main():
    modules = {}
    page = st.sidebar.selectbox("Page:", ["Only"], key="page")
    module_name, filename = modules[page]
    spec = importlib.util.spec_from_file_location(
        module_name, Path(__file__).parent / "pages_x" / filename
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.render()


if __name__ == "__main__":
    main()
'''
    with pytest.raises(generator.InventoryError):
        _analyze(generator, source)
