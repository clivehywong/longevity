"""Static guards for role-gated navigation in ``neuconn_app/app.py``.

These checks are deliberately static (AST only): they prove that the
administrator-only and analysis-only dispatch branches cannot be reached by a
role that must not have them, even if the rendered category list is bypassed by
crafted session state. The browser-level proof lives in
``tests/e2e/test_analyst_access.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APP = REPO_ROOT / "neuconn_app" / "app.py"

INGEST = "\U0001f4e5 Data Ingest"
QC = "\U0001f50d Data QC"
FMRI = "\U0001f9e0 fMRI Analysis"
DMRI = "\U0001f517 dMRI Analysis"
COMPARISON = "\U0001f504 Comparison"
PIPELINE_BUILDER = "\u2699\ufe0f Pipeline Builder"
SETTINGS = "\u2699\ufe0f Settings"

#: Dispatch branch label -> the local variable whose falsiness must block it.
GUARDED_BRANCHES = {
    SETTINGS: "admin",
    PIPELINE_BUILDER: "admin",
    FMRI: "analyze",
    DMRI: "analyze",
    COMPARISON: "analyze",
}


@pytest.fixture(scope="module")
def tree() -> ast.Module:
    return ast.parse(APP.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def main_body(tree: ast.Module) -> list[ast.stmt]:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node.body
    raise AssertionError("app.py has no main()")


def _category_label(test: ast.expr) -> str | None:
    """Return the literal label of a ``category == "<label>"`` test."""

    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return None
    if not isinstance(test.ops[0], ast.Eq) or len(test.comparators) != 1:
        return None
    left, right = test.left, test.comparators[0]
    if not (isinstance(left, ast.Name) and left.id == "category"):
        return None
    if isinstance(right, ast.Constant) and isinstance(right.value, str):
        return right.value
    return None


def _branches(body: list[ast.stmt]) -> dict[str, list[ast.stmt]]:
    found: dict[str, list[ast.stmt]] = {}
    stack = list(body)
    while stack:
        stmt = stack.pop(0)
        if not isinstance(stmt, ast.If):
            continue
        label = _category_label(stmt.test)
        if label is not None:
            found[label] = stmt.body
        stack.extend(stmt.body)
        stack.extend(stmt.orelse)
    return found


def _guard_variable(branch: list[ast.stmt]) -> str | None:
    """Return the variable of a leading ``if not <var>: ... return`` guard."""

    if not branch or not isinstance(branch[0], ast.If):
        return None
    test = branch[0].test
    if not (isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)):
        return None
    operand = test.operand
    if not isinstance(operand, ast.Name):
        return None
    if not any(isinstance(node, ast.Return) for node in branch[0].body):
        return None
    return operand.id


def _category_literals(body: list[ast.stmt]) -> list[list[str]]:
    """Every list literal assigned to ``categories`` inside ``main``."""

    literals: list[list[str]] = []
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "categories"
            for target in node.targets
        ):
            continue
        if isinstance(node.value, ast.List) and all(
            isinstance(element, ast.Constant) and isinstance(element.value, str)
            for element in node.value.elts
        ):
            literals.append([element.value for element in node.value.elts])
    return literals


def test_admin_only_and_analysis_branches_are_guarded(main_body) -> None:
    branches = _branches(main_body)
    for label, variable in GUARDED_BRANCHES.items():
        assert label in branches, f"no dispatch branch for {label}"
        assert _guard_variable(branches[label]) == variable, (
            f"{label} must be blocked by an `if not {variable}: ... return` guard"
        )


def test_ingest_and_qc_branches_are_not_role_gated(main_body) -> None:
    branches = _branches(main_body)
    for label in (INGEST, QC):
        assert label in branches, f"no dispatch branch for {label}"
        assert _guard_variable(branches[label]) is None, (
            f"{label} must stay reachable for every project-authorized role"
        )


def test_category_literals_never_leak_analysis_to_a_plain_role(main_body) -> None:
    literals = _category_literals(main_body)
    assert literals, "no `categories` list literal was found in main()"

    admin_lists = [item for item in literals if PIPELINE_BUILDER in item]
    assert admin_lists, "the administrator category list is missing"
    for item in admin_lists:
        assert SETTINGS in item
        for label in (FMRI, DMRI, COMPARISON):
            assert label in item

    analyst_lists = [
        item
        for item in literals
        if FMRI in item and PIPELINE_BUILDER not in item
    ]
    assert analyst_lists, "the analyst category list is missing"
    for item in analyst_lists:
        assert item == [INGEST, QC, FMRI, DMRI, COMPARISON]
        assert SETTINGS not in item

    restricted = [item for item in literals if FMRI not in item]
    assert restricted, "the ingest + QC category list is missing"
    for item in restricted:
        assert item == [INGEST, QC]


def test_identity_confirm_does_not_grant_admin_or_analysis_and_fresh_checks_exist() -> None:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
    from utils.auth import can_analyze, can_confirm_identity, is_admin

    ra_reviewer = {
        "username": "ra1",
        "role": "ra",
        "projects": ["longevity"],
        "disabled": False,
        "permissions": ["identity_confirm"],
    }
    assert can_confirm_identity(ra_reviewer) is True
    assert is_admin(ra_reviewer) is False
    assert can_analyze(ra_reviewer) is False

    # Review & Commit keeps unresolved-case override strictly under `if admin:`.
    review_src = (
        REPO_ROOT / "neuconn_app" / "pages_ingest" / "02_review_commit.py"
    ).read_text(encoding="utf-8")
    review_tree = ast.parse(review_src)
    found_admin_override = False
    for node in ast.walk(review_tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "admin":
            body_text = ast.unparse(node)
            if "Administrator override: commit despite unresolved identity cases" in body_text:
                found_admin_override = True
                break
    assert found_admin_override, (
        "unresolved identity-case override must stay gated by `if admin:`"
    )
    assert review_src.count("current_account(") >= 2
    assert "verify_account=True" in review_src

    verify_src = (
        REPO_ROOT / "neuconn_app" / "pages_ingest" / "06_verify_identity.py"
    ).read_text(encoding="utf-8")
    assert "current_account(" in verify_src
