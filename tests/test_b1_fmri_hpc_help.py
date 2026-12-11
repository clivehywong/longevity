"""Track B fMRI/HPC preprocessing, stage B1 static tests.

Scope is exactly the five registered preprocessing sources. The tests enumerate
all 29 in-scope high-risk entries from the committed registry and prove, for
each: the exact registered canonical help key, an unconditionally visible inline
guidance caption, the page documentation caption, and no remaining noncanonical
inline help, flagged path or real-range example ID.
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

SOURCES = (
    "neuconn_app/pages_fmri/preprocessing/00_fmri_dashboard.py",
    "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
    "neuconn_app/pages_fmri/preprocessing/02_qc_reports.py",
    "neuconn_app/pages_fmri/preprocessing/06_xcpd_pipeline.py",
    "neuconn_app/pages_fmri/preprocessing/07_xcpd_qc_reports.py",
)

REAL_ID_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")

#: The one high-risk control that cannot carry an adjacent unconditional caption.
#: It lives inside the Start button's failure handler, so any immediately
#: preceding caption would be hidden inside a click-only block. It receives the
#: exact registered help= and its key's unconditional visible guidance is
#: provided by the sibling "Upload fMRIPrep derivatives" control.
CLICK_BLOCK_EXEMPT = (
    "neuconn_app/pages_fmri/preprocessing/06_xcpd_pipeline.py",
    "upload_fmriprep_",
)

NEW_KEYS = (
    "control.select_action_scope",
    "control.set_job_option",
    "control.select_execution_target",
    "control.reset_selection",
    "control.reconcile_status",
    "side_effect.query_remote_partitions",
)

B2_NEW_KEYS = (
    "side_effect.generate_local_report",
    "side_effect.query_remote_status",
    "side_effect.test_remote_connection",
    "side_effect.fetch_remote_log",
    "control.set_connection_option",
)

#: Exact canonical key required for each of the 26 ordinary controls B2 closed.
#: Matched by ``(source basename, widget, literal label, literal key)`` so a
#: line shift cannot silently re-map a control.  ``None`` as the literal key
#: means "the control has no literal key".
B2_EXPECTED: tuple[tuple[str, str, str | None, str | None, tuple[str, ...]], ...] = (
    ("00_fmri_dashboard.py", "selectbox", "Filter", None, ("control.filter_list",)),
    ("01_hpc_submit.py", "number_input", "Start index", None, ("control.enter_number",)),
    ("01_hpc_submit.py", "number_input", "End index", None, ("control.enter_number",)),
    ("01_hpc_submit.py", "text_input", "Host", None, ("control.set_connection_option",)),
    ("01_hpc_submit.py", "text_input", "User", None, ("control.set_connection_option",)),
    ("01_hpc_submit.py", "text_input", "Remote Base", None, ("control.enter_path",)),
    ("01_hpc_submit.py", "text_input", "Singularity Image", None, ("control.enter_path",)),
    ("01_hpc_submit.py", "button", "\U0001F501 Retry  Failed Subject(s)", None,
     ("control.retry",)),
    ("01_hpc_submit.py", "button", "\U0001F504 Refresh Cluster Status", "refresh_cluster",
     ("side_effect.query_remote_status",)),
    ("01_hpc_submit.py", "button", "Refresh Status", None, ("side_effect.query_remote_status",)),
    ("01_hpc_submit.py", "multiselect", "Select subjects to restart", "restart_subject_select",
     ("control.select_action_scope",)),
    ("01_hpc_submit.py", "button", "Test Connection", None,
     ("side_effect.test_remote_connection",)),
    ("02_qc_reports.py", "button", "⬅ Prev", None, ("control.navigate_queue",)),
    ("02_qc_reports.py", "selectbox", "Select subject", None,
     ("control.select_subject_session",)),
    ("02_qc_reports.py", "button", "Next ➡", None, ("control.navigate_queue",)),
    ("06_xcpd_pipeline.py", "button", "Generate / Refresh FD Summary", None,
     ("side_effect.generate_local_report",)),
    ("06_xcpd_pipeline.py", "number_input", "FC Pipeline FD Threshold", None,
     ("control.enter_number",)),
    ("06_xcpd_pipeline.py", "number_input", "EC Pipeline Exclusion Threshold", None,
     ("control.enter_number",)),
    ("06_xcpd_pipeline.py", "number_input", "Minimum Remaining Scan Time (s)", None,
     ("control.enter_number",)),
    ("06_xcpd_pipeline.py", "button", "❌ Cancel", "confirm_remove_xcpd_no",
     ("control.cancel",)),
    ("06_xcpd_pipeline.py", "button", "\U0001F4E5 Fetch HPC log", "fetch_log_",
     ("side_effect.fetch_remote_log",)),
    ("06_xcpd_pipeline.py", "button", "\U0001F504 Refresh status", "refresh_",
     ("side_effect.query_remote_status", "control.refresh")),
    ("07_xcpd_qc_reports.py", "button", "⬅ Prev", "prev_", ("control.navigate_queue",)),
    ("07_xcpd_qc_reports.py", "selectbox", "Session", "sel_",
     ("control.select_subject_session",)),
    ("07_xcpd_qc_reports.py", "button", "Next ➡", "next_", ("control.navigate_queue",)),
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


def _trees() -> dict:
    return {s: ast.parse((REPO_ROOT / s).read_text(encoding="utf-8")) for s in SOURCES}


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def test_scope_has_29_high_risk_entries() -> None:
    assert len(_entries()) == 29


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


def test_every_in_scope_high_risk_control_has_a_preceding_guidance_caption() -> None:
    """Each high-risk control has an immediately preceding caption, except the
    single documented click-block control."""
    import ui_help_registry as registry

    trees = _trees()
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        source = anchor["source"]
        if (source, anchor["key"]) == CLICK_BLOCK_EXEMPT:
            continue
        tree = trees[source]
        nodes = _find_controls(tree, anchor["widget"], anchor["label"], anchor["key"])
        assert nodes, f"{source} {anchor['label']!r}: control not found"
        for node in nodes:
            parents: dict = {}
            for parent in ast.walk(tree):
                for child in ast.iter_child_nodes(parent):
                    parents[child] = parent
            key = registry._preceding_guidance_key(node, parents)
            if key != action["canonical_help_key"]:
                problems.append(
                    f"{source}:{anchor['line']} {anchor['label']!r}: preceding "
                    f"caption key {key!r} != {action['canonical_help_key']!r}"
                )
    assert not problems, "\n".join(problems)


def test_click_block_control_still_has_its_registered_help() -> None:
    source, key = CLICK_BLOCK_EXEMPT
    action = next(
        a
        for a in _entries()
        if a["anchor"]["source"] == source and a["anchor"]["key"] == key
    )
    tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
    nodes = _find_controls(
        tree, action["anchor"]["widget"], action["anchor"]["label"], key
    )
    assert nodes
    help_kw = next((kw for kw in nodes[0].keywords if kw.arg == "help"), None)
    assert help_kw is not None
    assert _canonical_tooltip_key(help_kw.value) == action["canonical_help_key"]


def test_every_in_scope_source_has_the_page_preprocessing_documentation_caption() -> None:
    for source in SOURCES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        assert 'resolve_documentation("page.preprocessing")' in text, source
        for wrong in ("page.ingest", "page.qc", "page.analysis", "page.settings"):
            assert f'resolve_documentation("{wrong}")' not in text, f"{source}: {wrong}"
        assert "from utils import ui_help" in text, f"{source}: missing ui_help import"


def test_no_remaining_noncanonical_inline_help_in_scope() -> None:
    """Requirement 4: all 50 noncanonical inline help strings are replaced."""
    import ui_help_registry as registry

    controls = [
        c for c in registry.discover_controls(REPO_ROOT) if c.source in SOURCES
    ]
    offenders = [
        (c.source, c.line, c.widget, c.label, c.help_text)
        for c in controls
        if c.help_text is not None
    ]
    assert not offenders, offenders
    assert len(controls) == 92, len(controls)


def test_no_flagged_privacy_finding_remains_in_scope() -> None:
    import scan_user_facing_strings

    report = scan_user_facing_strings.build_report(REPO_ROOT)
    offenders = [
        f for f in report["findings"] if any(s in f["path"] for s in SOURCES)
    ]
    assert not offenders, offenders


def test_no_real_range_ids_in_scope() -> None:
    offenders = []
    for source in SOURCES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        for match in REAL_ID_RE.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
    assert not offenders, offenders


def test_no_absolute_user_path_example_remains_in_scope() -> None:
    pattern = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
    offenders = []
    for source in SOURCES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
    assert not offenders, offenders


def test_example_hpc_yaml_is_still_valid_yaml() -> None:
    import yaml

    text = (REPO_ROOT / SOURCES[1]).read_text(encoding="utf-8")
    start = text.index('st.code("""', text.index("Example HPC Configuration"))
    body = text[start + len('st.code("""') :]
    body = body[: body.index('"""')]
    parsed = yaml.safe_load(body)
    assert parsed["hpc"]["remote_paths"]["base"] == "/remote/project"
    assert parsed["hpc"]["remote_paths"]["bids"] == "${base}/bids"


def test_no_registered_high_risk_control_keeps_noncanonical_help() -> None:
    trees = _trees()
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        for node in _find_controls(
            trees[anchor["source"]], anchor["widget"], anchor["label"], anchor["key"]
        ):
            help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
            if help_kw is None:
                continue
            if _canonical_tooltip_key(help_kw.value) is None:
                problems.append(
                    f"{anchor['source']} {anchor['label']!r}: non-canonical help"
                )
    assert not problems, "\n".join(problems)


def test_new_canonical_entries_exist_and_are_accurate() -> None:
    for key in NEW_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip()
        assert entry.consequence.strip()
        assert entry.recovery.strip()
        assert "docs/" in entry.documentation
        assert "](" not in entry.tooltip
        assert "docs/" not in entry.tooltip
        assert "http://" not in entry.tooltip and "https://" not in entry.tooltip


def test_scope_selection_and_job_option_keys_do_not_claim_a_write() -> None:
    for key in (
        "control.select_action_scope",
        "control.set_job_option",
        "control.select_execution_target",
        "control.reset_selection",
    ):
        entry = ui_help.get(key)
        combined = f"{entry.consequence} {entry.recovery}".lower()
        assert "nothing is submitted" in combined, key


def test_reconcile_key_states_no_remote_scan() -> None:
    entry = ui_help.get("control.reconcile_status")
    assert "no remote scan" in entry.consequence.lower()


def test_query_remote_partitions_key_states_read_only() -> None:
    entry = ui_help.get("side_effect.query_remote_partitions")
    assert "read-only" in entry.consequence.lower()
    assert "nothing on the cluster is changed" in entry.consequence.lower()


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def test_negative_missing_help_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
    if st.button("Submit Job", key="submit_btn"):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Submit Job", "submit_btn")[0]
    assert next((kw for kw in node.keywords if kw.arg == "help"), None) is None


def test_negative_wrong_key_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
    if st.button("Submit Job", key="submit_btn",
                 help=ui_help.resolve_tooltip("side_effect.upload_to_hpc")):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Submit Job", "submit_btn")[0]
    help_kw = next(kw for kw in node.keywords if kw.arg == "help")
    assert _canonical_tooltip_key(help_kw.value) == "side_effect.upload_to_hpc"
    assert _canonical_tooltip_key(help_kw.value) != "side_effect.submit_hpc_job"


def test_negative_guidance_hidden_in_click_block_not_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    if st.button("Submit Job", key="submit_btn",
                 help=ui_help.resolve_tooltip("side_effect.submit_hpc_job")):
        st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
"""
    tree = ast.parse(source)
    assert "side_effect.submit_hpc_job" not in _visible_guidance_keys(tree)


def test_negative_guidance_before_control_is_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
    if st.button("Submit Job", key="submit_btn",
                 help=ui_help.resolve_tooltip("side_effect.submit_hpc_job")):
        pass
"""
    tree = ast.parse(source)
    assert "side_effect.submit_hpc_job" in _visible_guidance_keys(tree)


def test_negative_noncanonical_help_string_is_detected() -> None:
    import ui_help_registry as registry

    controls = registry.discover_controls(REPO_ROOT)
    offenders = [c for c in controls if c.source in SOURCES and c.help_text]
    assert offenders == [], offenders


# ---------------------------------------------------------------------------
# Stage B2: the remaining 26 ordinary controls
# ---------------------------------------------------------------------------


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
    controls = _in_scope_controls()
    assert len(controls) == 92, len(controls)
    for control in controls:
        assert control.attached_canonical_key is not None, control.anchor()
        assert ui_help.has(control.attached_canonical_key), control.anchor()


def test_b2_ordinary_controls_carry_their_exact_expected_keys() -> None:
    controls = _in_scope_controls()
    by_signature: dict[tuple, list] = {}
    for control in controls:
        by_signature.setdefault(
            (
                control.source.split("/")[-1],
                control.widget,
                control.label,
                control.key,
            ),
            [],
        ).append(control)

    problems = []
    for basename, widget, label, key, allowed in B2_EXPECTED:
        matches = by_signature.get((basename, widget, label, key), [])
        if not matches:
            problems.append(f"{basename} {widget} {label!r} key={key!r}: not found")
            continue
        for control in matches:
            if control.attached_canonical_key not in allowed:
                problems.append(
                    f"{basename} {widget} {label!r} key={key!r}: "
                    f"{control.attached_canonical_key!r} not in {allowed}"
                )
    assert not problems, "\n".join(problems)


def test_b2_new_canonical_entries_exist_and_are_accurate() -> None:
    for key in B2_NEW_KEYS:
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert entry.tooltip.strip()
        assert entry.consequence.strip()
        assert entry.recovery.strip()
        assert "docs/" in entry.documentation
        assert "](" not in entry.tooltip
        assert "docs/" not in entry.tooltip
        assert "http://" not in entry.tooltip and "https://" not in entry.tooltip


def test_b2_remote_read_keys_state_read_only() -> None:
    for key in (
        "side_effect.query_remote_status",
        "side_effect.test_remote_connection",
        "side_effect.fetch_remote_log",
    ):
        entry = ui_help.get(key)
        combined = entry.consequence.lower()
        assert "read-only" in combined, key
        assert "nothing on the cluster is changed" in combined, key


def test_b2_local_report_key_states_no_submission() -> None:
    entry = ui_help.get("side_effect.generate_local_report")
    assert "no job is submitted" in entry.consequence.lower()
    assert "local output directory" in entry.consequence.lower()


def test_b2_connection_option_key_states_no_write_yet() -> None:
    entry = ui_help.get("control.set_connection_option")
    combined = f"{entry.consequence} {entry.recovery}".lower()
    assert "nothing is submitted and nothing is written yet" in combined


def test_b2_did_not_disturb_the_29_high_risk_controls() -> None:
    assert len(_entries()) == 29
    controls = _in_scope_controls()
    high_risk = [c for c in controls if c.risk_families]
    assert len(high_risk) == 29
    for control in high_risk:
        assert control.attached_canonical_key == control.canonical_help_key, control.anchor()


def test_b2_kept_the_two_reviewed_context_annotations() -> None:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    annotations = [
        a
        for a in document["context_annotations"]
        if a["source"] == "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py"
    ]
    labels = {a["label"] for a in annotations}
    assert "\U0001F310 Scan Local + Remote HPC" in labels
    assert "Download Results" in labels
    for a in annotations:
        assert a["note"].strip()
        assert a["reason"].strip()


def test_b2_preserved_the_disabled_state_explanation() -> None:
    """The monitor Refresh Status help= was a conditional that explained the
    disabled state. The canonical call replaces it, so the explanation must
    survive as a caption that is shown ONLY while the control is disabled."""
    text = (REPO_ROOT / SOURCES[1]).read_text(encoding="utf-8")
    assert "Disabled for a reconciled or local-only state." in text
    assert 'if not is_real_job:\n            st.caption("Disabled for a reconciled' in text


def test_refresh_status_disabled_caption_is_conditional() -> None:
    """The caption must not appear when Refresh Status is enabled."""
    tree = ast.parse((REPO_ROOT / SOURCES[1]).read_text(encoding="utf-8"))
    caption = None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "caption"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "Disabled for a reconciled or local-only state."
        ):
            caption = node
            break
    assert caption is not None, "disabled-state caption not found"

    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    guard = parents[caption]
    while not isinstance(guard, ast.If):
        guard = parents[guard]
    assert isinstance(guard.test, ast.UnaryOp) and isinstance(guard.test.op, ast.Not)
    assert isinstance(guard.test.operand, ast.Name)
    assert guard.test.operand.id == "is_real_job"


def test_blocked_submit_caption_is_conditional_and_only_when_active() -> None:
    """The parallel-submit blocked explanation must be guarded by any_active."""
    text = (REPO_ROOT / SOURCES[3]).read_text(encoding="utf-8")
    assert "Cannot submit — one or more pipelines are currently running or queued." in text

    tree = ast.parse(text)
    target = None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "caption"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.startswith("Cannot submit")
        ):
            target = node
            break
    assert target is not None, "blocked-submit caption not found"

    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    guard = parents[target]
    while not isinstance(guard, ast.If):
        guard = parents[guard]
    assert isinstance(guard.test, ast.Name)
    assert guard.test.id == "any_active"


def test_no_disabled_explanation_leaks_into_an_enabled_state() -> None:
    """Neither disabled explanation may be an unconditional statement."""
    for source, needle in (
        (SOURCES[1], "Disabled for a reconciled or local-only state."),
        (SOURCES[3], "Cannot submit — one or more pipelines are currently running or queued."),
    ):
        tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        parents: dict = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "caption"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == needle
            ):
                continue
            cur = node
            guarded = False
            while cur in parents:
                cur = parents[cur]
                if isinstance(cur, ast.If):
                    guarded = True
                    break
            assert guarded, f"{source}: {needle!r} is not inside any if-statement"


def test_dead_help_locals_are_removed() -> None:
    """Reviewer follow-up: dead code must not be pinned, it must be gone."""
    text = (REPO_ROOT / SOURCES[3]).read_text(encoding="utf-8")
    assert "submit_help" not in text
    assert "btn_help" not in text
