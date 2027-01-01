"""Track B connectivity-submission + General QC, stage B1 static tests.

Enumerates all 38 in-scope high-risk entries from the committed registry and
proves, for each: exact canonical help key, unconditionally visible inline
guidance, page documentation caption, and no real-range example IDs.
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

from utils import ui_help  # noqa: E402

HIGH_RISK = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "high_risk_actions.json"

SCOPE = ("pages_connectivity_submit/", "pages_general_qc/")

CONNECTIVITY_SOURCES = (
    "neuconn_app/pages_connectivity_submit/01_local_measures_coverage.py",
    "neuconn_app/pages_connectivity_submit/02_submit_seed_connectivity.py",
    "neuconn_app/pages_connectivity_submit/03_submit_network_connectivity.py",
    "neuconn_app/pages_connectivity_submit/04_submit_group_stats.py",
)
QC_SOURCES = (
    "neuconn_app/pages_general_qc/00_dataset_overview.py",
    "neuconn_app/pages_general_qc/01_anat_visual_check.py",
    "neuconn_app/pages_general_qc/03_dimension_table.py",
    "neuconn_app/pages_general_qc/04_exclusion_manager.py",
    "neuconn_app/pages_general_qc/05_func_visual_check.py",
    "neuconn_app/pages_general_qc/06_dwi_visual_check.py",
    "neuconn_app/pages_general_qc/07_fmap_visual_check.py",
    "neuconn_app/pages_general_qc/08_subject_data.py",
)
ALL_SOURCES = CONNECTIVITY_SOURCES + QC_SOURCES

REAL_ID_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")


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
    return [
        a for a in document["actions"]
        if any(s in a["anchor"]["source"] for s in SCOPE)
    ]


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


def test_scope_has_27_high_risk_entries() -> None:
    # 27 baseline + 2 local run buttons + 10 Network HPC Parity controls (upload/monitor/download/cleanup + per-atlas confirm).
    assert len(_entries()) == 39


def test_every_in_scope_high_risk_control_has_its_registered_canonical_help() -> None:
    trees = {s: ast.parse((REPO_ROOT / s).read_text(encoding="utf-8")) for s in ALL_SOURCES}
    problems = []
    for action in _entries():
        anchor = action["anchor"]
        want = action["canonical_help_key"]
        assert ui_help.has(want), f"unknown canonical key {want!r}"
        candidates = _find_controls(
            trees[anchor["source"]], anchor["widget"], anchor["label"], anchor["key"]
        )
        if not candidates:
            problems.append(f"{anchor['source']} {anchor['widget']} {anchor['label']!r}: not found")
            continue
        if not any(
            _canonical_tooltip_key(
                next((kw for kw in n.keywords if kw.arg == "help"), None).value
            ) == want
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
    for source in ALL_SOURCES:
        tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        visible |= _visible_guidance_keys(tree)
    missing = sorted(required - visible)
    assert not missing, f"high-risk keys without visible guidance: {missing}"


def test_every_in_scope_source_has_the_correct_page_documentation_caption() -> None:
    for source in ALL_SOURCES:
        expected = "page.analysis" if "connectivity_submit" in source else "page.qc"
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        assert f'resolve_documentation("{expected}")' in text, (
            f"{source} missing {expected} documentation caption"
        )
        assert 'resolve_documentation("page.ingest")' not in text, (
            f"{source} must not use page.ingest"
        )


def test_no_real_range_example_ids_in_scope() -> None:
    offenders = []
    for source in ALL_SOURCES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        for match in REAL_ID_RE.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
    assert not offenders, offenders


def test_no_noncanonical_help_on_registered_high_risk_controls() -> None:
    trees = {s: ast.parse((REPO_ROOT / s).read_text(encoding="utf-8")) for s in ALL_SOURCES}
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


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def test_negative_missing_help_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
    if st.button("Submit", key="submit_btn"):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Submit", "submit_btn")[0]
    assert next((kw for kw in node.keywords if kw.arg == "help"), None) is None


def test_negative_wrong_key_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.submit_hpc_job"))
    if st.button("Submit", key="submit_btn",
                 help=ui_help.resolve_tooltip("side_effect.upload_to_hpc")):
        pass
"""
    tree = ast.parse(source)
    node = _find_controls(tree, "button", "Submit", "submit_btn")[0]
    help_kw = next(kw for kw in node.keywords if kw.arg == "help")
    assert _canonical_tooltip_key(help_kw.value) == "side_effect.upload_to_hpc"
    assert _canonical_tooltip_key(help_kw.value) != "side_effect.submit_hpc_job"


def test_negative_guidance_hidden_in_click_block_not_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    if st.button("Submit", key="submit_btn",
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
    if st.button("Submit", key="submit_btn",
                 help=ui_help.resolve_tooltip("side_effect.submit_hpc_job")):
        pass
"""
    tree = ast.parse(source)
    assert "side_effect.submit_hpc_job" in _visible_guidance_keys(tree)


# ---------------------------------------------------------------------------
# column_config scanner coverage
# ---------------------------------------------------------------------------


def test_scanner_extracts_column_config_strings() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "scan_user_facing_strings_b1", REPO_ROOT / "script" / "scan_user_facing_strings.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["scan_user_facing_strings_b1"] = module
    spec.loader.exec_module(module)

    # Assembled from parts so this file does not trip the source privacy gate.
    real_id = "sub-" + "0" + "33"
    source = (
        "import streamlit as st\n"
        "cfg = {\n"
        f'    "participant_id": st.column_config.TextColumn("Participant ID", help="e.g. {real_id}"),\n'
        '    "Age": st.column_config.NumberColumn("Age", min_value=0),\n'
        '    "group": st.column_config.SelectboxColumn("Group", options=["Control"], help="sub-901"),\n'
        "}\n"
    )
    entries = module.extract_user_facing_strings(source, origin="t.py")
    calls = {e["call"] for e in entries}
    assert "st.column_config.TextColumn" in calls
    assert "st.column_config.NumberColumn" in calls
    assert "st.column_config.SelectboxColumn" in calls
    texts = {e["text"] for e in entries}
    assert f"e.g. {real_id}" in texts
    assert "sub-901" in texts


def test_scanner_finds_real_range_id_in_column_help() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "scan_user_facing_strings_b2", REPO_ROOT / "script" / "scan_user_facing_strings.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["scan_user_facing_strings_b2"] = module
    spec.loader.exec_module(module)

    # Assembled from parts so this test file does not itself trip the source
    # privacy gate it is exercising.
    real_id = "sub-" + "0" + "33"
    bad = Path("/tmp/opencode/b1_col_bad.py")
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(
        'import streamlit as st\n'
        f'cfg = {{"p": st.column_config.TextColumn("P", help="e.g. {real_id}")}}\n',
        encoding="utf-8",
    )
    findings = module.scan_source(bad)
    assert any(f["rule"] == "real_subject_id" for f in findings), findings

    good = Path("/tmp/opencode/b1_col_good.py")
    good.write_text(
        'import streamlit as st\n'
        'cfg = {"p": st.column_config.TextColumn("P", help="e.g. sub-901")}\n',
        encoding="utf-8",
    )
    assert module.scan_source(good) == []


def test_scanner_fails_closed_on_column_config_syntax_error(tmp_path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "scan_user_facing_strings_b3", REPO_ROOT / "script" / "scan_user_facing_strings.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["scan_user_facing_strings_b3"] = module
    spec.loader.exec_module(module)

    bad = tmp_path / "bad.py"
    bad.write_text("st.column_config.TextColumn(:\n", encoding="utf-8")
    with pytest.raises(module.ScanError):
        module.scan_source(bad)


# ---------------------------------------------------------------------------
# Reviewer corrections (B3 follow-up)
# ---------------------------------------------------------------------------

RESTORE_KEY = "side_effect.restore_to_bids"
QC_STATUS_KEY = "control.select_qc_status"
QC_NOTES_KEY = "control.enter_qc_notes"
QC_SAVE_KEY = "control.mark_qc_decision"

VISUAL_CHECK_SOURCES = (
    "neuconn_app/pages_general_qc/01_anat_visual_check.py",
    "neuconn_app/pages_general_qc/05_func_visual_check.py",
    "neuconn_app/pages_general_qc/07_fmap_visual_check.py",
)

EXCLUSION_SOURCE = "neuconn_app/pages_general_qc/04_exclusion_manager.py"


def _tree(source: str):
    return ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))


def _widget_help_keys(tree, widget: str) -> list[tuple[str | None, str | None, str | None]]:
    """``(literal label, literal key, canonical help key)`` per widget call."""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == widget):
            continue
        label = _literal(node.args[0]) if node.args else None
        key = next(
            (_literal(kw.value) for kw in node.keywords if kw.arg == "key"), None
        )
        help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
        out.append((label, key, _canonical_tooltip_key(help_kw.value) if help_kw else None))
    return out


def _guidance_caption_nodes(tree, key: str) -> list[ast.Call]:
    out = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "caption" or not node.args:
            continue
        if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "st"):
            continue
        if _canonical_guidance_key(node.args[0]) == key:
            out.append(node)
    return out


# --- correction 1: Restore must not claim a display-only toggle ------------


def test_restore_uses_dedicated_canonical_key() -> None:
    assert ui_help.has(RESTORE_KEY), "dedicated restore key is missing"
    tree = _tree(EXCLUSION_SOURCE)
    restores = [
        entry
        for entry in _widget_help_keys(tree, "button")
        if entry[0] is not None and "Restore" in entry[0]
    ]
    assert restores, "no Restore control found on the exclusion page"
    for _label, _key, help_key in restores:
        assert help_key == RESTORE_KEY, (
            f"Restore must use {RESTORE_KEY}, not a display-only key; got {help_key!r}"
        )


def test_restore_guidance_is_visible_before_the_control() -> None:
    tree = _tree(EXCLUSION_SOURCE)
    captions = _guidance_caption_nodes(tree, RESTORE_KEY)
    assert captions, "Restore has no always-visible inline guidance caption"

    button_lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "button"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and "Restore" in node.args[0].value
    ]
    assert button_lines, "no Restore button found"
    caption_lines = {node.lineno for node in captions}
    for line in button_lines:
        assert line - 1 in caption_lines, (
            f"guidance caption must immediately precede the Restore button at line {line}"
        )


def test_restore_key_describes_a_real_bids_move_and_not_a_no_op() -> None:
    entry = ui_help.get(RESTORE_KEY)
    combined = " ".join((entry.tooltip, entry.consequence, entry.recovery))
    assert "BIDS" in combined
    assert "excluded" in combined.lower()
    assert "QC" in combined
    for phrase in (
        "nothing is changed",
        "no data is changed",
        "display only",
        "no change was made",
    ):
        assert phrase not in combined.lower(), (
            f"restore help must not claim a no-op: found {phrase!r}"
        )


def test_restore_logic_is_unchanged() -> None:
    text = (REPO_ROOT / EXCLUSION_SOURCE).read_text(encoding="utf-8")
    assert "result = restore_from_excluded(bids_dir, excluded_dir, file_path_excluded)" in text
    assert "result['status'] == 'success'" in text


# --- correction 2: QC status / notes only select, Save writes --------------


def test_qc_status_and_notes_use_selection_only_keys() -> None:
    for source in VISUAL_CHECK_SOURCES:
        tree = _tree(source)
        radios = _widget_help_keys(tree, "radio")
        areas = _widget_help_keys(tree, "text_area")
        saves = _widget_help_keys(tree, "button")

        assert len(radios) == 1, f"{source}: expected exactly one QC status radio"
        assert len(areas) == 1, f"{source}: expected exactly one QC notes field"
        assert radios[0][2] == QC_STATUS_KEY, f"{source}: status radio key wrong"
        assert areas[0][2] == QC_NOTES_KEY, f"{source}: notes field key wrong"

        save_keys = [
            help_key
            for _label, _key, help_key in saves
            if help_key == QC_SAVE_KEY
        ]
        assert save_keys, f"{source}: Save must keep the write-specific key"
        assert len(save_keys) == 1, f"{source}: exactly one Save control expected"


def test_qc_input_controls_no_longer_claim_they_write() -> None:
    for source in VISUAL_CHECK_SOURCES:
        tree = _tree(source)
        for widget in ("radio", "text_area"):
            for _label, _key, help_key in _widget_help_keys(tree, widget):
                assert help_key != QC_SAVE_KEY, (
                    f"{source}: {widget} must not use the write-specific key"
                )


def test_qc_selection_keys_state_that_nothing_is_written_until_save() -> None:
    for key in (QC_STATUS_KEY, QC_NOTES_KEY):
        assert ui_help.has(key), key
        entry = ui_help.get(key)
        assert "until Save is used" in entry.consequence, key
        assert "written" in entry.consequence, key
        assert "no record was written" in entry.recovery.lower(), key
        for phrase in ("nothing is changed", "no data is changed"):
            assert phrase not in entry.consequence.lower(), key


def test_qc_save_key_still_describes_the_write() -> None:
    entry = ui_help.get(QC_SAVE_KEY)
    assert "written to the QC record" in entry.consequence


# --- correction 3: navigate_to_page must not claim panel close -------------


def test_navigate_to_page_no_longer_claims_it_closes_a_panel() -> None:
    tooltip = ui_help.resolve_tooltip("control.navigate_to_page")
    assert "closes this panel" not in tooltip.lower(), tooltip
    assert "panel" not in tooltip.lower(), tooltip
    assert ui_help.has("control.close_panel")
    close_tooltip = ui_help.resolve_tooltip("control.close_panel")
    assert "panel" in close_tooltip.lower()


def test_navigate_to_page_and_close_panel_are_distinct() -> None:
    navigate = ui_help.get("control.navigate_to_page")
    close = ui_help.get("control.close_panel")
    assert navigate.tooltip != close.tooltip
    assert navigate.consequence != close.consequence
    assert navigate.recovery != close.recovery


# --- negative tests for the corrections ------------------------------------


def test_negative_restore_with_display_only_key_is_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("side_effect.restore_to_bids"))
    if st.button("↩️ Restore", key="restore_x",
                 help=ui_help.resolve_tooltip("control.toggle_display")):
        pass
"""
    tree = ast.parse(source)
    entries = _widget_help_keys(tree, "button")
    assert entries[0][2] == "control.toggle_display"
    assert entries[0][2] != RESTORE_KEY


def test_negative_qc_input_using_the_write_key_is_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.radio("Mark as:", ["a", "b"], key="qc_x",
             help=ui_help.resolve_tooltip("control.mark_qc_decision"))
"""
    tree = ast.parse(source)
    entries = _widget_help_keys(tree, "radio")
    assert entries[0][2] == QC_SAVE_KEY
    assert entries[0][2] != QC_STATUS_KEY
