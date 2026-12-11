"""Track B focused Papaya help rollout, static tests.

Scope is exactly ``neuconn_app/utils/papaya_wrapper.py``. The four Streamlit
viewer controls must carry accurate canonical help, and the canonical viewer
documentation must distinguish Streamlit widgets from iframe-local live
controls and state the rerun limitation.

Image loading, windowing, caching, overlay logic, live-control JS, the pinned
Papaya commit, asset URLs and local hashes are deliberately out of scope and
must stay byte-identical.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils import ui_help  # noqa: E402

SOURCE = "neuconn_app/utils/papaya_wrapper.py"
EXCEPTIONS = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "exception_registry.json"

PINNED_COMMIT = "c371318f9c1447abfc8a3f1a597b15e0dcd8e71a"

EXPECTED: dict[str, str] = {
    "Threshold Min": "control.set_overlay_threshold_min",
    "Threshold Max": "control.set_overlay_threshold_max",
    "Opacity": "control.set_overlay_opacity",
    "Colormap": "control.set_background_colormap",
}

REAL_ID_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")


def _text() -> str:
    return (REPO_ROOT / SOURCE).read_text(encoding="utf-8")


def _flat() -> str:
    """Every string literal in the module, joined by single spaces.

    Python's AST already merges implicitly-concatenated adjacent literals into
    one constant, so this yields the real prose a reader sees, independent of
    where the source happens to wrap lines or place quotes.
    """
    parts = [
        node.value
        for node in ast.walk(_tree())
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    return re.sub(r"\s+", " ", " ".join(parts))


def _tree():
    return ast.parse(_text())


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [_literal(v) for v in node.values]
        concrete = [p for p in parts if p]
        return "".join(concrete) if concrete else None
    return None


def _canonical_tooltip_key(node):
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "resolve_tooltip"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return None
    return node.args[0].value


def _widget_calls(tree, widget):
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != widget:
            continue
        out.append(node)
    return out


def _help_key_for_label(tree, widget: str, label: str):
    for node in _widget_calls(tree, widget):
        if not node.args or _literal(node.args[0]) != label:
            continue
        help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
        if help_kw is None:
            return None
        return _canonical_tooltip_key(help_kw.value)
    return None


# ---------------------------------------------------------------------------
# The four mappings
# ---------------------------------------------------------------------------


def test_scope_has_exactly_four_actionable_controls() -> None:
    import ui_help_registry as registry

    controls = [
        c for c in registry.discover_controls(REPO_ROOT) if c.source == SOURCE
    ]
    assert len(controls) == 4, [(c.line, c.widget, c.label) for c in controls]
    assert {c.label for c in controls} == set(EXPECTED)
    assert not [c for c in controls if c.risk_families]


def test_each_control_carries_its_exact_canonical_key() -> None:
    tree = _tree()
    for label, key in EXPECTED.items():
        widget = "selectbox" if label == "Colormap" else "slider"
        assert _help_key_for_label(tree, widget, label) == key, label


def test_all_four_keys_exist_and_are_accurate() -> None:
    for key in EXPECTED.values():
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip(), key
        assert entry.consequence.strip(), key
        assert entry.recovery.strip(), key
        assert "docs/" in entry.documentation, key
        assert "](" not in entry.tooltip, key
        assert "docs/" not in entry.tooltip, key
        assert "http://" not in entry.tooltip and "https://" not in entry.tooltip, key
        combined = f"{entry.consequence} {entry.recovery}".lower()
        assert "nothing is written to disk" in combined, key
        assert "no analysis is run" in combined, key


def test_threshold_keys_describe_the_correct_direction() -> None:
    low = ui_help.get("control.set_overlay_threshold_min")
    high = ui_help.get("control.set_overlay_threshold_max")
    assert "below this threshold" in low.consequence
    assert "above this threshold" in high.consequence
    assert low.tooltip != high.tooltip


def test_zero_in_scope_exceptions_remain() -> None:
    document = json.loads(EXCEPTIONS.read_text(encoding="utf-8"))
    in_scope = [
        e for e in document["exceptions"] if e["anchor"].get("source") == SOURCE
    ]
    assert in_scope == [], in_scope


# ---------------------------------------------------------------------------
# Viewer documentation and the rerun limitation
# ---------------------------------------------------------------------------


def test_wrapper_does_not_expose_the_developer_registry_document() -> None:
    text = _text()
    assert 'resolve_documentation("page.shared_helper")' not in text
    assert "from utils import ui_help" in text


def test_documentation_distinguishes_streamlit_widgets_from_iframe_controls() -> None:
    flat = _flat()
    assert "are Streamlit controls" in flat
    assert "Streamlit session state" in flat
    assert "inside the viewer iframe" in flat
    assert "not held in Streamlit session state" in flat


def test_documentation_states_the_rerun_limitation() -> None:
    flat = _flat()
    assert "not guaranteed to persist across a Streamlit rerun" in flat
    assert "An outer Streamlit rerun is never evidence of no-reload" in flat


def test_documentation_uses_a_caption_or_expander_and_no_tooltip_markdown() -> None:
    tree = _tree()
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "expander"
        for node in ast.walk(tree)
    ), "expected an st.expander for the viewer documentation"
    for key in EXPECTED.values():
        assert "](" not in ui_help.resolve_tooltip(key)
        assert "docs/" not in ui_help.resolve_tooltip(key)


# ---------------------------------------------------------------------------
# Out-of-scope behaviour must be untouched
# ---------------------------------------------------------------------------


def test_pinned_papaya_commit_is_unchanged() -> None:
    assert f'PAPAYA_PINNED_COMMIT = "{PINNED_COMMIT}"' in _text()


def test_live_controls_caption_is_preserved() -> None:
    assert "Use the controls inside the viewer; they redraw without reloading." in _text()


def test_control_state_keys_and_ranges_are_preserved() -> None:
    text = _text()
    for fragment in (
        'key=f"{prefix}_ov_min_sl"',
        'key=f"{prefix}_ov_max_sl"',
        'key=f"{prefix}_ov_alpha_sl"',
        'key=f"{prefix}_cmap_sel"',
        '"Threshold Min", 0.0, float(control_max)',
        '"Threshold Max", 0.0, float(control_max)',
        '"Opacity", 0.0, 1.0',
        'step, format="%.2f"',
        "st.session_state[f\"{prefix}_ov_alpha\"], 0.05",
    ):
        assert fragment in text, fragment


def test_no_real_range_ids_or_absolute_user_paths_in_scope() -> None:
    text = _text()
    assert not REAL_ID_RE.findall(text), REAL_ID_RE.findall(text)
    assert not ABS_HOME_RE.findall(text), ABS_HOME_RE.findall(text)


def test_no_flagged_privacy_finding_remains_in_scope() -> None:
    import scan_user_facing_strings

    report = scan_user_facing_strings.build_report(REPO_ROOT)
    offenders = [f for f in report["findings"] if f["path"] == SOURCE]
    assert not offenders, offenders


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def test_negative_missing_help_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.slider("Threshold Min", 0.0, 1.0, 0.2, 0.01, key="ov_min_sl")
"""
    tree = ast.parse(source)
    assert _help_key_for_label(tree, "slider", "Threshold Min") is None


def test_negative_wrong_key_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.slider("Threshold Min", 0.0, 1.0, 0.2, 0.01, key="ov_min_sl",
              help=ui_help.resolve_tooltip("control.set_overlay_threshold_max"))
"""
    tree = ast.parse(source)
    got = _help_key_for_label(tree, "slider", "Threshold Min")
    assert got == "control.set_overlay_threshold_max"
    assert got != "control.set_overlay_threshold_min"


def test_negative_noncanonical_help_string_is_rejected() -> None:
    source = """
import streamlit as st


def render():
    st.slider("Threshold Min", 0.0, 1.0, 0.2, 0.01, key="ov_min_sl",
              help="Lower threshold")
"""
    tree = ast.parse(source)
    assert _help_key_for_label(tree, "slider", "Threshold Min") is None
