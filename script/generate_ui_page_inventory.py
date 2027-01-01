#!/usr/bin/env python
"""Generate the canonical NeuConn UI page inventory (Track A, stage A1).

The inventory is derived by **static AST analysis** of ``neuconn_app/app.py``.
No page module is imported or executed, so the generator has no dependency on
runtime state (auth, config, BIDS data, HPC, Papaya).

What is derived
---------------
* ``custom_routes``      -- every page reachable through the hand-rolled
  sidebar navigation in ``app.py`` (the ``st.sidebar.radio`` /
  ``st.sidebar.selectbox`` hierarchy that dispatches through
  ``importlib.util.spec_from_file_location`` + ``module.render()``).
* ``placeholder_routes`` -- navigation options that are declared but render no
  page (e.g. ``st.info("🚧 ...")``).  They are *not* runtime pages.
* ``shared_renderers``   -- render helpers that are explicitly identified by
  review of ``app.py``'s imports/call sites.  They are **not** discovered by
  globbing ``neuconn_app/utils/``.
* ``native_routes``      -- files in ``neuconn_app/pages/`` that Streamlit's
  v1 multipage mechanism exposes.  Their reachability is asserted empirically
  by ``tests/ui_inventory/test_a1_native_route_probe.py``.

Deliberate exclusions
---------------------
* ``argparse`` and any non-Streamlit call never contributes a route.
* Only ``st.sidebar.<radio|selectbox|multiselect>`` counts as a navigation
  selector.
* Files under ``neuconn_app/utils/`` are never treated as pages; a page must
  be dispatched by ``app.py``.

Reproducibility
---------------
The payload contains no wall-clock timestamp, so regenerating with the same
inputs yields byte-identical output.  ``inputs`` records a SHA-256 for every
file the inventory was derived from, and ``payload_sha256`` hashes the payload
itself (everything except the volatile ``environment`` block).

Usage
-----
    python script/generate_ui_page_inventory.py            # write baseline
    python script/generate_ui_page_inventory.py --check    # verify baseline
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "1.0.0"
STAGE = "A1"

APP_ENTRY = "neuconn_app/app.py"
APP_DIR = "neuconn_app"
NATIVE_PAGES_DIR = "neuconn_app/pages"
LEGACY_PAGES_DIR = "neuconn_app/legacy_pages"

#: The 8 native slugs that existed before the Track A native-route-privacy
#: retirement. They are now unreachable and are asserted as such.
#: Former filenames of the 8 retired native modules, used to derive slugs with
#: Streamlit's own derivation. The files themselves are DELETED.
RETIRED_NATIVE_FILENAMES: tuple[str, ...] = (
    "1_\u2699\ufe0f_General_QC.py",
    "2_\U0001f9e0_fMRI.py",
    "3_\U0001f517_Connectivity.py",
    "3_\U0001f517_dMRI.py",
    "4_\U0001f504_Comparison.py",
    "05_matrix_demo.py",
    "5_\u2699\ufe0f_Pipeline_Builder.py",
    "06_\U0001f4ca_Group_Statistics.py",
)

RETIRED_NATIVE_SLUGS: tuple[str, ...] = (
    "General_QC",
    "fMRI",
    "Connectivity",
    "dMRI",
    "Comparison",
    "matrix_demo",
    "Pipeline_Builder",
    "Group_Statistics",
)
OUTPUT_DEFAULT = "docs/developer/ui-page-inventory.json"

#: Sidebar widgets that can act as a navigation selector.
NAV_WIDGETS = frozenset({"radio", "selectbox", "multiselect"})

#: Names that appear inside path expressions but are never route bindings.
BUILTIN_NAMES = frozenset({"Path", "PurePath", "__file__"})

#: Call attributes that indicate an ``argparse`` interaction.  These are
#: explicitly ignored so that a future argparse-driven entry point cannot leak
#: into the navigation inventory.
ARGPARSE_ATTRS = frozenset({"add_argument", "parse_args", "parse_known_args"})
ARGPARSE_NAMES = frozenset({"ArgumentParser"})

_SLUG_RE = re.compile(r"[^0-9A-Za-z]+")

#: Native-page privacy heuristics (static text only; pages are never executed).
_ABS_PATH_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
_DERIVATIVES_RE = re.compile(r"\bderivatives\b")
_SUBJECT_SESSION_RE = re.compile(r"\bsub-\d{2,4}\b|\bses-\d{2}\b")
#: Glob patterns such as ``sub-*/`` / ``ses-*/`` also display subject/session data.
_SUBJECT_SESSION_GLOB_RE = re.compile(r"\bsub-\*|\bses-\*")
#: Interpolated identifiers that carry subject/session values in f-strings.
_SUBJECT_SESSION_IDENT_RE = re.compile(
    r"(?i)^(.*_)?(subject|session|sub_id|ses_id|subject_id|session_id)(_.*)?$"
)


class InventoryError(RuntimeError):
    """Raised when the analyzer cannot account for something it found.

    Failing loudly is deliberate: an unresolvable dispatch site would mean the
    inventory silently under-reports the runtime page set.
    """


# ---------------------------------------------------------------------------
# Small AST helpers
# ---------------------------------------------------------------------------


def _sub_bodies(stmt: ast.stmt) -> list[list[ast.stmt]]:
    """Return the nested statement lists of a compound statement."""
    out: list[list[ast.stmt]] = []
    for attr in ("body", "orelse", "finalbody"):
        value = getattr(stmt, attr, None)
        if (
            isinstance(value, list)
            and value
            and all(isinstance(item, ast.stmt) for item in value)
        ):
            out.append(value)
    for handler in getattr(stmt, "handlers", None) or []:
        out.append(handler.body)
    return out


def is_argparse_call(node: ast.AST) -> bool:
    """True for argparse constructor / option / parse calls."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name) and func.id in ARGPARSE_NAMES:
        return True
    if isinstance(func, ast.Attribute) and func.attr in ARGPARSE_ATTRS:
        return True
    return False


def _is_st_sidebar(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "sidebar"
        and isinstance(node.value, ast.Name)
        and node.value.id == "st"
    )


def sidebar_widget_call(node: ast.AST) -> str | None:
    """Return the widget name if *node* is ``st.sidebar.<nav widget>(...)``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in NAV_WIDGETS:
        return None
    if not _is_st_sidebar(func.value):
        return None
    return func.attr


def _call_options(call: ast.Call) -> ast.AST | None:
    """Extract the options argument of a Streamlit widget call."""
    node: ast.AST | None = None
    if len(call.args) >= 2:
        node = call.args[1]
    for keyword in call.keywords:
        if keyword.arg == "options":
            node = keyword.value
    return node


def _const_strs(node: ast.AST | None) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values: list[str] = []
    for element in node.elts:
        if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
            return None
        values.append(element.value)
    return values


def branch_label(test: ast.AST, selector_vars: set[str]) -> tuple[str, str] | None:
    """Return ``(selector_var, label)`` for a ``var == "label"`` navigation test."""
    if not isinstance(test, ast.Compare):
        return None
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return None
    if len(test.comparators) != 1:
        return None
    left, right = test.left, test.comparators[0]
    for maybe_var, maybe_label in ((left, right), (right, left)):
        if (
            isinstance(maybe_var, ast.Name)
            and maybe_var.id in selector_vars
            and isinstance(maybe_label, ast.Constant)
            and isinstance(maybe_label.value, str)
        ):
            return maybe_var.id, maybe_label.value
    return None


def is_load_call(node: ast.AST) -> bool:
    """True for ``importlib.util.spec_from_file_location(...)``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "spec_from_file_location"
        and not is_argparse_call(node)
    )


def iter_chain(
    node: ast.If, selector_vars: set[str]
) -> list[tuple[str | None, str | None, list[ast.stmt]]]:
    """Flatten an ``if/elif/else`` navigation chain.

    Yields ``(selector_var, label, body)``.  ``label`` is ``None`` for the
    final ``else:`` arm.
    """
    arms: list[tuple[str | None, str | None, list[ast.stmt]]] = []
    current: ast.If | None = node
    while current is not None:
        label = branch_label(current.test, selector_vars)
        if label is None:
            arms.append((None, None, [current]))
            return arms
        arms.append((label[0], label[1], current.body))
        orelse = current.orelse
        if len(orelse) == 1 and isinstance(orelse[0], ast.If):
            current = orelse[0]
            continue
        if orelse:
            arms.append((None, None, orelse))
        return arms
    return arms


def collect_selector_vars(fn: ast.FunctionDef) -> set[str]:
    """Names assigned from a ``st.sidebar`` navigation widget inside *fn*."""
    names: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign):
            continue
        if sidebar_widget_call(node.value) is None:
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


def find_nav_chains(body: Iterable[ast.stmt], selector_vars: set[str]) -> list[ast.If]:
    """Find navigation branch-chain roots in *body* (without descending into them)."""
    chains: list[ast.If] = []
    for stmt in body:
        if isinstance(stmt, ast.If) and branch_label(stmt.test, selector_vars) is not None:
            chains.append(stmt)
            continue
        for sub in _sub_bodies(stmt):
            chains.extend(find_nav_chains(sub, selector_vars))
    return chains


_SIMPLE_STMTS = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Return)


def collect_loads(
    body: Iterable[ast.stmt], selector_vars: set[str], out: list[ast.Call]
) -> None:
    """Collect dispatch sites in *body*, skipping navigation branch subtrees."""
    for stmt in body:
        if isinstance(stmt, ast.If) and branch_label(stmt.test, selector_vars) is not None:
            continue
        if isinstance(stmt, _SIMPLE_STMTS):
            for node in ast.walk(stmt):
                if is_load_call(node):
                    out.append(node)
        else:
            for sub in _sub_bodies(stmt):
                collect_loads(sub, selector_vars, out)


def collect_calls_to(
    body: Iterable[ast.stmt], selector_vars: set[str], names: set[str]
) -> list[tuple[str, int]]:
    """Find ``name(...)`` calls in *body*, skipping navigation branch subtrees."""
    found: list[tuple[str, int]] = []
    for stmt in body:
        if isinstance(stmt, ast.If) and branch_label(stmt.test, selector_vars) is not None:
            continue
        if isinstance(stmt, _SIMPLE_STMTS):
            for node in ast.walk(stmt):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in names
                    and not is_argparse_call(node)
                ):
                    found.append((node.func.id, node.lineno))
        else:
            for sub in _sub_bodies(stmt):
                found.extend(collect_calls_to(sub, selector_vars, names))
    return found


# ---------------------------------------------------------------------------
# Region scanning: selectors, bindings, dict dispatch tables
# ---------------------------------------------------------------------------


class Region:
    """Bindings and declarations visible at one navigation node."""

    def __init__(self) -> None:
        self.selector_options: dict[str, list[str]] = {}
        self.expr_bindings: dict[str, ast.AST] = {}
        self.list_literals: dict[str, list[list[str]]] = {}
        self.appends: dict[str, list[str]] = {}
        self.tuple_bindings: dict[str, tuple[str, int]] = {}
        self.dicts: dict[str, dict[str, tuple[str, str]]] = {}
        self.assigned_names: set[str] = set()

    def add_options(self, var: str, options: list[str]) -> None:
        current = self.selector_options.setdefault(var, [])
        for option in options:
            if option not in current:
                current.append(option)

    def add_append(self, var: str, option: str) -> None:
        current = self.appends.setdefault(var, [])
        if option not in current:
            current.append(option)

    def resolve_options(self, name: str) -> list[str]:
        """Union of every list literal and ``.append`` bound to *name*.

        Union (not last-wins) is required because navigation option lists in
        ``app.py`` are assigned conditionally, e.g. ``categories`` in
        ``main()`` has three different literals depending on project/admin.
        """
        out: list[str] = []
        for literal in self.list_literals.get(name, []):
            for option in literal:
                if option not in out:
                    out.append(option)
        for option in self.appends.get(name, []):
            if option not in out:
                out.append(option)
        return out


def _dict_of_str_pairs(node: ast.Dict) -> dict[str, tuple[str, str]] | None:
    """Return ``{label: (first, second)}`` for a dict of 2-string tuples."""
    table: dict[str, tuple[str, str]] = {}
    for key, value in zip(node.keys, node.values):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            return None
        if not isinstance(value, ast.Tuple) or len(value.elts) != 2:
            return None
        pair: list[str] = []
        for element in value.elts:
            if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
                return None
            pair.append(element.value)
        table[key.value] = (pair[0], pair[1])
    return table


def _scan_region(body: Iterable[ast.stmt], region: Region, selector_vars: set[str]) -> None:
    for stmt in body:
        if isinstance(stmt, ast.If) and branch_label(stmt.test, selector_vars) is not None:
            continue

        if isinstance(stmt, ast.Assign):
            value = stmt.value
            if sidebar_widget_call(value) is not None:
                call = value
                assert isinstance(call, ast.Call)
                options_node = _call_options(call)
                for target in stmt.targets:
                    if not isinstance(target, ast.Name):
                        continue
                    region.assigned_names.add(target.id)
                    literal = _const_strs(options_node)
                    if literal is not None:
                        region.add_options(target.id, literal)
                    elif isinstance(options_node, ast.Name):
                        resolved = region.resolve_options(options_node.id)
                        if resolved:
                            region.add_options(target.id, resolved)
            elif isinstance(value, ast.Dict):
                table = _dict_of_str_pairs(value)
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and table is not None:
                        region.dicts[target.id] = table
                        region.assigned_names.add(target.id)
            else:
                literal = _const_strs(value)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        region.expr_bindings[target.id] = value
                        region.assigned_names.add(target.id)
                        if literal is not None:
                            region.list_literals.setdefault(target.id, []).append(literal)
                    elif isinstance(target, ast.Tuple):
                        names = [e for e in target.elts if isinstance(e, ast.Name)]
                        if (
                            len(names) == len(target.elts)
                            and isinstance(value, ast.Subscript)
                            and isinstance(value.value, ast.Name)
                        ):
                            for position, name_node in enumerate(names):
                                region.tuple_bindings[name_node.id] = (
                                    value.value.id,
                                    position,
                                )
                                region.assigned_names.add(name_node.id)

        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "append"
                and isinstance(call.func.value, ast.Name)
                and call.args
                and isinstance(call.args[0], ast.Constant)
                and isinstance(call.args[0].value, str)
            ):
                region.add_append(call.func.value.id, call.args[0].value)

        for sub in _sub_bodies(stmt):
            _scan_region(sub, region, selector_vars)


def required_names(expr: ast.AST) -> set[str]:
    return {
        node.id
        for node in ast.walk(expr)
        if isinstance(node, ast.Name) and node.id not in BUILTIN_NAMES
    }


def _is_path_file_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in BUILTIN_NAMES
        and bool(node.args)
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "__file__"
    )


def resolve_path_expr(expr: ast.AST, bindings: dict[str, str]) -> str:
    """Resolve a ``Path(__file__).parent / "a" / "b.py"`` expression."""
    parts: list[str] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            walk(node.left)
            walk(node.right)
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            parts.append(node.value)
            return
        if isinstance(node, ast.Name):
            if node.id in bindings:
                parts.append(bindings[node.id])
                return
            raise InventoryError(f"unbound name {node.id!r} in path expression")
        if _is_path_file_call(node):
            parts.append(APP_DIR)
            return
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            if _is_path_file_call(node.value):
                parts.append(APP_DIR)
                return
        raise InventoryError(f"cannot resolve path expression: {ast.dump(expr)}")

    walk(expr)
    return "/".join(parts)


def resolve_module_arg(expr: ast.AST, bindings: dict[str, str]) -> str:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Name) and expr.id in bindings:
        return bindings[expr.id]
    raise InventoryError(f"cannot resolve module name argument: {ast.dump(expr)}")


# ---------------------------------------------------------------------------
# Route extraction
# ---------------------------------------------------------------------------


def slugify(label: str) -> str:
    return _SLUG_RE.sub("-", label).strip("-").lower()


def route_id(prefix: str, labels: list[str]) -> str:
    return prefix + "/" + "/".join(slugify(label) for label in labels)


class RouteCollector:
    def __init__(self) -> None:
        self.routes: list[dict[str, Any]] = []
        self.placeholders: list[dict[str, Any]] = []
        self.unresolved: list[dict[str, Any]] = []
        self.option_mismatches: list[dict[str, Any]] = []
        self.unresolvable_selectors: list[dict[str, Any]] = []
        self.deferred_arm_gaps: list[dict[str, Any]] = []
        self.load_sites: list[dict[str, Any]] = []
        self.accounted_loads: set[int] = set()
        self.declared_paths: set[tuple[str, ...]] = set()
        self._visited: set[tuple[str, tuple[str, ...]]] = set()

    def add_route(
        self,
        labels: list[str],
        module_name: str,
        source_path: str,
        load_line: int,
        pattern: str,
        function: str,
    ) -> None:
        self.routes.append(
            {
                "id": route_id("custom", labels),
                "kind": "custom",
                "category": labels[0] if labels else "",
                "labels": list(labels),
                "label": labels[-1] if labels else "",
                "module_name": module_name,
                "source_path": source_path,
                "load_site_line": load_line,
                "dispatch_pattern": pattern,
                "dispatch_function": function,
            }
        )

    def add_placeholder(self, labels: list[str], reason: str) -> None:
        self.placeholders.append(
            {
                "id": route_id("custom", labels),
                "kind": "placeholder",
                "category": labels[0] if labels else "",
                "labels": list(labels),
                "label": labels[-1] if labels else "",
                "reason": reason,
            }
        )


def _resolve_loads_at_node(
    loads: list[ast.Call],
    region: Region,
    labels: list[str],
    function: str,
    collector: RouteCollector,
) -> tuple[set[int], list[tuple[ast.Call, dict[str, Any]]]]:
    """Try to resolve every dispatch site using *region*'s bindings.

    Returns ``(resolved_call_ids, unresolved)`` where ``unresolved`` pairs each
    failing call with a diagnostic record.  The caller decides whether an
    unresolved call is fatal (root) or merely not attributable here (pending).
    """
    resolved: set[int] = set()
    unresolved: list[tuple[ast.Call, dict[str, Any]]] = []

    def fail(call: ast.Call, reason: str) -> None:
        unresolved.append(
            (call, {"line": call.lineno, "function": function, "reason": reason})
        )

    for load in loads:
        if len(load.args) < 2:
            fail(load, "fewer than 2 arguments")
            continue
        mod_arg, path_arg = load.args[0], load.args[1]
        needed = required_names(path_arg) | required_names(mod_arg)

        missing = sorted(name for name in needed if name not in region.assigned_names)
        if missing:
            fail(load, f"unbound names {missing}")
            continue

        # Dict-dispatch: every needed name comes from one dict subscript unpack.
        if needed and all(name in region.tuple_bindings for name in needed):
            dict_names = {region.tuple_bindings[name][0] for name in needed}
            if len(dict_names) != 1:
                fail(load, f"tuple dispatch spans dicts {sorted(dict_names)}")
                continue
            dict_name = dict_names.pop()
            table = region.dicts.get(dict_name)
            if table is None:
                fail(load, f"dispatch dict {dict_name!r} not found")
                continue
            if not table:
                fail(load, f"dispatch dict {dict_name!r} is empty")
                continue
            emitted = 0
            for option_label in sorted(table):
                values = table[option_label]
                bindings = {
                    name: values[region.tuple_bindings[name][1]] for name in needed
                }
                try:
                    source_path = resolve_path_expr(path_arg, bindings)
                    module_name = resolve_module_arg(mod_arg, bindings)
                except InventoryError as exc:
                    fail(load, str(exc))
                    emitted = 0
                    break
                collector.add_route(
                    labels + [option_label],
                    module_name,
                    source_path,
                    load.lineno,
                    "dict_dispatch",
                    function,
                )
                emitted += 1
            if emitted:
                collector.load_sites.append(
                    {
                        "line": load.lineno,
                        "function": function,
                        "pattern": "dict_dispatch",
                        "expanded_routes": emitted,
                    }
                )
                resolved.add(id(load))
                collector.accounted_loads.add(id(load))
            continue

        bindings = {}
        failed = False
        for name in sorted(needed):
            if name in region.tuple_bindings:
                fail(load, f"mixed tuple/expression binding for {name!r}")
                failed = True
                break
            expr = region.expr_bindings.get(name)
            if expr is None:
                fail(load, f"no expression binding for {name!r}")
                failed = True
                break
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                bindings[name] = expr.value
            else:
                try:
                    bindings[name] = resolve_path_expr(expr, bindings)
                except InventoryError as exc:
                    fail(load, f"cannot resolve binding for {name!r}: {exc}")
                    failed = True
                    break
        if failed:
            continue

        try:
            source_path = resolve_path_expr(path_arg, bindings)
            module_name = resolve_module_arg(mod_arg, bindings)
        except InventoryError as exc:
            fail(load, str(exc))
            continue

        pattern = "inline_constant" if not needed else "branch_assignment"
        collector.add_route(
            labels, module_name, source_path, load.lineno, pattern, function
        )
        collector.load_sites.append(
            {
                "line": load.lineno,
                "function": function,
                "pattern": pattern,
                "expanded_routes": 1,
            }
        )
        resolved.add(id(load))
        collector.accounted_loads.add(id(load))

    return resolved, unresolved


def _record_declared(
    region: Region, labels: list[str], collector: RouteCollector
) -> None:
    for _var, options in region.selector_options.items():
        for option in options:
            collector.declared_paths.add(tuple(labels + [option]))


class Pending:
    """Dispatch sites whose bindings live in a deeper navigation node.

    A load found at node *N* may only be resolved at *N* or at a descendant of
    *N* -- never in a sibling arm.  ``_walk_node`` therefore takes a **copy** of
    its parent's pending set, and consumed marks are propagated back up so the
    owning node can tell whether its own loads were ever resolved.

    Loads are retried at every descendant (not removed on first success)
    because a deferred dispatch such as
    ``spec_from_file_location(module_name, page_path)`` is bound once per
    navigation arm and must yield one route per arm.
    """

    def __init__(self, inherited: "Pending | None" = None) -> None:
        self.loads: list[ast.Call] = list(inherited.loads) if inherited else []
        self.records: dict[int, dict[str, Any]] = (
            dict(inherited.records) if inherited else {}
        )
        self.consumed: set[int] = set(inherited.consumed) if inherited else set()
        self.own: list[int] = []

    def add(self, load: ast.Call, record: dict[str, Any]) -> None:
        key = id(load)
        if key not in self.records:
            self.loads.append(load)
            self.records[key] = record
            self.own.append(key)

    def mark(self, resolved_ids: set[int]) -> None:
        self.consumed |= resolved_ids

    def candidates(self, region: Region) -> list[ast.Call]:
        out: list[ast.Call] = []
        for load in self.loads:
            if id(load) in self.consumed:
                continue
            if len(load.args) < 2:
                continue
            needed = required_names(load.args[1]) | required_names(load.args[0])
            if needed and needed <= region.assigned_names:
                out.append(load)
        return out

    def unconsumed_own(self) -> list[dict[str, Any]]:
        return [
            self.records[key] for key in self.own if key not in self.consumed
        ]


def _walk_chains(
    body: list[ast.stmt],
    labels: list[str],
    region: Region,
    selector_vars: set[str],
    fn: ast.FunctionDef,
    functions: dict[str, ast.FunctionDef],
    collector: RouteCollector,
    pending: Pending,
) -> set[int]:
    consumed: set[int] = set()
    for chain in find_nav_chains(body, selector_vars):
        arms = iter_chain(chain, selector_vars)
        handled = {label for _var, label, _b in arms if label is not None}
        var_for_chain = next((var for var, _label, _b in arms if var), None)
        declared = region.selector_options.get(var_for_chain or "", [])
        if var_for_chain is not None and not declared:
            collector.unresolvable_selectors.append(
                {
                    "function": fn.name,
                    "selector": var_for_chain,
                    "line": chain.lineno,
                }
            )

        for var, label, arm_body in arms:
            if label is not None:
                if declared and label not in declared:
                    collector.option_mismatches.append(
                        {
                            "function": fn.name,
                            "selector": var,
                            "branch_label": label,
                            "line": chain.lineno,
                        }
                    )
                arm_consumed = _walk_node(
                    arm_body,
                    labels + [label],
                    fn,
                    functions,
                    collector,
                    selector_vars,
                    pending,
                )
                consumed |= arm_consumed
                _record_arm_gap(
                    collector, pending, arm_consumed, fn.name, label, chain.lineno
                )
            else:
                if var_for_chain is None:
                    continue
                else_labels = [opt for opt in declared if opt not in handled]
                for option in else_labels:
                    arm_consumed = _walk_node(
                        arm_body,
                        labels + [option],
                        fn,
                        functions,
                        collector,
                        selector_vars,
                        pending,
                    )
                    consumed |= arm_consumed
                    _record_arm_gap(
                        collector, pending, arm_consumed, fn.name, option, chain.lineno
                    )

        # Declared options with neither an explicit branch nor an ``else`` arm
        # still form an implicit arm. Walking them is required so a deferred
        # dispatch bound only in a sibling arm is detected as a gap.
        has_else_arm = any(label is None and var is None for var, label, _b in arms)
        if var_for_chain is not None and not has_else_arm:
            for option in [opt for opt in declared if opt not in handled]:
                arm_consumed = _walk_node(
                    [],
                    labels + [option],
                    fn,
                    functions,
                    collector,
                    selector_vars,
                    pending,
                )
                consumed |= arm_consumed
                _record_arm_gap(
                    collector, pending, arm_consumed, fn.name, option, chain.lineno
                )
    return consumed


def _record_arm_gap(
    collector: RouteCollector,
    pending: Pending,
    arm_consumed: set[int],
    function: str,
    arm_label: str,
    line: int,
) -> None:
    """A deferred dispatch must be bound in EVERY arm it sits above.

    If one arm cannot resolve a pending dispatch, the model would silently
    under-report that arm; fail closed instead.
    """
    for load in pending.loads:
        if id(load) in pending.consumed:
            continue
        if id(load) not in arm_consumed:
            collector.deferred_arm_gaps.append(
                {
                    "function": function,
                    "arm_label": arm_label,
                    "line": load.lineno,
                    "chain_line": line,
                }
            )


def _walk_node(
    body: list[ast.stmt],
    labels: list[str],
    fn: ast.FunctionDef,
    functions: dict[str, ast.FunctionDef],
    collector: RouteCollector,
    selector_vars: set[str],
    parent_pending: Pending,
) -> set[int]:
    """Process one navigation arm body as a node; return consumed load ids."""
    pending = Pending(parent_pending)

    region = Region()
    _scan_region(body, region, selector_vars)
    _record_declared(region, labels, collector)

    loads: list[ast.Call] = []
    collect_loads(body, selector_vars, loads)
    resolved, unresolved = _resolve_loads_at_node(
        loads, region, labels, fn.name, collector
    )
    pending.mark(resolved)
    for load, record in unresolved:
        pending.add(load, record)

    candidates = pending.candidates(region)
    if candidates:
        resolved_pending, _ = _resolve_loads_at_node(
            candidates, region, labels, fn.name, collector
        )
        pending.mark(resolved_pending)

    pending.mark(
        _walk_chains(
            body,
            labels,
            region,
            selector_vars,
            fn,
            functions,
            collector,
            pending,
        )
    )

    collector.unresolved.extend(pending.unconsumed_own())

    render_names = {
        name for name in functions if name.startswith("render_") and name != fn.name
    }
    for callee, _line in collect_calls_to(body, selector_vars, render_names):
        target = functions.get(callee)
        if target is not None:
            _walk_function(target, labels, functions, collector)

    return pending.consumed


def _walk_function(
    fn: ast.FunctionDef,
    labels: list[str],
    functions: dict[str, ast.FunctionDef],
    collector: RouteCollector,
) -> None:
    key = (fn.name, tuple(labels))
    if key in collector._visited:
        return
    collector._visited.add(key)

    selector_vars = collect_selector_vars(fn)
    region = Region()
    _scan_region(fn.body, region, selector_vars)
    _record_declared(region, labels, collector)

    root_loads: list[ast.Call] = []
    collect_loads(fn.body, selector_vars, root_loads)

    pending = Pending()
    resolved, unresolved = _resolve_loads_at_node(
        root_loads, region, labels, fn.name, collector
    )
    pending.mark(resolved)
    for load, record in unresolved:
        pending.add(load, record)

    pending.mark(
        _walk_chains(
            fn.body,
            labels,
            region,
            selector_vars,
            fn,
            functions,
            collector,
            pending,
        )
    )

    collector.unresolved.extend(pending.unconsumed_own())

    render_names = {
        name for name in functions if name.startswith("render_") and name != fn.name
    }
    for callee, _line in collect_calls_to(fn.body, selector_vars, render_names):
        target = functions.get(callee)
        if target is not None:
            _walk_function(target, labels, functions, collector)


def _finalize_placeholders(collector: RouteCollector) -> None:
    """Every declared leaf option with no route beneath it is a placeholder."""
    route_paths = {tuple(route["labels"]) for route in collector.routes}
    for path in sorted(collector.declared_paths):
        if path in route_paths:
            continue
        if any(
            len(route_path) > len(path) and route_path[: len(path)] == path
            for route_path in route_paths
        ):
            continue
        if any(
            len(other) > len(path) and other[: len(path)] == path
            for other in collector.declared_paths
        ):
            # Intermediate node; its leaves decide.
            continue
        collector.add_placeholder(
            list(path),
            "declared sidebar navigation option with no app.py dispatch",
        )


# ---------------------------------------------------------------------------
# Shared renderers (reviewed, not globbed)
# ---------------------------------------------------------------------------


SHARED_RENDERER_REVIEW: dict[str, dict[str, str]] = {
    "render_pipeline_gate_summary": {
        "role": "sidebar-status-component",
        "review": (
            "Defined in app.py and called only from _bootstrap to render fMRI/dMRI "
            "gate captions in the sidebar. It is never dispatched by a navigation "
            "branch, so it is not a route."
        ),
    },
    "render_logout_button": {
        "role": "sidebar-chrome",
        "review": (
            "Imported from utils.auth and called only from the sidebar footer "
            "wrapper around main. Identified by "
            "reviewing app.py's import list and call sites; neuconn_app/utils/ is "
            "deliberately not globbed for renderers."
        ),
    },
}


def collect_shared_renderers(tree: ast.Module, *, strict: bool = True) -> list[dict[str, Any]]:
    """Return the reviewed shared renderers that are present in *tree*.

    The reviewed list is fixed and small on purpose: ``neuconn_app/utils/`` is
    never globbed for renderers.  With ``strict=True`` every reviewed renderer
    must be present, which is the assertion made about the real ``app.py``.
    With ``strict=False`` (used when analysing synthetic sources in tests) a
    missing reviewed renderer is simply omitted.
    """
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    imported: dict[str, tuple[str, int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name.startswith("render_"):
                    imported[alias.asname or alias.name] = (node.module, node.lineno)

    call_sites: dict[str, list[int]] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id.startswith("render_")
        ):
            call_sites.setdefault(node.func.id, []).append(node.lineno)

    out: list[dict[str, Any]] = []
    for name in sorted(SHARED_RENDERER_REVIEW):
        meta = SHARED_RENDERER_REVIEW[name]
        if name in functions:
            defined_in = APP_ENTRY
            extra = {"definition_line": functions[name].lineno}
        elif name in imported:
            module, line = imported[name]
            defined_in = f"{APP_DIR}/{module.replace('.', '/')}.py"
            extra = {"import_line": line}
        elif strict:
            raise InventoryError(f"shared renderer {name!r} not found in app.py")
        else:
            continue

        entry: dict[str, Any] = {
            "id": f"shared:{name}",
            "name": name,
            "role": meta["role"],
            "reachable_as_route": False,
            "review": meta["review"],
            "call_sites": sorted(call_sites.get(name, [])),
            "defined_in": defined_in,
        }
        entry.update(extra)
        out.append(entry)
    return out


def collect_deep_link_params(tree: ast.Module) -> list[str]:
    """Query-parameter keys read from or written to ``st.query_params``."""
    params: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            value = node.value
            if (
                isinstance(value, ast.Attribute)
                and value.attr == "query_params"
                and isinstance(value.value, ast.Name)
                and value.value.id == "st"
            ):
                key = node.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    params.add(key.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if (
                node.func.attr == "get"
                and isinstance(owner, ast.Attribute)
                and owner.attr == "query_params"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "st"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                params.add(node.args[0].value)
    return sorted(params)


# ---------------------------------------------------------------------------
# Native pages
# ---------------------------------------------------------------------------


def _native_page_static_notes(path: Path) -> dict[str, Any]:
    """Static caveats about a native page body (no import/execution).

    ``route reachable`` is not the same as ``page renders``, and a native page
    that bypasses the app bootstrap is an access-control and privacy concern in
    its own right. This records both.
    """
    notes: dict[str, Any] = {
        "imports_app_utils": False,
        "set_page_config_inside_function": False,
        # Count + boolean only. The raw path value must never be stored: it can
        # contain a real user directory, and the baseline itself is scanned.
        "hardcoded_absolute_path_count": 0,
        "has_hardcoded_absolute_paths": False,
        "reads_derivatives": False,
        "displays_subject_or_session": False,
        "has_app_bootstrap": False,
        "unauthenticated": False,
        "privacy_sensitive": False,
    }
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return notes
    try:
        tree = ast.parse(source)
    except SyntaxError:
        notes["native_syntax_error"] = True
        return notes

    absolute_path_hits = 0

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "utils" or node.module.startswith("utils."):
                notes["imports_app_utils"] = True
            if node.module in ("utils.auth", "utils.projects"):
                notes["has_app_bootstrap"] = True
            for alias in node.names:
                if alias.name in ("require_login", "can_access_project", "auth_settings"):
                    notes["has_app_bootstrap"] = True
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "utils" or alias.name.startswith("utils."):
                    notes["imports_app_utils"] = True
        if isinstance(node, ast.FunctionDef):
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "set_page_config"
                ):
                    notes["set_page_config_inside_function"] = True

        # f-strings: inspect literal parts AND interpolated identifiers, so a
        # formatted subject/session value is detected even when no literal
        # "sub-961" appears in the source.
        if isinstance(node, ast.JoinedStr):
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    text = value.value
                    absolute_path_hits += len(_ABS_PATH_RE.findall(text))
                    if _DERIVATIVES_RE.search(text):
                        notes["reads_derivatives"] = True
                    if _SUBJECT_SESSION_RE.search(text) or _SUBJECT_SESSION_GLOB_RE.search(
                        text
                    ):
                        notes["displays_subject_or_session"] = True
                elif isinstance(value, ast.FormattedValue):
                    for inner in ast.walk(value.value):
                        if isinstance(inner, ast.Name) and _SUBJECT_SESSION_IDENT_RE.match(
                            inner.id
                        ):
                            notes["displays_subject_or_session"] = True
                        if isinstance(inner, ast.Attribute) and _SUBJECT_SESSION_IDENT_RE.match(
                            inner.attr
                        ):
                            notes["displays_subject_or_session"] = True
            continue

        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            absolute_path_hits += len(_ABS_PATH_RE.findall(text))
            if _DERIVATIVES_RE.search(text):
                notes["reads_derivatives"] = True
            if _SUBJECT_SESSION_RE.search(text) or _SUBJECT_SESSION_GLOB_RE.search(text):
                notes["displays_subject_or_session"] = True

    notes["hardcoded_absolute_path_count"] = absolute_path_hits
    notes["has_hardcoded_absolute_paths"] = absolute_path_hits > 0
    notes["unauthenticated"] = not notes["has_app_bootstrap"]
    notes["privacy_sensitive"] = bool(
        notes["has_hardcoded_absolute_paths"]
        or notes["reads_derivatives"]
        or notes["displays_subject_or_session"]
        or notes["unauthenticated"]
    )
    return notes


EVIDENCE_REL = "docs/developer/ui-native-route-evidence.json"
EVIDENCE_SCHEMA_VERSION = "1.0.0"

#: Only screenshots whose name starts with this prefix belong to the native
#: probe. Anything else in the shared result directory is unrelated.
EVIDENCE_SCREENSHOT_PREFIX = "a1-"


def _validate_evidence(
    document: dict[str, Any],
    retired_slugs: set[str],
    streamlit_version: str,
) -> list[str]:
    """Validate a committed native-route evidence artifact (zero-native policy).

    The policy is: there are NO active native routes. The retired slugs must be
    exactly the expected set, the main page must be reachable, every retired
    route must be UNREACHABLE, the negative control must be unreachable, there
    must be no errors, and the Streamlit version must match the canonical
    runtime. A stale "passed" artifact claiming reachable native routes must
    never be accepted.
    """
    problems: list[str] = []

    if document.get("schema_version") != EVIDENCE_SCHEMA_VERSION:
        problems.append(
            f"evidence schema_version {document.get('schema_version')!r} != "
            f"{EVIDENCE_SCHEMA_VERSION!r}"
        )
    if document.get("status") != "passed":
        problems.append(
            f"evidence status is {document.get('status')!r}, not 'passed'"
        )
    if document.get("errors"):
        problems.append(f"evidence records errors: {document.get('errors')!r}")
    if document.get("streamlit_version") != streamlit_version:
        problems.append(
            f"evidence streamlit_version {document.get('streamlit_version')!r} "
            f"!= canonical runtime {streamlit_version!r}"
        )
    if document.get("native_auto_discovery") is not False:
        problems.append(
            "evidence does not assert native_auto_discovery is False"
        )
    if document.get("retired_files_present") is not False:
        problems.append(
            "evidence does not assert retired_files_present is False"
        )

    probed = set(document.get("retired_slugs") or [])
    if probed != retired_slugs:
        problems.append(
            f"evidence retired slugs {sorted(probed)} != expected "
            f"{sorted(retired_slugs)}"
        )

    if not document.get("main_route_reachable"):
        problems.append("evidence reports the main route as unreachable")

    routes = document.get("routes") or []
    retired_routes = [r for r in routes if r.get("retired")]
    expected_retired_routes = {f"/{slug}" for slug in retired_slugs}
    actual_retired_routes = {r.get("route") for r in retired_routes}
    if actual_retired_routes != expected_retired_routes:
        problems.append(
            f"evidence retired route set {sorted(actual_retired_routes)} != "
            f"{sorted(expected_retired_routes)}"
        )
    for route in retired_routes:
        if route.get("reachable"):
            problems.append(
                f"evidence reports RETIRED route as reachable: {route.get('route')}"
            )

    negatives = [r for r in routes if r.get("negative_control")]
    if not negatives:
        problems.append("evidence has no negative control route")
    for route in negatives:
        if route.get("reachable"):
            problems.append("evidence reports the negative control as reachable")

    # Screenshot entries must be owned by THIS probe. Unrelated or historical
    # artifacts in the shared result directory must never influence the
    # committed evidence (and therefore its hash).
    screenshots = document.get("screenshots") or []
    for entry in screenshots:
        name = str(entry.get("name", ""))
        if not name.startswith(EVIDENCE_SCREENSHOT_PREFIX):
            problems.append(
                f"evidence records a non-probe-owned screenshot: {name!r}"
            )

    # A passing run cannot have failure captures.
    if document.get("status") == "passed" and screenshots:
        problems.append(
            f"evidence status is 'passed' but records {len(screenshots)} "
            "failure screenshot(s); a passing run must record none"
        )

    return problems


def collect_retired_native_page_modules(
    repo_root: Path,
) -> tuple[list[dict[str, Any]], str]:
    """Return the 8 retired-native tombstones.

    The files were DELETED after the privacy retirement, so this function must
    not require any tombstone source file to exist and must not hash deleted
    files as required inputs. The slug derivation is taken from Streamlit's own
    name derivation applied to the recorded former filenames.
    """
    import streamlit
    from streamlit.source_util import page_icon_and_name

    tombstones: list[dict[str, Any]] = []
    for filename in RETIRED_NATIVE_FILENAMES:
        icon, url_path = page_icon_and_name(Path(filename))
        tombstones.append(
            {
                "id": f"retired-native:{url_path}",
                "kind": "retired_native_tombstone",
                "former_url_path": url_path,
                "former_route": f"/{url_path}",
                "former_title": url_path.replace("_", " "),
                "icon": icon,
                # Historical former location, recorded for provenance only.
                "source_path": f"{LEGACY_PAGES_DIR}/{filename}",
                "present": False,
                "active": False,
                "reason": (
                    "Native page module was retired for privacy (unauthenticated "
                    "direct entry point) and its file was subsequently DELETED. "
                    "It is not retained for redesign and must not be reintroduced."
                ),
            }
        )
    return tombstones, streamlit.__version__


def _aggregate_load_sites(sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse per-resolution records into one record per dispatch call site.

    A deferred dispatch (``spec_from_file_location(module_name, page_path)``)
    is resolved once per navigation arm, so the raw records over-count call
    sites.  Grouping by ``(function, line)`` keeps ``dispatch_sites`` equal to
    the number of ``spec_from_file_location`` calls in ``app.py``.
    """
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    for site in sites:
        key = (site["function"], site["line"])
        entry = merged.get(key)
        if entry is None:
            merged[key] = {
                "function": site["function"],
                "line": site["line"],
                "pattern": site["pattern"],
                "expanded_routes": site["expanded_routes"],
            }
        else:
            entry["expanded_routes"] += site["expanded_routes"]
    return [merged[key] for key in sorted(merged)]


def analyze_app_source(source: str, *, strict_shared_renderers: bool = False) -> dict[str, Any]:
    """Statically analyse ``app.py`` source and return the navigation model.

    ``strict_shared_renderers`` is enabled by ``build_payload`` for the real
    ``app.py`` and disabled for synthetic sources used in tests.

    This function **fails closed**: any dispatch it cannot account for, any
    unsupported dispatch idiom, any selector it cannot resolve, any
    option/branch mismatch, any duplicate identifier and any page source under
    ``neuconn_app/utils/`` raises ``InventoryError``.
    """
    tree = ast.parse(source)
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    if "main" not in functions:
        raise InventoryError("app.py has no main() entry point")

    _reject_unsupported_dispatch_idioms(tree)
    _reconcile_dispatch_sites(tree, source)
    entrypoint_router = _is_allowed_entrypoint_router(tree)

    collector = RouteCollector()
    _walk_function(functions["main"], [], functions, collector)
    _finalize_placeholders(collector)

    problems: list[str] = []
    if collector.unresolved:
        problems.append(
            "unresolved dispatch sites: "
            + json.dumps(collector.unresolved, sort_keys=True)
        )
    if collector.option_mismatches:
        problems.append(
            "branch labels not declared as selector options: "
            + json.dumps(collector.option_mismatches, sort_keys=True)
        )
    if collector.unresolvable_selectors:
        problems.append(
            "selector options could not be resolved statically: "
            + json.dumps(collector.unresolvable_selectors, sort_keys=True)
        )
    if collector.deferred_arm_gaps:
        problems.append(
            "deferred dispatch not bound in every navigation arm: "
            + json.dumps(collector.deferred_arm_gaps, sort_keys=True)
        )

    seen_ids: set[str] = set()
    for route in collector.routes + collector.placeholders:
        if route["id"] in seen_ids:
            problems.append(f"duplicate route id: {route['id']}")
        seen_ids.add(route["id"])
        if not route.get("labels"):
            problems.append(
                f"route with no navigation labels (dispatch outside any modelled "
                f"navigation branch): {route.get('id')!r} "
                f"source={route.get('source_path')!r}"
            )
        source_path = route.get("source_path")
        if source_path and source_path.startswith(f"{APP_DIR}/utils/"):
            problems.append(f"page source under {APP_DIR}/utils/: {source_path}")

    for route in collector.routes:
        if route.get("dispatch_pattern") == "dict_dispatch" and not route["label"]:
            problems.append(f"empty dict-dispatch label: {route['id']}")

    all_load_ids = {
        id(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "spec_from_file_location"
    }
    unaccounted = sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "spec_from_file_location"
        and id(node) not in collector.accounted_loads
    )
    if unaccounted:
        problems.append(
            "dispatch sites not accounted for by the navigation model "
            f"(unsupported idiom such as match/case or a non-modelled branch): "
            f"lines {unaccounted}"
        )

    if problems:
        raise InventoryError("app.py analysis failed closed: " + " | ".join(problems))

    return {
        "custom_routes": sorted(collector.routes, key=lambda item: item["id"]),
        "placeholder_routes": sorted(collector.placeholders, key=lambda item: item["id"]),
        "load_sites": _aggregate_load_sites(collector.load_sites),
        "option_mismatches": sorted(
            collector.option_mismatches,
            key=lambda item: (item["function"], item["line"], item["branch_label"]),
        ),
        "shared_renderers": collect_shared_renderers(
            tree, strict=strict_shared_renderers
        ),
        "deep_link_query_params": collect_deep_link_params(tree),
        "entrypoint_router": {
            "present": entrypoint_router,
            "idiom": (
                "st.navigation([st.Page(main, default=True)], position='hidden').run()"
            ),
            "mpa_version": "v2",
            "pages_directory_ignored": True,
            "is_additional_native_route": False,
            "note": (
                "Entrypoint shell only: restores client-side multipage routing "
                "with a single authenticated default page and hidden navigation. "
                "Per Streamlit 1.51.0 docs, st.navigation ignores the pages/ "
                "directory across all sessions, so the 8 retired native modules "
                "stay retired."
            ),
        },
    }


#: Dispatch idioms that are NOT the supported pattern. Their presence means the
#: static model would silently under-report, so they are rejected outright.
_UNSUPPORTED_DISPATCH_CALLS = frozenset({"import_module", "run_path", "run_module"})
_UNSUPPORTED_DISPATCH_ATTRS = frozenset({"Page"})


def _is_importlib_util(node: ast.AST) -> bool:
    """True for ``importlib.util`` however it was imported.

    ``import importlib.util`` yields ``Attribute(util, Name(importlib))`` while
    ``from importlib import util`` yields ``Name(util)``; both are accepted.
    """
    if isinstance(node, ast.Attribute) and node.attr == "util":
        inner = node.value
        if isinstance(inner, ast.Name) and inner.id == "importlib":
            return True
        if isinstance(inner, ast.Attribute) and inner.attr == "importlib":
            return True
    if isinstance(node, ast.Name) and node.id == "util":
        return True
    return False


def _is_allowed_entrypoint_router(tree: ast.Module) -> bool:
    """True for the single allowed ``st.navigation`` + default ``st.Page`` shell.

    Allowed shape, and nothing else::

        if __name__ == "__main__":
            st.navigation(
                [st.Page(main, title=..., icon=..., default=True)],
                position="hidden",
            ).run()

    Any other ``st.Page`` use, any non-hidden position, any non-default page,
    any additional page, any page whose callable is not the module's ``main``,
    or any router outside the ``__main__`` block is still rejected.
    """
    functions = {
        node.name for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    if "main" not in functions:
        return False

    navigation_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "navigation"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "st"
    ]
    if len(navigation_calls) != 1:
        return False
    call = navigation_calls[0]

    in_entrypoint = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
        ):
            if any(call is inner for stmt in node.body for inner in ast.walk(stmt)):
                in_entrypoint = True
    if not in_entrypoint:
        return False

    if not any(
        keyword.arg == "position"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == "hidden"
        for keyword in call.keywords
    ):
        return False

    if len(call.args) != 1 or not isinstance(call.args[0], (ast.List, ast.Tuple)):
        return False
    elements = call.args[0].elts
    if len(elements) != 1:
        return False
    page = elements[0]
    if not (
        isinstance(page, ast.Call)
        and isinstance(page.func, ast.Attribute)
        and page.func.attr == "Page"
        and isinstance(page.func.value, ast.Name)
        and page.func.value.id == "st"
    ):
        return False
    if not (page.args and isinstance(page.args[0], ast.Name) and page.args[0].id == "main"):
        return False
    if not any(
        keyword.arg == "default"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in page.keywords
    ):
        return False

    # The router must actually RUN the page. st.navigation(...) alone registers
    # pages but never executes one.
    if not _module_has_run_on_navigation(tree, call):
        return False

    # The default page must be authenticated: main() has to call _bootstrap,
    # which is the function that invokes require_login.
    main_fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    if not _calls_bootstrap(main_fn):
        return False

    return True


def _module_has_run_on_navigation(tree: ast.Module, call: ast.Call) -> bool:
    """True if *call* is the value of a ``.run()`` attribute call."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "run":
            continue
        if func.value is call:
            return True
    return False


def _calls_bootstrap(main_fn: ast.FunctionDef) -> bool:
    """True if main() calls ``_bootstrap`` (which contains require_login)."""
    for node in ast.walk(main_fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_bootstrap"
        ):
            return True
    return False


def _reject_unsupported_dispatch_idioms(tree: ast.Module) -> None:
    allow_router = _is_allowed_entrypoint_router(tree)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = None
        if isinstance(func, ast.Attribute):
            name = func.attr
        elif isinstance(func, ast.Name):
            name = func.id
        if name in _UNSUPPORTED_DISPATCH_CALLS:
            raise InventoryError(
                f"unsupported dispatch idiom {name}() at line {node.lineno}; "
                "only importlib.util.spec_from_file_location + module.render() "
                "is modelled"
            )
        if name == "Page" and isinstance(func, ast.Attribute):
            owner = func.value
            if isinstance(owner, ast.Name) and owner.id == "st" and not allow_router:
                raise InventoryError(
                    f"unsupported dispatch idiom st.Page() at line {node.lineno}"
                )
        if name == "navigation" and isinstance(func, ast.Attribute):
            owner = func.value
            if isinstance(owner, ast.Name) and owner.id == "st" and not allow_router:
                raise InventoryError(
                    f"unsupported st.navigation router at line {node.lineno}; "
                    "only the single default authenticated hidden router is allowed"
                )


def _reconcile_dispatch_sites(tree: ast.Module, source: str) -> None:
    """Every spec_from_file_location call must be a supported, paired dispatch.

    Verifies the ``importlib.util`` owner and that a ``module.render()`` call
    exists in the same statement sequence, so a dispatch site can never be
    silently dropped from the model.
    """
    total = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "spec_from_file_location":
            continue
        total += 1
        owner = func.value
        if not _is_importlib_util(owner):
            raise InventoryError(
                f"spec_from_file_location at line {node.lineno} is not owned by "
                "importlib.util; unsupported dispatch idiom"
            )

    renders = sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "render"
        and isinstance(node.func.value, ast.Name)
    )
    if renders < total:
        raise InventoryError(
            f"{total} spec_from_file_location call(s) but only {renders} "
            "module.render() call(s); dispatch pairing cannot be verified"
        )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_payload(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(payload, environment)``."""
    app_path = repo_root / APP_ENTRY
    app_source = app_path.read_text(encoding="utf-8")

    model = analyze_app_source(app_source, strict_shared_renderers=True)
    retired_modules, streamlit_version = collect_retired_native_page_modules(repo_root)
    # Zero active native routes: neuconn_app/pages no longer exists.
    native_routes: list[dict[str, Any]] = []
    if (repo_root / NATIVE_PAGES_DIR).exists():
        raise InventoryError(
            f"{NATIVE_PAGES_DIR} must not exist: Streamlit v1 auto-discovery "
            "would re-expose unauthenticated native routes"
        )

    referenced = sorted(
        {route["source_path"] for route in model["custom_routes"]}
        | {entry["defined_in"] for entry in model["shared_renderers"]}
    )
    # Tombstone source paths are historical only; deleted files must NOT be
    # hashed as required inputs.
    retired_paths: list[str] = []

    for rel in referenced:
        if not (repo_root / rel).is_file():
            raise InventoryError(f"referenced source path does not exist: {rel}")

    unreferenced: list[str] = []
    for candidate in sorted((repo_root / APP_DIR).glob("pages*")):
        if not candidate.is_dir():
            continue
        for path in sorted(candidate.rglob("*.py")):
            if path.name == "__init__.py" or path.name.startswith("."):
                continue
            rel = path.relative_to(repo_root).as_posix()
            if rel in referenced or rel.startswith(NATIVE_PAGES_DIR + "/"):
                continue
            unreferenced.append(rel)

    input_paths = sorted(
        {APP_ENTRY, *referenced, "script/generate_ui_page_inventory.py"}
    )
    evidence_rel = "docs/developer/ui-native-route-evidence.json"
    evidence_present = (repo_root / evidence_rel).is_file()
    evidence_problems: list[str] = []
    if evidence_present:
        input_paths = sorted({*input_paths, evidence_rel})
        evidence_document = json.loads(
            (repo_root / evidence_rel).read_text(encoding="utf-8")
        )
        evidence_problems = _validate_evidence(
            evidence_document,
            {module["former_url_path"] for module in retired_modules},
            streamlit_version,
        )
    inputs = [{"path": rel, "sha256": _sha256(repo_root / rel)} for rel in input_paths]

    custom_routes = model["custom_routes"]
    unique_sources = sorted({route["source_path"] for route in custom_routes})

    inventory = {
        "entrypoint_router": model["entrypoint_router"],
        "entrypoint": {
            "source_path": APP_ENTRY,
            "route": "/",
            "navigation": "custom sidebar radio/selectbox hierarchy",
        },
        "custom_routes": custom_routes,
        "placeholder_routes": model["placeholder_routes"],
        "native_routes": native_routes,
        "retired_native_page_modules": retired_modules,
        "shared_renderers": model["shared_renderers"],
        "unreferenced_page_modules": unreferenced,
        "deep_link_query_params": model["deep_link_query_params"],
        "load_sites": model["load_sites"],
        "option_mismatches": model["option_mismatches"],
        "counts": {
            "custom_routes": len(custom_routes),
            "custom_unique_source_files": len(unique_sources),
            "placeholder_routes": len(model["placeholder_routes"]),
            "native_routes": len(native_routes),
            "retired_native_page_modules": len(retired_modules),
            "shared_renderers": len(model["shared_renderers"]),
            "unreferenced_page_modules": len(unreferenced),
            "dispatch_sites": len(model["load_sites"]),
        },
    }

    payload = {
        "schema_version": SCHEMA_VERSION,
        "stage": STAGE,
        "generation": {
            "script": "script/generate_ui_page_inventory.py",
            "command": "python script/generate_ui_page_inventory.py",
            "check_command": "python script/generate_ui_page_inventory.py --check",
            "method": "static AST analysis of neuconn_app/app.py (no page import/execution)",
        },
        "analysis_rules": {
            "navigation_selectors": "st.sidebar.radio|selectbox|multiselect only",
            "dispatch": "importlib.util.spec_from_file_location + module.render()",
            "excluded": [
                "argparse (ArgumentParser / add_argument / parse_args)",
                "non-Streamlit calls",
                "files under neuconn_app/utils/ (never treated as pages)",
            ],
            "shared_renderers": "explicitly reviewed list; neuconn_app/utils/ is not globbed",
        },
        "inventory": inventory,
        "native_route_evidence": {
            "path": evidence_rel,
            "present": evidence_present,
            "valid": evidence_present and not evidence_problems,
            "problems": evidence_problems,
            "note": (
                "Written by tests/ui_inventory/test_a1_native_route_probe.py. "
                "Baseline generation VALIDATES a prior real artifact; it never "
                "claims to have run the probe itself."
            ),
        },
        "inputs": inputs,
    }
    payload["payload_sha256"] = hashlib.sha256(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    environment = {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "streamlit_version": streamlit_version,
    }
    return payload, environment


def render_document(payload: dict[str, Any], environment: dict[str, Any]) -> str:
    document = dict(payload)
    document["environment"] = environment
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _canonical_payload_text(payload: dict[str, Any]) -> str:
    """Canonical serialisation of the payload (environment excluded).

    ``--check`` compares THIS, never the raw document, so an interpreter or
    Streamlit version bump is reported as environment drift rather than as a
    baseline mismatch.
    """
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)


def generate(repo_root: Path) -> str:
    payload, environment = build_payload(repo_root)
    return render_document(payload, environment)


def generate_payload(repo_root: Path) -> dict[str, Any]:
    payload, _environment = build_payload(repo_root)
    return payload


def check(repo_root: Path, output: Path) -> tuple[list[str], list[str]]:
    """Return ``(problems, environment_drift)``.

    ``problems`` are canonical-payload mismatches (must be empty).
    ``environment_drift`` is reported separately and is not a baseline failure.
    """
    if not output.is_file():
        return ([f"baseline missing: {output}"], [])

    committed = json.loads(output.read_text(encoding="utf-8"))
    fresh_payload, fresh_env = build_payload(repo_root)

    # The committed document carries an `environment` block that is deliberately
    # outside the canonical payload; drop it before comparing.
    committed_payload = {
        key: value
        for key, value in committed.items()
        if key not in ("environment",)
    }

    problems: list[str] = []
    if _canonical_payload_text(committed_payload) != _canonical_payload_text(
        fresh_payload
    ):
        if committed.get("payload_sha256") != fresh_payload.get("payload_sha256"):
            problems.append(
                "payload_sha256 mismatch: "
                f"committed={committed.get('payload_sha256')} "
                f"fresh={fresh_payload.get('payload_sha256')}"
            )
        else:
            problems.append("canonical payload content differs from a fresh generation")

    drift: list[str] = []
    committed_env = committed.get("environment", {})
    for key in sorted(set(committed_env) | set(fresh_env)):
        if committed_env.get(key) != fresh_env.get(key):
            drift.append(
                f"{key}: committed={committed_env.get(key)!r} "
                f"current={fresh_env.get(key)!r}"
            )

    return problems, drift


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: parent of script/)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=f"baseline path (default: {OUTPUT_DEFAULT})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed baseline matches a fresh generation",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    output = (args.output or (repo_root / OUTPUT_DEFAULT)).resolve()

    document = generate(repo_root)

    if args.check:
        problems, drift = check(repo_root, output)
        for note in drift:
            print(f"ENVIRONMENT DRIFT (not a baseline failure): {note}")
        if problems:
            for problem in problems:
                print(f"FAIL: {problem}", file=sys.stderr)
            return 1
        print(f"OK: canonical payload up to date: {output}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(document, encoding="utf-8")
    payload = json.loads(document)
    counts = payload["inventory"]["counts"]
    print(f"wrote {output}")
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}")
    print(f"  payload_sha256: {payload['payload_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
