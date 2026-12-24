"""Static and registry-level guarantees for the FastSurfer workflow pages.

These tests never start the app.  They prove that:

* every actionable widget on the six pages and the new navigation selectbox
  carries a literal ``help=ui_help.resolve_tooltip("<key>")`` and a literal
  ``key=``;
* no label mixes two risk families and every high-risk control's attached
  canonical key equals the key the registry derives;
* the helper module creates no widget at all;
* the regenerated registries, the page inventory and the privacy gates pass;
* the ratchet baseline did not grow.
"""

from __future__ import annotations

import ast
import collections
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app", REPO_ROOT / "script"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import ui_help_registry as registry  # noqa: E402
from utils import ui_help  # noqa: E402

PAGES_DIR = REPO_ROOT / "neuconn_app" / "pages_fastsurfer"
PAGE_FILES = sorted(PAGES_DIR.glob("*.py"))
HELPER = REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_ui_helpers.py"
APP = REPO_ROOT / "neuconn_app" / "app.py"
DOC = REPO_ROOT / "docs" / "user" / "workflows" / "fastsurfer-act-hsvs.md"

ACTIONABLE = registry.ACTIONABLE_WIDGETS
NEW_ROUTE_IDS = (
    "custom/dmri-analysis/preprocessing/fastsurfer-dashboard",
    "custom/dmri-analysis/preprocessing/fastsurfer-upload-t1-prep",
    "custom/dmri-analysis/preprocessing/fastsurfer-processing",
    "custom/dmri-analysis/preprocessing/fastsurfer-monitoring",
    "custom/dmri-analysis/preprocessing/fastsurfer-download",
    "custom/dmri-analysis/preprocessing/fastsurfer-cleanup",
)


@pytest.fixture(scope="module")
def controls():
    return registry.discover_controls(REPO_ROOT)


def _widget_calls(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ACTIONABLE:
            yield node, func


def _help_node(call):
    for keyword in call.keywords:
        if keyword.arg == "help":
            return keyword.value
    return None


def _key_node(call):
    for keyword in call.keywords:
        if keyword.arg == "key":
            return keyword.value
    return None


# ---------------------------------------------------------------------------
# Widget shape
# ---------------------------------------------------------------------------


def test_the_six_pages_exist():
    names = {path.name for path in PAGE_FILES}
    assert names == {
        "__init__.py",
        "00_fastsurfer_dashboard.py",
        "01_fastsurfer_upload.py",
        "02_fastsurfer_processing.py",
        "03_fastsurfer_monitoring.py",
        "04_fastsurfer_download.py",
        "05_fastsurfer_cleanup.py",
    }


@pytest.mark.parametrize("path", [p for p in PAGE_FILES if p.name != "__init__.py"])
def test_every_page_exposes_the_render_contract(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
    }
    assert "render" in functions
    source = path.read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in source
    assert "render()" in source.split('if __name__ == "__main__":')[-1]


@pytest.mark.parametrize("path", [p for p in PAGE_FILES if p.name != "__init__.py"])
def test_every_widget_has_a_literal_canonical_help_and_key(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    seen = []
    for call, func in _widget_calls(tree):
        help_node = _help_node(call)
        assert help_node is not None, (path.name, call.lineno, func.attr)
        assert isinstance(help_node, ast.Call), (path.name, call.lineno)
        inner = help_node.func
        assert isinstance(inner, ast.Attribute) and inner.attr == "resolve_tooltip"
        assert isinstance(inner.value, ast.Name) and inner.value.id == "ui_help"
        assert len(help_node.args) == 1
        argument = help_node.args[0]
        assert isinstance(argument, ast.Constant) and isinstance(argument.value, str)
        assert ui_help.has(argument.value), argument.value

        key_node = _key_node(call)
        assert key_node is not None, (path.name, call.lineno)
        assert isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)
        seen.append(key_node.value)
    assert seen, path.name
    duplicates = [key for key, count in collections.Counter(seen).items() if count > 1]
    assert not duplicates, (path.name, duplicates)


def test_the_new_navigation_selectbox_is_canonical():
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    found = False
    for call, func in _widget_calls(tree):
        key_node = _key_node(call)
        if key_node is None or getattr(key_node, "value", None) != "dmri_fs_page":
            continue
        found = True
        help_node = _help_node(call)
        assert isinstance(help_node, ast.Call)
        assert help_node.func.attr == "resolve_tooltip"
        assert help_node.args[0].value == "control.navigate_to_page"
        labels = [node for node in call.args]
        assert labels and isinstance(labels[0], ast.Constant)
        assert labels[0].value == "Preprocessing:"
    assert found


def test_the_helper_module_creates_no_widget():
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    for call, func in _widget_calls(tree):
        raise AssertionError(f"helper module creates a widget: {func.attr}")


# ---------------------------------------------------------------------------
# Registry agreement
# ---------------------------------------------------------------------------


def _our_controls(controls):
    return [
        control
        for control in controls
        if control.source.startswith("neuconn_app/pages_fastsurfer/")
        or (control.source == "neuconn_app/app.py" and control.key == "dmri_fs_page")
    ]


def test_every_new_control_has_canonical_help(controls):
    ours = _our_controls(controls)
    assert len(ours) > 100
    for control in ours:
        assert control.attached_canonical_key is not None, control.anchor()
        assert ui_help.has(control.attached_canonical_key), control.anchor()


def test_no_new_control_mixes_two_risk_families(controls):
    for control in _our_controls(controls):
        assert len(control.risk_families) <= 1, (
            control.anchor(),
            control.risk_families,
        )


def test_high_risk_controls_agree_with_the_registry(controls):
    for control in _our_controls(controls):
        if not control.risk_families:
            continue
        assert control.canonical_help_key == control.attached_canonical_key, (
            control.anchor(),
            control.canonical_help_key,
            control.attached_canonical_key,
        )


def test_the_expected_high_risk_labels_are_registered(controls):
    labels = {
        control.label: control.canonical_help_key
        for control in _our_controls(controls)
        if control.risk_families
    }
    assert labels["Approve FastSurfer geometry"] == "gating.approve_fastsurfer_input"
    assert labels["Approve FastSurfer identity"] == "gating.approve_fastsurfer_input"
    assert (
        labels["Approve FastSurfer single-run exception"]
        == "gating.approve_fastsurfer_input"
    )
    assert labels["Approve FastSurfer pilot include"] == "gating.approve_fastsurfer_input"
    assert labels["Revoke FastSurfer approval"] == "gating.revoke_fastsurfer_approval"
    assert labels["Submit T1 prep job"] == "side_effect.submit_hpc_job"
    assert labels["Submit selected FastSurfer actions"] == "side_effect.submit_hpc_job"
    assert labels["Upload T1 runs to HPC"] == "side_effect.upload_to_hpc"
    assert labels["Download verified outputs from HPC"] == "side_effect.download_from_hpc"
    assert labels["Scan HPC resources"] == "side_effect.scan_hpc"
    assert labels["Clean up HPC work files"] == "destructive.remove_remote_files"


def test_new_key_rules_are_prepended(controls):
    patterns = [pattern for pattern, _key in registry.KEY_RULES]
    assert patterns[0] == r"^approve fastsurfer\b"
    assert patterns[1] == r"^revoke fastsurfer\b"


def test_page_metadata_exists_for_every_new_route():
    for route_id in NEW_ROUTE_IDS:
        entry = registry.PAGE_METADATA[route_id]
        assert entry["documentation_key"] == "page.fastsurfer"
        assert entry["purpose"]
        assert entry["inputs"]
        assert entry["outputs"]
        assert entry["side_effects"]
        assert entry["side_effects"] != ["none; read-only"]


def test_page_metadata_is_distinct_per_page():
    seen = set()
    for route_id in NEW_ROUTE_IDS:
        entry = registry.PAGE_METADATA[route_id]
        fingerprint = (
            entry["purpose"],
            tuple(entry["inputs"]),
            tuple(entry["outputs"]),
            tuple(entry["side_effects"]),
        )
        assert fingerprint not in seen, route_id
        seen.add(fingerprint)



#: Every non-high-risk button that mutates local FastSurfer state or a remote
#: lock, with the canonical key its ``help=`` must carry.  ``Reset stuck
#: cleaning flag`` exists on two pages, so eight labels cover nine buttons.
MUTATING_BUTTON_HELP = {
    "Record FastSurfer image target": "side_effect.write_fastsurfer_local_state",
    "Record FastSurfer capability evidence": "side_effect.write_fastsurfer_local_state",
    "Create FastSurfer run record": "side_effect.write_fastsurfer_local_state",
    "Reset stuck cleaning flag": "side_effect.write_fastsurfer_local_state",
    "Register new FastSurfer attempt": "side_effect.write_fastsurfer_local_state",
    "Void unconfirmed submission record": "side_effect.void_fastsurfer_unconfirmed",
    "Void absent T1 prep record": "side_effect.void_fastsurfer_unconfirmed",
    "Release stale FastSurfer lock": "side_effect.release_fastsurfer_remote_lock",
}


def test_mutating_buttons_carry_their_truthful_canonical_help(controls):
    """Each mutating button must name what it really writes or releases."""

    ours = _our_controls(controls)
    found = {}
    for control in ours:
        if control.widget != "button" or control.label not in MUTATING_BUTTON_HELP:
            continue
        expected = MUTATING_BUTTON_HELP[control.label]
        found[control.label] = found.get(control.label, 0) + 1
        assert control.attached_canonical_key == expected, control.anchor()
        assert ui_help.has(expected), expected
        # A tooltip that added a risk word would silently reclassify the button.
        assert control.risk_families == (), (control.anchor(), control.risk_families)
        assert len(control.risk_families) <= 1
    assert set(found) == set(MUTATING_BUTTON_HELP), sorted(set(MUTATING_BUTTON_HELP) - set(found))
    assert found["Reset stuck cleaning flag"] == 2
    assert sum(found.values()) == 9


def test_the_new_mutating_help_keys_are_risk_free_and_documented():
    for key in (
        "side_effect.write_fastsurfer_local_state",
        "side_effect.void_fastsurfer_unconfirmed",
        "side_effect.release_fastsurfer_remote_lock",
    ):
        assert ui_help.has(key), key
        tooltip = ui_help.resolve_tooltip(key)
        assert "docs/" not in tooltip
        assert "http" not in tooltip
        assert "](" not in tooltip
        assert "docs/user/workflows/fastsurfer-act-hsvs.md" in ui_help.resolve_documentation(key)
        families = {
            family
            for family, patterns in registry.compiled_risk_patterns().items()
            if any(pattern.search(tooltip) for pattern in patterns)
        }
        assert families == set(), (key, sorted(families))


def test_the_fastsurfer_high_risk_set_is_unchanged(controls):
    """The 30 audited high-risk FastSurfer controls must not grow."""

    ours = [c for c in controls if c.source.startswith("neuconn_app/pages_fastsurfer/")]
    high_risk = [c for c in ours if c.risk_families]
    assert len(high_risk) == 30, sorted(c.label for c in high_risk)

# ---------------------------------------------------------------------------
# Generated artefacts and gates
# ---------------------------------------------------------------------------


def _run(args):
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )


def test_registry_check_passes():
    result = _run(["script/ui_help_registry.py", "--check"])
    assert result.returncode == 0, result.stdout + result.stderr


def test_page_inventory_check_passes():
    result = _run(["script/generate_ui_page_inventory.py", "--check"])
    assert result.returncode == 0, result.stdout + result.stderr


def test_user_facing_string_gate_passes():
    result = _run(["script/scan_user_facing_strings.py", "--gate"])
    assert result.returncode == 0, result.stdout + result.stderr


def test_privacy_scan_is_clean_for_every_new_file():
    result = _run(
        [
            "script/privacy_scan.py",
            "--gate",
            "--paths",
            "neuconn_app/pages_fastsurfer",
            "neuconn_app/utils/fastsurfer_ui_helpers.py",
            "neuconn_app/utils/ui_help.py",
            "neuconn_app/app.py",
            "script/ui_help_registry.py",
            str(DOC.relative_to(REPO_ROOT)),
            "tests/test_fastsurfer_ui_helpers.py",
            "tests/test_fastsurfer_ui_pages_unit.py",
            "tests/test_fastsurfer_ui_registry.py",
            "tests/e2e/fastsurfer_e2e_app.py",
            "tests/e2e/test_fastsurfer_workflow.py",
        ]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 finding(s)" in result.stdout


def test_the_page_registry_contains_every_new_route():
    document = json.loads(
        (REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "page_registry.json").read_text(
            encoding="utf-8"
        )
    )
    pages = {page["id"]: page for page in document["pages"]}
    for route_id in NEW_ROUTE_IDS:
        assert route_id in pages
        assert pages[route_id]["documentation_key"] == "page.fastsurfer"
        assert pages[route_id]["metadata_scope"] == "page_specific"


def test_the_ratchet_baseline_did_not_grow():
    # Hermetic literal pins: never call ``git show`` here.  CI checks out with
    # actions/checkout default fetch-depth=1 (no base commit object), and
    # exported source archives have no ``.git`` directory at all.
    baseline = json.loads(
        (REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "ratchet_baseline.json").read_text(
            encoding="utf-8"
        )
    )
    expected_current = {
        "actionable_control_help": 16,
        "canonical_text": 1,
        "high_risk_documentation": 0,
        "page_documentation": 0,
        "privacy": 0,
    }
    assert baseline["current"] == expected_current
    assert baseline["exception_id_digest"] == (
        "3a39869fc7a832b6e4cdc4ce9f5be5f6d500df59907c34aabd488a5fc6192878"
    )
    assert len(baseline["history"]) == 25
    assert baseline["history"][-1]["counts"] == baseline["current"]

    exceptions = json.loads(
        (REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "exception_registry.json").read_text(
            encoding="utf-8"
        )
    )
    assert baseline["current"] == exceptions["ratchet_limits"]


def test_fastsurfer_tests_do_not_require_git_history():
    tests_dir = REPO_ROOT / "tests"
    offenders = []
    self_path = Path(__file__).resolve()
    for path in sorted(tests_dir.glob("test_fastsurfer*.py")):
        if path.resolve() == self_path:
            continue
        text = path.read_text(encoding="utf-8")
        if "git show" in text or '"git"' in text or "'git'" in text:
            offenders.append(path.name)
    assert offenders == [], offenders


def test_the_new_canonical_keys_are_privacy_and_style_clean():
    for key in (
        "page.fastsurfer",
        "gating.approve_fastsurfer_input",
        "gating.revoke_fastsurfer_approval",
    ):
        tooltip = ui_help.resolve_tooltip(key)
        assert "docs/" not in tooltip
        assert "http" not in tooltip
        assert "](" not in tooltip
        assert "docs/" in ui_help.resolve_documentation(key)


def test_the_user_guide_documents_the_six_pages_and_the_navigation():
    text = DOC.read_text(encoding="utf-8")
    for label in (
        "FastSurfer Dashboard",
        "FastSurfer Upload & T1 Prep",
        "FastSurfer Processing",
        "FastSurfer Monitoring",
        "FastSurfer Download",
        "FastSurfer Cleanup",
    ):
        assert label in text
    assert "dMRI Analysis" in text
    assert "Preprocessing" in text
    for needle in (
        "DOWNLOAD_VERIFIED.json",
        "CLEANUP <cleanup_id>",
        "runs[0]",
        "-dof 6",
        "fslmerge -t",
        "-odt float",
        "aligned runs, followed by the reference run",
        ".prep.lock",
        "act_hsvs_ready",
        "CortexVol",
        "MeanThickness",
        "rsync -R",
    ):
        assert needle in text, needle
    assert "-Tmean -odt float" not in text
