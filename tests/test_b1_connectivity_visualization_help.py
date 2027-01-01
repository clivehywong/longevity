"""Track B connectivity visualization + reviewed shared helpers, stage B1.

Scope is exactly the five registered ``pages_connectivity`` sources plus the
four reviewed shared helpers. ``papaya_wrapper.py`` and the unreferenced dMRI
pages are deliberately out of scope and must stay untouched.

The tests enumerate all in-scope high-risk entries from the committed registry
(22 after B2, 23 after Stage B of the graph integration, which added the
Matrix Results filtered-edge CSV download) and prove, for each: the exact
registered canonical help key, an unconditionally visible inline guidance
caption, the page/helper documentation caption, and no real-range IDs.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils import ui_help  # noqa: E402

HIGH_RISK = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "high_risk_actions.json"

PAGES = (
    "neuconn_app/pages_connectivity/01_fALFF_ReHo.py",
    "neuconn_app/pages_connectivity/02_Seed_Connectivity.py",
    "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
    "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
    "neuconn_app/pages_connectivity/network_connectivity.py",
)
HELPERS = (
    "neuconn_app/utils/matrix_renderer.py",
    "neuconn_app/utils/xcpd_qc.py",
    "neuconn_app/utils/connectivity_viewer.py",
    "neuconn_app/utils/group_stats_ui.py",
)
SOURCES = PAGES + HELPERS

REAL_ID_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")

#: The six high-risk ``download_button`` controls that render only inside the
#: click block of a generator button. An adjacent caption there would be hidden,
#: so they carry the exact registered ``help=`` only. The key's unconditional
#: visible guidance comes from the outer generator controls.
CLICK_BLOCK_EXEMPT = (
    ("neuconn_app/pages_connectivity/04_Group_Results_Summary.py", "_dl_html"),
    ("neuconn_app/utils/group_stats_ui.py", "download_csv"),
    ("neuconn_app/utils/group_stats_ui.py", "download_report"),
    ("neuconn_app/utils/matrix_renderer.py", None),
)

NEW_KEYS = (
    "side_effect.regenerate_analysis_results",
    "control.select_analysis_item",
    "control.set_display_option",
)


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


def _canonical_guidance_key(node):
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "inline_guidance"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return None
    return node.args[0].value


def _entries() -> list[dict]:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    return [a for a in document["actions"] if a["anchor"]["source"] in SOURCES]


def _trees() -> dict:
    return {s: ast.parse((REPO_ROOT / s).read_text(encoding="utf-8")) for s in SOURCES}


def _find_controls(tree, widget, label, key):
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != widget:
            continue
        nl = _literal(node.args[0]) if node.args else None
        nk = next(
            (_literal(kw.value) for kw in node.keywords if kw.arg == "key"), None
        )
        if nl == label and nk == key:
            out.append(node)
    return out


def _click_only_ids(tree) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute):
            if test.func.attr in {"button", "checkbox", "toggle", "form_submit_button"}:
                for stmt in node.body:
                    for inner in ast.walk(stmt):
                        ids.add(id(inner))
    return ids


def _visible_guidance_keys(tree) -> set[str]:
    hidden = _click_only_ids(tree)
    keys = set()
    for node in ast.walk(tree):
        if id(node) in hidden:
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "caption" and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "st" and node.args:
                    key = _canonical_guidance_key(node.args[0])
                    if key:
                        keys.add(key)
    return keys


def _parents(tree):
    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def test_scope_has_22_high_risk_entries() -> None:
    # 22 after B2; Stage B of the graph integration added the Matrix Results
    # filtered-edge CSV download button.
    assert len(_entries()) == 23


def test_every_in_scope_high_risk_control_has_its_registered_canonical_help() -> None:
    trees = _trees()
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        want = action["canonical_help_key"]
        assert ui_help.has(want), f"unknown canonical key {want!r}"
        candidates = _find_controls(
            trees[anchor["source"]], anchor["widget"], anchor["label"], anchor["key"]
        )
        if not candidates:
            problems.append(
                f"{anchor['source']} {anchor['widget']} {anchor['label']!r}: not found"
            )
            continue
        if not any(
            _canonical_tooltip_key(
                next((kw for kw in n.keywords if kw.arg == "help"), None).value
            )
            == want
            if next((kw for kw in n.keywords if kw.arg == "help"), None) is not None
            else False
            for n in candidates
        ):
            problems.append(
                f"{anchor['source']} {anchor['widget']} {anchor['label']!r}: "
                f"expected help=ui_help.resolve_tooltip({want!r})"
            )
    assert not problems, "\n".join(problems)


def test_every_in_scope_high_risk_key_has_visible_inline_guidance() -> None:
    required = {a["canonical_help_key"] for a in _entries()}
    visible: set[str] = set()
    for source in SOURCES:
        tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        visible |= _visible_guidance_keys(tree)
    missing = sorted(required - visible)
    assert not missing, f"high-risk keys without visible guidance: {missing}"


def _hr_controls_by_line():
    """In-scope high-risk controls keyed by ``(source, line)``.

    Discovery is used rather than a label/key lookup because three
    ``download_button`` controls in ``matrix_renderer.py`` share a ``None``
    label and ``None`` key and are only distinguishable by line and occurrence.
    """
    import ui_help_registry as registry

    out = {}
    for control in registry.discover_controls(REPO_ROOT):
        if control.source in SOURCES and control.risk_families:
            out[(control.source, control.line)] = control
    return out


def _click_block_lines(tree) -> set[int]:
    hidden = _click_only_ids(tree)
    return {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and id(node) in hidden
    }


def test_every_in_scope_high_risk_control_has_a_preceding_guidance_caption() -> None:
    """Every high-risk control except the six documented click-block download
    buttons has an immediately preceding caption carrying its own key."""
    import ui_help_registry as registry

    trees = _trees()
    parents = {s: _parents(t) for s, t in trees.items()}
    click_lines = {s: _click_block_lines(t) for s, t in trees.items()}

    controls = _hr_controls_by_line()
    assert len(controls) == 23, len(controls)

    problems = []
    exempt = 0
    for (source, line), control in sorted(controls.items()):
        tree = trees[source]
        node = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and n.lineno == line
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == control.widget
        )
        if line in click_lines[source]:
            exempt += 1
            continue
        key = registry._preceding_guidance_key(node, parents[source])
        if key != control.canonical_help_key:
            problems.append(
                f"{source}:{line} {control.label!r}: preceding caption key "
                f"{key!r} != {control.canonical_help_key!r}"
            )
    assert not problems, "\n".join(problems)
    assert exempt == 6, f"expected exactly 6 click-block controls, got {exempt}"


def test_click_block_download_controls_still_have_their_registered_help() -> None:
    trees = _trees()
    click_lines = {s: _click_block_lines(t) for s, t in trees.items()}
    found = 0
    for (source, line), control in sorted(_hr_controls_by_line().items()):
        if line not in click_lines[source]:
            continue
        tree = trees[source]
        node = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and n.lineno == line
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == control.widget
        )
        help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
        assert help_kw is not None, (source, line)
        assert _canonical_tooltip_key(help_kw.value) == control.canonical_help_key
        found += 1
    assert found == 6, found


def test_pages_use_page_analysis_and_helpers_use_page_shared_helper() -> None:
    for source in PAGES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        assert 'resolve_documentation("page.analysis")' in text, source
        assert 'resolve_documentation("page.shared_helper")' not in text, source
        assert "from utils import ui_help" in text, source
    for source in HELPERS:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        assert 'resolve_documentation("page.shared_helper")' in text, source
        assert 'resolve_documentation("page.analysis")' not in text, source
        assert "from utils import ui_help" in text, source


def test_no_remaining_noncanonical_inline_help_in_scope() -> None:
    import ui_help_registry as registry

    controls = [c for c in registry.discover_controls(REPO_ROOT) if c.source in SOURCES]
    offenders = [
        (c.source, c.line, c.widget, c.label, c.help_text)
        for c in controls
        if c.help_text is not None
    ]
    assert not offenders, offenders
    # 110 after B2; Stage A of the graph integration added four Graph
    # presentation controls to network_connectivity.py; Stage B added the
    # Matrix Results run selector and CSV download button; Delta/ANCOVA
    # viewer support added the Model selector to 03_Group_Seed_Connectivity.py.
    assert len(controls) == 117, len(controls)


def test_no_real_range_ids_or_absolute_user_paths_in_scope() -> None:
    offenders = []
    for source in SOURCES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        for match in REAL_ID_RE.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
        for match in ABS_HOME_RE.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
    assert not offenders, offenders


def test_no_flagged_privacy_finding_remains_in_scope() -> None:
    import scan_user_facing_strings

    report = scan_user_facing_strings.build_report(REPO_ROOT)
    offenders = [f for f in report["findings"] if f["path"] in SOURCES]
    assert not offenders, offenders


def test_papaya_wrapper_carries_no_connectivity_visualization_help() -> None:
    """Papaya help belongs to its own focused stage.

    ``papaya_wrapper.py`` now legitimately carries a ``page.shared_helper``
    documentation caption from that stage, but it must carry nothing from this
    family: no ``page.analysis`` caption and none of this family's canonical
    keys.
    """
    text = (REPO_ROOT / "neuconn_app/utils/papaya_wrapper.py").read_text(
        encoding="utf-8"
    )
    assert 'resolve_documentation("page.analysis")' not in text
    for key in (
        "control.select_analysis_item",
        "control.set_display_option",
        "control.set_analysis_option",
        "control.set_all_selection",
        "side_effect.regenerate_analysis_results",
        "gating.approve_qc_gate",
    ):
        assert key not in text, key


# ---------------------------------------------------------------------------
# Refined keys and reviewed annotations
# ---------------------------------------------------------------------------


def test_new_canonical_entries_exist_and_are_accurate() -> None:
    for key in NEW_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip(), key
        assert entry.consequence.strip(), key
        assert entry.recovery.strip(), key
        assert "docs/" in entry.documentation, key
        assert "](" not in entry.tooltip, key
        assert "docs/" not in entry.tooltip, key
        assert "http://" not in entry.tooltip and "https://" not in entry.tooltip, key


def test_regenerate_key_states_the_overwrite_and_invents_no_undo() -> None:
    entry = ui_help.get("side_effect.regenerate_analysis_results")
    assert "overwrites any existing results" in entry.consequence
    assert "there is no undo" in entry.recovery.lower()
    assert "cancel" not in entry.recovery.lower()


def test_display_and_selection_keys_state_nothing_is_written() -> None:
    for key in ("control.select_analysis_item", "control.set_display_option"):
        entry = ui_help.get(key)
        combined = f"{entry.consequence} {entry.recovery}".lower()
        assert "nothing is written" in combined, key


def test_regenerate_control_uses_the_refined_key() -> None:
    action = next(
        a
        for a in _entries()
        if a["anchor"]["label"]
        and "Regenerate all" in a["anchor"]["label"]
    )
    assert action["canonical_help_key"] == "side_effect.regenerate_analysis_results"


def test_refined_key_rules_do_not_leak_into_other_families() -> None:
    import ui_help_registry as registry

    leaks = [
        (c.source, c.line, c.label, c.canonical_help_key)
        for c in registry.discover_controls(REPO_ROOT)
        if c.source not in SOURCES
        and c.canonical_help_key == "side_effect.regenerate_analysis_results"
    ]
    assert not leaks, leaks


def test_generate_missing_only_control_keeps_its_own_key() -> None:
    """The General QC "Generate Missing Only" control must not be re-mapped."""
    import ui_help_registry as registry

    control = next(
        c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("00_dataset_overview.py") and c.label == "Generate Missing Only"
    )
    assert control.canonical_help_key == "side_effect.generate_local_derivatives"


def test_two_reviewed_context_annotations_are_present() -> None:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    annotations = [
        a
        for a in document["context_annotations"]
        if a["source"].endswith("04_Group_Results_Summary.py")
    ]
    labels = {a["label"] for a in annotations}
    assert "🔍 Generate missing ( selected)" in labels
    assert "🔄 Regenerate all ( selected)" in labels
    for a in annotations:
        assert a["note"].strip()
        assert a["reason"].strip()
        assert a["function"] == "_render_autorun_section"


def test_autorun_controls_keep_their_risk_families() -> None:
    import ui_help_registry as registry

    by_label = {
        c.label: c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("04_Group_Results_Summary.py") and c.label
    }
    missing = by_label["🔍 Generate missing ( selected)"]
    regenerate = by_label["🔄 Regenerate all ( selected)"]
    assert "external_side_effect" in missing.risk_families
    assert "destructive" in regenerate.risk_families
    assert "external_side_effect" in regenerate.risk_families


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def test_negative_missing_help_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.delete_analysis_result"))
    if st.button("🗑️ Delete this analysis", key="del"):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "🗑️ Delete this analysis", "del")[0]
    assert next((kw for kw in node.keywords if kw.arg == "help"), None) is None


def test_negative_wrong_key_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.delete_analysis_result"))
    if st.button("🗑️ Delete this analysis", key="del",
                 help=ui_help.resolve_tooltip("side_effect.download_to_local")):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "🗑️ Delete this analysis", "del")[0]
    help_kw = next(kw for kw in node.keywords if kw.arg == "help")
    assert _canonical_tooltip_key(help_kw.value) == "side_effect.download_to_local"
    assert _canonical_tooltip_key(help_kw.value) != "destructive.delete_analysis_result"


def test_negative_guidance_hidden_in_click_block_not_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    if st.button("📥 Generate HTML Report", key="gen",
                 help=ui_help.resolve_tooltip("side_effect.run_local_analysis")):
        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
"""
    tree = ast.parse(source)
    assert "side_effect.download_to_local" not in _visible_guidance_keys(tree)


def test_negative_guidance_before_control_is_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.delete_analysis_result"))
    if st.button("🗑️ Delete this analysis", key="del",
                 help=ui_help.resolve_tooltip("destructive.delete_analysis_result")):
        pass
"""
    tree = ast.parse(source)
    assert "destructive.delete_analysis_result" in _visible_guidance_keys(tree)


def test_negative_generic_run_local_analysis_would_hide_the_overwrite() -> None:
    generic = ui_help.get("side_effect.run_local_analysis")
    refined = ui_help.get("side_effect.regenerate_analysis_results")
    assert "overwrit" not in generic.consequence.lower()
    assert "overwrites any existing results" in refined.consequence


# ---------------------------------------------------------------------------
# Stage B2: the remaining 78 ordinary controls
# ---------------------------------------------------------------------------

B2_NEW_KEYS = (
    "control.set_analysis_option",
    "control.set_all_selection",
)


def _in_scope_controls():
    import ui_help_registry as registry

    return [c for c in registry.discover_controls(REPO_ROOT) if c.source in SOURCES]


def test_zero_in_scope_exceptions_remain() -> None:
    document = json.loads(
        (REPO_ROOT / "neuconn_app/config/ui_help/exception_registry.json").read_text(
            encoding="utf-8"
        )
    )
    in_scope = [
        e for e in document["exceptions"] if e["anchor"].get("source") in SOURCES
    ]
    assert in_scope == [], in_scope
    for family in (
        "actionable_control_help",
        "canonical_text",
        "high_risk_documentation",
        "page_documentation",
        "privacy",
    ):
        assert not [e for e in in_scope if e["family"] == family], family


def test_every_in_scope_control_has_a_real_canonical_key() -> None:
    import ui_help_registry as registry

    controls = _in_scope_controls()
    # 110 after B2; Stage A of the graph integration added four Graph
    # presentation controls to network_connectivity.py; Stage B added the
    # Matrix Results run selector and CSV download button; Delta/ANCOVA
    # viewer support added the Model selector to 03_Group_Seed_Connectivity.py.
    assert len(controls) == 117, len(controls)
    for control in controls:
        covered = (
            control.attached_canonical_key is not None
            and ui_help.has(control.attached_canonical_key)
        ) or (
            control.widget in registry.HELP_INCAPABLE_WIDGETS
            and control.guidance_caption_key is not None
            and ui_help.has(control.guidance_caption_key)
        )
        assert covered, control.anchor()


def test_b2_data_editor_uses_the_narrow_caption_fallback() -> None:
    import ui_help_registry as registry

    editors = [
        c
        for c in _in_scope_controls()
        if c.widget in registry.HELP_INCAPABLE_WIDGETS
    ]
    assert editors, "expected at least one help-incapable widget in scope"
    for control in editors:
        assert control.attached_canonical_key is None, control.anchor()
        assert control.guidance_caption_key == "control.edit_table", control.anchor()


def test_b2_new_canonical_entries_are_accurate() -> None:
    for key in B2_NEW_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip(), key
        assert entry.consequence.strip(), key
        assert entry.recovery.strip(), key
        assert "docs/" in entry.documentation, key
        assert "](" not in entry.tooltip, key
        assert "docs/" not in entry.tooltip, key
    analysis = ui_help.get("control.set_analysis_option")
    combined = f"{analysis.consequence} {analysis.recovery}".lower()
    assert "nothing is written and no job is submitted" in combined
    bulk = ui_help.get("control.set_all_selection")
    combined = f"{bulk.consequence} {bulk.recovery}".lower()
    assert "nothing is submitted and nothing is written" in combined


def test_b2_ordinary_keys_never_claim_a_write() -> None:
    """None of the ordinary B2 keys may claim that something is written,
    submitted or changed on disk; each consequence must carry an explicit
    negation."""
    for key in (
        "control.select_analysis_item",
        "control.set_display_option",
        "control.set_analysis_option",
        "control.set_all_selection",
        "control.filter_list",
        "control.enter_number",
        "control.rescan",
        "control.cancel",
    ):
        entry = ui_help.get(key)
        combined = f"{entry.consequence} {entry.recovery}".lower()
        assert any(
            token in combined
            for token in (
                "nothing is",
                "no change",
                "no data is",
                "no further change",
                "nothing to recover",
            )
        ), f"{key}: claims no negation: {entry.consequence!r}"
        for forbidden in ("overwrit", "scheduler job is created", "submitted to"):
            assert forbidden not in combined, f"{key}: {forbidden!r}"


def test_b2_did_not_disturb_the_22_high_risk_controls() -> None:
    # 22 after B2; Stage B of the graph integration added one more.
    assert len(_entries()) == 23
    controls = _in_scope_controls()
    high_risk = [c for c in controls if c.risk_families]
    assert len(high_risk) == 23
    for control in high_risk:
        assert control.attached_canonical_key == control.canonical_help_key, (
            control.anchor()
        )


def test_b2_kept_the_two_reviewed_annotations() -> None:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    labels = {
        a["label"]
        for a in document["context_annotations"]
        if a["source"].endswith("04_Group_Results_Summary.py")
    }
    assert "🔍 Generate missing ( selected)" in labels
    assert "🔄 Regenerate all ( selected)" in labels


def test_b2_kept_the_autorun_risk_families() -> None:
    import ui_help_registry as registry

    by_label = {
        c.label: c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("04_Group_Results_Summary.py") and c.label
    }
    assert "external_side_effect" in by_label["🔍 Generate missing ( selected)"].risk_families
    assert "destructive" in by_label["🔄 Regenerate all ( selected)"].risk_families


# ---------------------------------------------------------------------------
# Reviewer wording correction: the post-XCP-D QC gate is not a threshold
# ---------------------------------------------------------------------------


def test_approve_and_proceed_uses_the_dedicated_qc_gate_key() -> None:
    action = next(
        a for a in _entries() if a["anchor"]["label"] == "Approve and Proceed"
    )
    assert action["canonical_help_key"] == "gating.approve_qc_gate"


def test_qc_gate_key_never_says_threshold() -> None:
    entry = ui_help.get("gating.approve_qc_gate")
    combined = f"{entry.tooltip} {entry.consequence} {entry.recovery}".lower()
    assert "threshold" not in combined, combined
    assert "quality-control gate" in combined


def test_qc_gate_key_invents_no_revoke_control() -> None:
    entry = ui_help.get("gating.approve_qc_gate")
    assert entry.recovery.startswith("There is no revoke control.")
    assert "revoke" not in entry.recovery.replace("no revoke control", "")
    assert "undo" not in entry.recovery.lower()
    assert "Re-running XCP-D invalidates the approval" in entry.recovery


def test_threshold_approval_key_is_untouched_for_the_other_control() -> None:
    """``Approve Thresholds and Proceed`` in 06_xcpd_pipeline.py really does
    approve thresholds and must keep its own key."""
    import ui_help_registry as registry

    control = next(
        c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("06_xcpd_pipeline.py")
        and c.label == "Approve Thresholds and Proceed"
    )
    assert control.canonical_help_key == "gating.approve_threshold"
    assert control.attached_canonical_key == "gating.approve_threshold"


def test_qc_gate_control_carries_its_own_caption_and_help() -> None:
    import ui_help_registry as registry

    control = next(
        c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source.endswith("xcpd_qc.py") and c.label == "Approve and Proceed"
    )
    assert control.attached_canonical_key == "gating.approve_qc_gate"
    assert control.guidance_caption_key == "gating.approve_qc_gate"
    assert "gating" in control.risk_families


def test_qc_gate_key_rule_does_not_leak() -> None:
    import ui_help_registry as registry

    leaks = [
        (c.source, c.line, c.label)
        for c in registry.discover_controls(REPO_ROOT)
        if c.canonical_help_key == "gating.approve_qc_gate"
        and not c.source.endswith("xcpd_qc.py")
    ]
    assert not leaks, leaks
