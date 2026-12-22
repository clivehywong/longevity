"""B1 static tests: every ingest high-risk control has canonical help + guidance.

Enumerates all registered ingest high-risk entries from the committed registry
and proves, for each one:

* the exact control carries ``help=ui_help.resolve_tooltip("<registered key>")``;
* a visible ``st.caption(ui_help.inline_guidance("<registered key>"))`` exists
  and is NOT hidden inside a click-only block.

Controls are matched by (widget, label, key) rather than line, because attaching
captions shifts line numbers.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import ui_help  # noqa: E402

HIGH_RISK = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / "high_risk_actions.json"

INGEST_PAGES = (
    "neuconn_app/pages_ingest/00_ingest_dashboard.py",
    "neuconn_app/pages_ingest/01_upload.py",
    "neuconn_app/pages_ingest/02_review_commit.py",
    "neuconn_app/pages_ingest/03_jobs.py",
    "neuconn_app/pages_ingest/04_participants.py",
    "neuconn_app/pages_ingest/05_mri_protocol.py",
    "neuconn_app/pages_ingest/06_verify_identity.py",
    "neuconn_app/pages_ingest/07_compare_series.py",
    "neuconn_app/pages_ingest/08_ingest_guide.py",
)


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [_literal(v) for v in node.values]
        concrete = [p for p in parts if p]
        return "".join(concrete) if concrete else None
    return None


def _is_canonical_tooltip_call(node) -> str | None:
    """Return the key if *node* is ``ui_help.resolve_tooltip("<key>")``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "resolve_tooltip"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
    ):
        return None
    if len(node.args) != 1:
        return None
    arg = node.args[0]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def _is_canonical_guidance_call(node) -> str | None:
    """Return the key if *node* is ``ui_help.inline_guidance("<key>")``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr == "inline_guidance"
        and isinstance(func.value, ast.Name)
        and func.value.id == "ui_help"
    ):
        return None
    if len(node.args) != 1:
        return None
    arg = node.args[0]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def _ingest_entries() -> list[dict]:
    document = json.loads(HIGH_RISK.read_text(encoding="utf-8"))
    return [
        action
        for action in document["actions"]
        if action["anchor"]["source"] in INGEST_PAGES
    ]


def _find_controls(tree, widget, label, key):
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != widget:
            continue
        node_label = _literal(node.args[0]) if node.args else None
        node_key = next(
            (_literal(kw.value) for kw in node.keywords if kw.arg == "key"), None
        )
        if node_label == label and node_key == key:
            found.append(node)
    return found


def _click_only_bodies(tree) -> set[int]:
    """ids of statement nodes that only execute when a widget is clicked."""
    ids = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute):
            if test.func.attr in {
                "button", "checkbox", "toggle", "form_submit_button",
            }:
                for stmt in node.body:
                    for inner in ast.walk(stmt):
                        ids.add(id(inner))
    return ids


def _guidance_keys_visible(tree) -> set[str]:
    """Keys with an inline-guidance caption NOT inside a click-only block."""
    hidden = _click_only_bodies(tree)
    keys = set()
    for node in ast.walk(tree):
        if id(node) in hidden:
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "caption" and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "st" and node.args:
                    key = _is_canonical_guidance_call(node.args[0])
                    if key:
                        keys.add(key)
    return keys


def test_baseline_ingest_high_risk_count() -> None:
    """B1 baseline was 55; the closeout registered one more (BIDS replace)."""
    assert len(_ingest_entries()) == 56


def test_inline_guidance_helper_exists_and_is_plain_text() -> None:
    text = ui_help.inline_guidance("control.rescan")
    assert text.startswith("Consequence: ")
    assert "Recovery: " in text
    assert "docs/" not in text
    assert "](" not in text


def test_every_ingest_high_risk_control_has_its_registered_canonical_help() -> None:
    entries = _ingest_entries()
    problems = []

    trees = {
        source: ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        for source in INGEST_PAGES
    }

    for action in entries:
        anchor = action["anchor"]
        want = action["canonical_help_key"]
        assert ui_help.has(want), f"unknown canonical key {want!r}"

        candidates = _find_controls(
            trees[anchor["source"]], anchor["widget"], anchor["label"], anchor["key"]
        )
        if not candidates:
            problems.append(
                f"{anchor['source']} {anchor['widget']} "
                f"label={anchor['label']!r} key={anchor['key']!r}: control not found"
            )
            continue

        matched = False
        for node in candidates:
            help_kw = next(
                (kw for kw in node.keywords if kw.arg == "help"), None
            )
            if help_kw is None:
                continue
            attached = _is_canonical_tooltip_call(help_kw.value)
            if attached == want:
                matched = True
                break
        if not matched:
            problems.append(
                f"{anchor['source']} {anchor['widget']} "
                f"label={anchor['label']!r} key={anchor['key']!r}: "
                f"expected help=ui_help.resolve_tooltip({want!r})"
            )

    assert not problems, "missing/incorrect canonical help:\n" + "\n".join(problems)


def test_every_ingest_high_risk_key_has_visible_inline_guidance() -> None:
    entries = _ingest_entries()
    required = {action["canonical_help_key"] for action in entries}

    visible: set[str] = set()
    for source in INGEST_PAGES:
        tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        visible |= _guidance_keys_visible(tree)

    missing = sorted(required - visible)
    assert not missing, (
        "high-risk keys without an unconditionally visible inline guidance "
        f"caption: {missing}"
    )


def test_no_ingest_page_uses_a_noncanonical_help_string_on_a_registered_control() -> None:
    """Registered high-risk controls must not keep legacy help text."""
    entries = _ingest_entries()
    trees = {
        source: ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        for source in INGEST_PAGES
    }
    problems = []
    for action in entries:
        anchor = action["anchor"]
        for node in _find_controls(
            trees[anchor["source"]], anchor["widget"], anchor["label"], anchor["key"]
        ):
            help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
            if help_kw is None:
                continue
            if _is_canonical_tooltip_call(help_kw.value) is None:
                problems.append(
                    f"{anchor['source']} label={anchor['label']!r}: "
                    "help is not a canonical resolve_tooltip call"
                )
    assert not problems, "\n".join(problems)


def test_every_ingest_page_has_an_about_documentation_caption() -> None:
    for source in INGEST_PAGES:
        tree = ast.parse((REPO_ROOT / source).read_text(encoding="utf-8"))
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "resolve_documentation" and node.args:
                    arg = node.args[0]
                    if (
                        isinstance(arg, ast.Constant)
                        and arg.value == "page.ingest"
                    ):
                        found = True
        assert found, f"{source} has no page.ingest documentation caption"


def test_no_real_range_example_ids_in_ingest_pages() -> None:
    """Example IDs must stay outside the reserved real study range."""
    import re

    pattern = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")
    offenders = []
    for source in INGEST_PAGES:
        text = (REPO_ROOT / source).read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            offenders.append(f"{source}: {match.group(0)}")
    assert not offenders, offenders


# ---------------------------------------------------------------------------
# Negative tests
# ---------------------------------------------------------------------------


def _tree_with(source: str) -> ast.Module:
    return ast.parse(source)


def test_negative_missing_help_is_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
    if st.button("Uncommit to pending review", key="u1"):
        pass
"""
    tree = _tree_with(source)
    node = _find_controls(tree, "button", "Uncommit to pending review", "u1")[0]
    help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
    assert help_kw is None, "fixture must have no help keyword"


def test_negative_wrong_key_is_detected() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
    if st.button(
        "Uncommit to pending review",
        key="u1",
        help=ui_help.resolve_tooltip("destructive.remove_upload"),
    ):
        pass
"""
    tree = _tree_with(source)
    node = _find_controls(tree, "button", "Uncommit to pending review", "u1")[0]
    help_kw = next(kw for kw in node.keywords if kw.arg == "help")
    assert _is_canonical_tooltip_call(help_kw.value) == "destructive.remove_upload"
    assert _is_canonical_tooltip_call(help_kw.value) != "destructive.uncommit_to_review"


def test_negative_guidance_hidden_in_click_block_is_not_counted_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    if st.button("Uncommit to pending review", key="u1",
                 help=ui_help.resolve_tooltip("destructive.uncommit_to_review")):
        st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
"""
    tree = _tree_with(source)
    visible = _guidance_keys_visible(tree)
    assert "destructive.uncommit_to_review" not in visible, (
        "guidance inside a click-only block must not count as visible"
    )


def test_negative_guidance_before_the_control_is_counted_visible() -> None:
    source = """
import streamlit as st
from utils import ui_help


def render():
    st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
    if st.button("Uncommit to pending review", key="u1",
                 help=ui_help.resolve_tooltip("destructive.uncommit_to_review")):
        pass
"""
    tree = _tree_with(source)
    assert "destructive.uncommit_to_review" in _guidance_keys_visible(tree)
