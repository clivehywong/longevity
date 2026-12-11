"""Focused tests for the A2 AST user-facing-string scanner.

Detector-evading fixtures are assembled from parts so this file does not trip
the source privacy gate it exercises.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCANNER_PATH = REPO_ROOT / "script" / "scan_user_facing_strings.py"
BASELINE = REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"
HANDOFF = REPO_ROOT / "docs" / "developer" / "a2-user-facing-string-findings.json"

REAL_SUBJECT_ID = "sub-" + "0" + "57"
ABS_HOME = "/" + "home" + "/" + "someuser" + "/"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def scanner():
    return _load_module("scan_user_facing_strings", SCANNER_PATH)


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def test_extracts_display_call_strings(scanner) -> None:
    source = (
        "import streamlit as st\n"
        'st.title("Hello")\n'
        'st.sidebar.radio("Pick", ["A", "B"])\n'
        'st.button("Go", help="Hint")\n'
    )
    texts = {
        entry["text"]
        for entry in scanner.extract_user_facing_strings(source, origin="t.py")
    }
    assert {"Hello", "Pick", "A", "B", "Go", "Hint"} <= texts


def test_ignores_non_display_calls(scanner) -> None:
    source = (
        "import streamlit as st\n"
        'st.session_state["k"] = "not user facing"\n'
        'some_helper("also not user facing")\n'
    )
    assert scanner.extract_user_facing_strings(source, origin="t.py") == []


def test_extracts_fstring_static_parts(scanner) -> None:
    source = (
        "import streamlit as st\n"
        'st.info(f"Subject {subject_id} ready")\n'
    )
    texts = [
        e["text"]
        for e in scanner.extract_user_facing_strings(source, origin="t.py")
    ]
    assert "Subject " in texts
    assert " ready" in texts


def test_syntax_error_fails_closed(scanner) -> None:
    """A3 requires fail-closed: a syntax error must never scan as clean."""
    with pytest.raises(scanner.ScanError):
        scanner.extract_user_facing_strings("def (:", origin="t.py")


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def test_scan_source_flags_real_id_in_help_text(scanner, tmp_path: Path) -> None:
    source = (
        "import streamlit as st\n"
        f'st.text_input("Subject", help="e.g. {REAL_SUBJECT_ID}")\n'
    )
    path = tmp_path / "page.py"
    path.write_text(source, encoding="utf-8")
    findings = scanner.scan_source(path)
    assert any(f["rule"] == "real_subject_id" for f in findings)


def test_scan_source_flags_absolute_path(scanner, tmp_path: Path) -> None:
    source = (
        "import streamlit as st\n"
        f'st.caption("Config at {ABS_HOME}proj")\n'
    )
    path = tmp_path / "page.py"
    path.write_text(source, encoding="utf-8")
    findings = scanner.scan_source(path)
    assert any(f["rule"] == "absolute_user_path" for f in findings)


def test_synthetic_ids_are_not_flagged(scanner, tmp_path: Path) -> None:
    source = (
        "import streamlit as st\n"
        'st.caption("e.g. sub-901 / ses-01")\n'
    )
    path = tmp_path / "page.py"
    path.write_text(source, encoding="utf-8")
    assert scanner.scan_source(path) == []


# ---------------------------------------------------------------------------
# Report / handoff
# ---------------------------------------------------------------------------


def test_report_covers_a1_canonical_sources(scanner) -> None:
    """The scope is A1 pages/renderers PLUS A3 reviewed shared helpers."""
    report = scanner.build_report(REPO_ROOT)
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    inventory = baseline["inventory"]
    a1_expected = {
        route["source_path"] for route in inventory["custom_routes"]
    }
    a1_expected |= {route["source_path"] for route in inventory["native_routes"]}
    a1_expected |= {entry["defined_in"] for entry in inventory["shared_renderers"]}

    helpers = set(scanner.a3_shared_helper_sources(REPO_ROOT))
    assert len(helpers) == 5, sorted(helpers)

    assert set(report["scope"]["a1_canonical_sources"]) == a1_expected
    assert set(report["scope"]["a3_shared_helper_sources"]) == helpers
    assert set(report["scope"]["canonical_sources"]) == (a1_expected | helpers)
    assert set(report["scope"]["scanned_sources"]) == (a1_expected | helpers)
    assert len(a1_expected) == 34
    assert len(report["scope"]["canonical_sources"]) == 39
    assert report["scope"]["includes_native_pages"] is True
    assert report["scope"]["includes_a3_shared_helpers"] is True
    assert report["policy"]["allowlist_applied"] is False
    assert report["policy"]["owner"] == "A3"


def test_a3_helper_sources_fail_closed_when_registry_missing(scanner, tmp_path) -> None:
    """A missing or empty A3 registry must fail closed, not narrow the scope."""
    with pytest.raises(scanner.ScanError):
        scanner.a3_shared_helper_sources(tmp_path)

    registry_dir = tmp_path / "neuconn_app" / "config" / "ui_help"
    registry_dir.mkdir(parents=True)
    (registry_dir / "page_registry.json").write_text(
        json.dumps({"shared_helpers": []}), encoding="utf-8"
    )
    with pytest.raises(scanner.ScanError):
        scanner.a3_shared_helper_sources(tmp_path)


def test_report_is_deterministic(scanner) -> None:
    first = scanner.build_report(REPO_ROOT)
    second = scanner.build_report(REPO_ROOT)
    assert first == second


def test_committed_handoff_matches_report(scanner) -> None:
    assert HANDOFF.is_file(), "run script/scan_user_facing_strings.py"
    committed = json.loads(HANDOFF.read_text(encoding="utf-8"))
    fresh = scanner.build_report(REPO_ROOT)
    assert committed == fresh, "A2 handoff is stale; regenerate it"


def test_handoff_reports_legacy_findings_without_allowlisting(scanner, tmp_path) -> None:
    report = scanner.build_report(REPO_ROOT)
    # Track B fMRI/HPC B1 resolved the last registered legacy finding, so the
    # committed report is now empty. The scanner must still report a legacy
    # finding whenever one exists, with no allowlist mechanism.
    assert report["summary"]["total_findings"] == 0
    assert report["findings"] == []

    legacy = tmp_path / "legacy_page.py"
    legacy.write_text(
        "import streamlit as st\n"
        f'st.caption("example participant {REAL_SUBJECT_ID}")\n',
        encoding="utf-8",
    )
    findings = scanner.scan_source(legacy)
    assert findings, "a legacy real-range ID must still be reported"
    for finding in findings:
        assert finding["path"]
        assert finding["rule"]
        assert finding["call"].startswith("st.")
