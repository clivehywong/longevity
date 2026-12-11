#!/usr/bin/env python
"""AST discovery + privacy scan of user-facing strings (Track A stage A2).

Scope is taken from the **A1 canonical inventory**
(``docs/developer/ui-page-inventory.json``): every custom-navigation page source
and every reviewed shared renderer.

For each source the module is AST-parsed (never imported or executed) and the
string literals handed to Streamlit *display* calls are extracted, then run
through the shared privacy rules in ``script/privacy_scan.py``.

**No allowlist is applied.** Pre-existing legacy violations are reported in a
machine-readable handoff for A3, which owns the committed exception
registry/ratchet. This script therefore never fails the build on legacy
findings; it only reports them.

Usage
-----
    python script/scan_user_facing_strings.py
    python script/scan_user_facing_strings.py --json-out docs/developer/a2-user-facing-string-findings.json
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "script"))

import privacy_scan  # noqa: E402

BASELINE = REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"
DEFAULT_OUT = REPO_ROOT / "docs" / "developer" / "a2-user-facing-string-findings.json"
PRIVACY_EXCEPTIONS_PATH = Path(
    "neuconn_app/config/ui_help/exception_registry.json"
)
#: A3-owned machine-readable registry. Read (never modified) so the reviewed
#: shared-helper sources come from A3's own metadata rather than a silent
#: duplicated list here.
A3_PAGE_REGISTRY_PATH = Path("neuconn_app/config/ui_help/page_registry.json")

#: Streamlit calls whose string arguments are shown to a user.
DISPLAY_CALLS = frozenset(
    {
        "title", "header", "subheader", "markdown", "write", "caption", "info",
        "success", "warning", "error", "exception", "text", "code", "button",
        "checkbox", "toggle", "radio", "selectbox", "multiselect", "text_input",
        "text_area", "number_input", "slider", "select_slider", "file_uploader",
        "download_button", "form_submit_button", "expander", "tabs", "metric",
        "toast", "status", "dialog", "popover",
    }
)

#: Keyword arguments that carry user-visible text.
DISPLAY_KEYWORDS = frozenset(
    {"label", "options", "help", "placeholder", "caption", "value", "body"}
)


#: Streamlit column-config constructors whose string arguments are user-facing.
COLUMN_CONFIG_TYPES = frozenset(
    {
        "TextColumn", "NumberColumn", "SelectboxColumn", "CheckboxColumn",
        "DateColumn", "TimeColumn", "DatetimeColumn", "ImageColumn",
        "LineChartColumn", "BarChartColumn", "ProgressColumn",
        "ListColumn", "LinkColumn", "MultiselectColumn", "JSONColumn",
    }
)


def _is_column_config_call(node: ast.Call) -> str | None:
    """Return the column type for ``st.column_config.<Type>(...)``."""
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in COLUMN_CONFIG_TYPES:
        return None
    owner = func.value
    if (
        isinstance(owner, ast.Attribute)
        and owner.attr == "column_config"
        and isinstance(owner.value, ast.Name)
        and owner.value.id == "st"
    ):
        return func.attr
    return None


def _is_display_call(node: ast.Call) -> str | None:
    """Return the widget name if *node* is ``st.<display>`` / ``st.sidebar.<display>``."""
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in DISPLAY_CALLS:
        return None
    owner = func.value
    if isinstance(owner, ast.Name) and owner.id == "st":
        return func.attr
    if (
        isinstance(owner, ast.Attribute)
        and owner.attr == "sidebar"
        and isinstance(owner.value, ast.Name)
        and owner.value.id == "st"
    ):
        return func.attr
    return None


def _string_parts(node: ast.AST) -> list[str]:
    """Static string parts of a literal, f-string, or concatenation."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out: list[str] = []
        for value in node.values:
            out.extend(_string_parts(value))
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _string_parts(node.left) + _string_parts(node.right)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for element in node.elts:
            out.extend(_string_parts(element))
        return out
    if isinstance(node, ast.Dict):
        out = []
        for key in node.keys:
            if key is not None:
                out.extend(_string_parts(key))
        for value in node.values:
            out.extend(_string_parts(value))
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "format":
            return _string_parts(node.func.value)
    return []


class ScanError(RuntimeError):
    """Raised when a canonical source cannot be read or parsed.

    A3 requires this scanner to **fail closed**: a syntax error, read error or
    undecodable source must never be reported as a clean, empty scan.
    """


def extract_user_facing_strings(source: str, *, origin: str) -> list[dict[str, Any]]:
    """Return ``[{line, call, text}]`` for user-visible strings in *source*."""
    import warnings

    try:
        with warnings.catch_warnings():
            # Some legacy page sources contain invalid escape sequences; that is
            # a lint concern for another stage, not a scan failure.
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except SyntaxError as exc:
        raise ScanError(f"{origin}: cannot parse source: {exc}") from exc

    found: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        widget = _is_display_call(node)
        column_type = None
        if widget is None:
            column_type = _is_column_config_call(node)
            if column_type is None:
                continue
        args: list[ast.AST] = list(node.args)
        for keyword in node.keywords:
            if keyword.arg in DISPLAY_KEYWORDS:
                args.append(keyword.value)
        for arg in args:
            for text in _string_parts(arg):
                if text.strip():
                    call_name = (
                        f"st.{widget}"
                        if widget is not None
                        else f"st.column_config.{column_type}"
                    )
                    found.append(
                        {"line": node.lineno, "call": call_name, "text": text}
                    )
    return sorted(found, key=lambda item: (item["line"], item["text"]))


def scan_source(path: Path) -> list[dict[str, Any]]:
    """Scan one source file's user-facing strings; return findings.

    Fails closed: any read/decode/parse problem raises ``ScanError``.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ScanError(f"{path}: cannot read source: {exc}") from exc
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ScanError(f"{path}: source is not valid UTF-8: {exc}") from exc

    findings: list[dict[str, Any]] = []
    rel = path.relative_to(REPO_ROOT).as_posix() if path.is_relative_to(REPO_ROOT) else path.as_posix()

    for entry in extract_user_facing_strings(source, origin=rel):
        text = entry["text"]
        for rule, pattern in privacy_scan.RULES.items():
            match = pattern.search(text)
            if match:
                findings.append(
                    {
                        "path": rel,
                        "line": entry["line"],
                        "call": entry["call"],
                        "rule": rule,
                        "detail": match.group(0)[:160],
                        "text": text[:200],
                    }
                )
        for rule, (context, value) in privacy_scan.CONTEXT_RULES.items():
            if context.search(text):
                match = value.search(text)
                if match:
                    findings.append(
                        {
                            "path": rel,
                            "line": entry["line"],
                            "call": entry["call"],
                            "rule": rule,
                            "detail": match.group(0)[:160],
                            "text": text[:200],
                        }
                    )
    return findings


def canonical_sources(baseline: dict[str, Any]) -> list[str]:
    """Canonical scope = A1 custom routes + NATIVE routes + reviewed shared renderers.

    A2 omitted native pages; A3 closes that gap. A3 additionally registers
    reviewed page-internal shared helpers, which are read from A3's own
    registry by :func:`a3_shared_helper_sources`.
    """
    inventory = baseline["inventory"]
    paths = {route["source_path"] for route in inventory["custom_routes"]}
    paths |= {route["source_path"] for route in inventory["native_routes"]}
    paths |= {entry["defined_in"] for entry in inventory["shared_renderers"]}
    return sorted(paths)


def a3_shared_helper_sources(repo_root: Path) -> list[str]:
    """Reviewed shared-helper sources from the A3 page registry.

    Read-only: A3 owns this file. If it is absent or malformed the caller must
    fail closed rather than silently narrowing the privacy scope.
    """
    path = repo_root / A3_PAGE_REGISTRY_PATH
    if not path.is_file():
        raise ScanError(f"A3 page registry missing: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"cannot read A3 page registry {path}: {exc}") from exc

    helpers = document.get("shared_helpers")
    if not isinstance(helpers, list) or not helpers:
        raise ScanError(
            f"A3 page registry {path} has no 'shared_helpers' entries; "
            "reviewed shared UI code would escape the privacy scope"
        )

    sources: list[str] = []
    for entry in helpers:
        source = entry.get("source_path")
        if not source:
            raise ScanError(f"A3 shared_helper entry without source_path: {entry!r}")
        if not (repo_root / source).is_file():
            raise ScanError(f"A3 shared_helper source does not exist: {source}")
        sources.append(source)
    return sorted(set(sources))


def full_canonical_sources(repo_root: Path, baseline: dict[str, Any]) -> list[str]:
    """A1 canonical sources plus A3 reviewed shared helpers, deduplicated."""
    return sorted(set(canonical_sources(baseline)) | set(a3_shared_helper_sources(repo_root)))


def build_report(repo_root: Path) -> dict[str, Any]:
    baseline = json.loads((repo_root / BASELINE.relative_to(REPO_ROOT)).read_text(encoding="utf-8"))
    sources = full_canonical_sources(repo_root, baseline)
    a1_sources = canonical_sources(baseline)
    helper_sources = a3_shared_helper_sources(repo_root)

    findings: list[dict[str, Any]] = []
    scanned: list[str] = []
    for rel in sources:
        path = repo_root / rel
        if not path.is_file():
            # Fail closed: a missing canonical source is an error, not a clean scan.
            raise ScanError(f"canonical source does not exist: {rel}")
        scanned.append(rel)
        findings.extend(scan_source(path))

    findings.sort(key=lambda item: (item["path"], item["line"], item["rule"]))

    by_rule: dict[str, int] = {}
    by_path: dict[str, int] = {}
    for finding in findings:
        by_rule[finding["rule"]] = by_rule.get(finding["rule"], 0) + 1
        by_path[finding["path"]] = by_path.get(finding["path"], 0) + 1

    return {
        "stage": "A3",
        "generated_by": "script/scan_user_facing_strings.py",
        "command": "python script/scan_user_facing_strings.py",
        "scope": {
            "source": "docs/developer/ui-page-inventory.json (A1 canonical inventory)",
            "canonical_sources": sources,
            "a1_canonical_sources": a1_sources,
            "a3_shared_helper_sources": helper_sources,
            "scanned_sources": scanned,
            "includes_native_pages": True,
            "includes_a3_shared_helpers": True,
            "extraction": (
                "AST-parsed string literals passed to st.<display> and "
                "st.sidebar.<display> calls; modules are never imported. "
                "Syntax/read/decode errors fail closed."
            ),
        },
        "policy": {
            "allowlist_applied": False,
            "owner": "A3",
            "note": (
                "Findings must be registered as exact privacy exceptions in "
                "neuconn_app/config/ui_help/exception_registry.json. "
                "script/scan_user_facing_strings.py --gate enforces this."
            ),
        },
        "summary": {
            "total_findings": len(findings),
            "by_rule": dict(sorted(by_rule.items())),
            "by_path": dict(sorted(by_path.items())),
        },
        "findings": findings,
    }


def load_privacy_exceptions(repo_root: Path) -> list[dict[str, Any]]:
    path = repo_root / PRIVACY_EXCEPTIONS_PATH
    if not path.is_file():
        raise ScanError(f"privacy exception registry missing: {path}")
    document = json.loads(path.read_text(encoding="utf-8"))
    return [
        entry
        for entry in document.get("exceptions", [])
        if entry.get("family") == "privacy"
    ]


def _finding_key(finding: dict[str, Any]) -> tuple[str, int, str, str]:
    """Exact finding anchor. The raw detail is hashed, never stored verbatim."""
    detail = finding["detail"]
    digest = hashlib.sha256(detail.encode("utf-8")).hexdigest()[:32]
    return (finding["path"], finding["line"], finding["rule"], digest)


def gate(report: dict[str, Any], exceptions: list[dict[str, Any]]) -> list[str]:
    """Return a list of gate violations (empty means the gate passes)."""
    problems: list[str] = []

    registered: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    for entry in exceptions:
        anchor = entry.get("anchor", {})
        key = (
            anchor.get("path", ""),
            anchor.get("line", -1),
            anchor.get("rule", ""),
            anchor.get("detail_sha256", ""),
        )
        if key in registered:
            problems.append(f"duplicate privacy exception anchor: {key}")
        registered[key] = entry

    found_keys = {_finding_key(finding) for finding in report["findings"]}

    for key in sorted(found_keys - set(registered)):
        problems.append(f"unregistered privacy finding: {key}")

    for key in sorted(set(registered) - found_keys):
        problems.append(f"stale privacy exception (no matching finding): {key}")

    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json-out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--gate",
        action="store_true",
        help=(
            "fail on any finding not exactly registered as a privacy exception, "
            "and on stale/extra privacy exceptions"
        ),
    )
    args = parser.parse_args(argv)

    try:
        report = build_report(REPO_ROOT)
    except ScanError as exc:
        print(f"SCAN FAILED (fail-closed): {exc}", file=sys.stderr)
        return 2

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"wrote {args.json_out}")
    print(f"  canonical sources: {len(report['scope']['canonical_sources'])}")
    print(f"  scanned sources:   {len(report['scope']['scanned_sources'])}")
    print(f"  total findings:    {report['summary']['total_findings']}")
    for rule, count in report["summary"]["by_rule"].items():
        print(f"    {rule}: {count}")

    if not args.gate:
        return 0

    try:
        exceptions = load_privacy_exceptions(REPO_ROOT)
    except ScanError as exc:
        print(f"GATE FAILED: {exc}", file=sys.stderr)
        return 2

    problems = gate(report, exceptions)
    if problems:
        print(f"\nGATE FAILED: {len(problems)} problem(s)", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print(f"\nGATE OK: {len(report['findings'])} finding(s), "
          f"{len(exceptions)} exact privacy exception(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
