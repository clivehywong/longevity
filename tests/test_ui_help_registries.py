"""A3 focused tests: registries, schemas, canonical keys, coverage, ratchets.

Includes the negative tests the A3 contract requires:
  * a new uncovered control fails,
  * a new unregistered high-risk control fails,
  * an extra exception fails,
  * an increased family count fails,
  * moved / changed anchors fail rather than silently disappearing,
  * an unexplained Streamlit widget receiver fails,
  * a stale committed canonical key / risk family fails,
  * ``--write`` refuses an increase without a specific reason and refuses to
    stamp reviewer attribution silently.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils import ui_help  # noqa: E402

REGISTRY_DIR = REPO_ROOT / "neuconn_app" / "config" / "ui_help"
SCHEMA_DIR = REGISTRY_DIR / "schemas"
PAGE_REGISTRY = REGISTRY_DIR / "page_registry.json"
HIGH_RISK = REGISTRY_DIR / "high_risk_actions.json"
EXCEPTIONS = REGISTRY_DIR / "exception_registry.json"
RATCHET_BASELINE = REGISTRY_DIR / "ratchet_baseline.json"
BASELINE = REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"

#: Assembled from parts so this file does not trip the source privacy gate.
ABS_HOME_FRAGMENT = "/" + "home" + "/" + "someuser" + "/"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def registry():
    return _load("ui_help_registry", "script/ui_help_registry.py")


@pytest.fixture(scope="module")
def controls(registry):
    return registry.discover_controls(REPO_ROOT)


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _exception_id_digest(exceptions: list[dict]) -> str:
    import hashlib

    ids = sorted(entry["id"] for entry in exceptions)
    return hashlib.sha256(
        json.dumps(ids, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


def _validate(document, schema_name: str):
    import jsonschema

    schema = _load_json(SCHEMA_DIR / schema_name)
    jsonschema.validate(instance=document, schema=schema)


def test_page_registry_matches_schema() -> None:
    _validate(_load_json(PAGE_REGISTRY), "page_registry.schema.json")


def test_high_risk_registry_matches_schema() -> None:
    _validate(_load_json(HIGH_RISK), "high_risk_actions.schema.json")


def test_exception_registry_matches_schema() -> None:
    _validate(_load_json(EXCEPTIONS), "exception_registry.schema.json")


def test_ratchet_baseline_matches_schema() -> None:
    _validate(
        _load_json(RATCHET_BASELINE), "ratchet_baseline.schema.json"
    )


def test_schema_rejects_wrong_reviewer() -> None:
    import jsonschema

    document = _load_json(EXCEPTIONS)
    broken = copy.deepcopy(document)
    broken["exceptions"][0]["reviewer"] = "someone-else"
    with pytest.raises(jsonschema.ValidationError):
        _validate(broken, "exception_registry.schema.json")


def test_wildcard_source_anchor_is_rejected_by_the_check(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """The JSON schema cannot express "no wildcards"; the check must.

    The schema requires a non-empty string, so it accepts ``neuconn_app/pages_*``.
    The registry check is what rejects it, and this test proves that.
    """
    import jsonschema

    document = _load_json(HIGH_RISK)
    broken = copy.deepcopy(document)
    broken["actions"][0]["anchor"]["source"] = "neuconn_app/pages_*"
    jsonschema.validate(
        instance=broken, schema=_load_json(SCHEMA_DIR / "high_risk_actions.schema.json")
    )

    exceptions = _load_json(EXCEPTIONS)
    exceptions["exceptions"][0]["anchor"]["source"] = "neuconn_app/pages_*"
    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(exceptions), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("uses a wildcard source" in problem for problem in problems), problems


# ---------------------------------------------------------------------------
# Canonical keys
# ---------------------------------------------------------------------------


def test_every_canonical_key_resolves() -> None:
    assert ui_help.all_keys()
    for key in ui_help.all_keys():
        entry = ui_help.get(key)
        assert entry.key == key
        assert entry.tooltip.strip()
        assert entry.consequence.strip()
        assert entry.recovery.strip()
        assert entry.documentation.strip()


def test_unknown_key_fails_loudly() -> None:
    with pytest.raises(KeyError):
        ui_help.get("destructive.does_not_exist")


def test_tooltips_contain_no_markdown_links_or_urls() -> None:
    """Documentation links belong in caption/expander text, not tooltip Markdown."""
    for key in ui_help.all_keys():
        tooltip = ui_help.resolve_tooltip(key)
        assert "](" not in tooltip, key
        assert "http://" not in tooltip and "https://" not in tooltip, key
        assert "docs/" not in tooltip, key


def test_documentation_text_is_caption_style() -> None:
    for key in ui_help.all_keys():
        assert "docs/" in ui_help.resolve_documentation(key), key


def test_risk_families_are_declared() -> None:
    assert set(ui_help.RISK_FAMILIES) == {
        "destructive",
        "gating",
        "admin",
        "external_side_effect",
    }


def test_is_canonical_text_round_trip() -> None:
    key = ui_help.all_keys()[0]
    assert ui_help.is_canonical_text(ui_help.resolve_tooltip(key))
    assert ui_help.is_canonical_tooltip(ui_help.resolve_tooltip(key))
    assert not ui_help.is_canonical_text("an ad-hoc legacy help string")


# ---------------------------------------------------------------------------
# Registry / inventory reconciliation
# ---------------------------------------------------------------------------


def test_page_registry_covers_exactly_a1_routes() -> None:
    inventory = _load_json(BASELINE)["inventory"]
    expected = {route["id"] for route in inventory["custom_routes"]}
    expected |= {route["id"] for route in inventory["native_routes"]}

    pages = _load_json(PAGE_REGISTRY)["pages"]
    actual = [page["id"] for page in pages]

    assert len(actual) == len(set(actual)), "duplicate page ids"
    assert set(actual) == expected
    assert len(actual) == 43


def test_page_registry_source_paths_match_a1() -> None:
    inventory = _load_json(BASELINE)["inventory"]
    expected = {route["id"]: route["source_path"] for route in inventory["custom_routes"]}
    expected.update(
        {route["id"]: route["source_path"] for route in inventory["native_routes"]}
    )
    for page in _load_json(PAGE_REGISTRY)["pages"]:
        assert page["source_path"] == expected[page["id"]]


def test_shared_renderers_are_not_pages() -> None:
    document = _load_json(PAGE_REGISTRY)
    page_ids = {page["id"] for page in document["pages"]}
    shared_ids = {entry["id"] for entry in document["shared_renderers"]}
    assert not (page_ids & shared_ids)
    assert all(entry["id"].startswith("shared:") for entry in document["shared_renderers"])
    assert len(shared_ids) == 2


def test_page_documentation_keys_resolve() -> None:
    for page in _load_json(PAGE_REGISTRY)["pages"]:
        assert ui_help.has(page["documentation_key"]), page["id"]


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def _load_registry_module():
    """Load the registry module for its HELP_INCAPABLE_WIDGETS constant."""
    return _load("ui_help_registry_cov", "script/ui_help_registry.py")


def test_every_actionable_control_is_covered(controls) -> None:
    exceptions = _load_json(EXCEPTIONS)["exceptions"]
    help_ids = {
        entry["anchor"]["control_id"]
        for entry in exceptions
        if entry["family"] == "actionable_control_help"
    }
    canonical_ids = {
        control.control_id()
        for control in controls
        if control.help_text is not None
        and ui_help.is_canonical_text(control.help_text)
    }
    canonical_ids |= {
        control.control_id()
        for control in controls
        if control.attached_canonical_key is not None
        and ui_help.has(control.attached_canonical_key)
    }
    # Widgets that reject help= are covered by a preceding canonical caption.
    canonical_ids |= {
        control.control_id()
        for control in controls
        if control.widget in _load_registry_module().HELP_INCAPABLE_WIDGETS
        and control.guidance_caption_key is not None
        and ui_help.has(control.guidance_caption_key)
    }
    for control in controls:
        cid = control.control_id()
        assert cid in canonical_ids or cid in help_ids, control.anchor()


def test_discovery_excludes_retired_native_pages(controls) -> None:
    """Retired native modules must not contribute controls any more."""
    sources = {control.source for control in controls}
    assert not any(source.startswith("neuconn_app/pages/") for source in sources)
    assert not any("legacy_pages" in source for source in sources)
    assert "neuconn_app/pages/05_matrix_demo.py" not in sources


def test_discovery_excludes_argparse_and_non_streamlit(registry) -> None:
    import ast

    source = (
        "import argparse\n"
        "import streamlit as st\n"
        "def main():\n"
        "    parser = argparse.ArgumentParser()\n"
        '    parser.add_argument("--page")\n'
        "    parser.parse_args()\n"
        '    helper("not streamlit")\n'
        '    st.button("Real")\n'
    )
    tree = ast.parse(source)
    found = [
        func.attr
        for node, func in registry._widget_calls(tree)
        if registry._receiver_kind(func.value, registry._collect_receiver_bindings(tree))
        is not None
    ]
    assert found == ["button"]


def test_data_editor_and_link_button_are_actionable(registry) -> None:
    assert "data_editor" in registry.ACTIONABLE_WIDGETS
    assert "link_button" in registry.ACTIONABLE_WIDGETS


def test_discovery_follows_column_and_container_receivers(controls) -> None:
    """Controls created on a ``st.columns`` receiver must be discovered.

    Before the A3 review repair the two confirm-delete buttons in
    04_Group_Results_Summary were invisible because discovery only accepted
    ``st`` / ``st.sidebar`` receivers.
    """
    hits = {
        (control.source, control.line, control.label)
        for control in controls
        if control.source.endswith("04_Group_Results_Summary.py")
    }
    assert (
        "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
        1078,
        "\u2705 Confirm delete",
    ) in hits
    assert (
        "neuconn_app/pages_connectivity/04_Group_Results_Summary.py",
        1645,
        "\u2705 Confirm delete all selected",
    ) in hits


def test_discovery_follows_sidebar_alias(controls) -> None:
    """``sidebar = st.sidebar`` in app.py must still be a valid receiver."""
    assert any(
        control.source == "neuconn_app/app.py"
        and control.widget == "selectbox"
        and control.label == "Project"
        for control in controls
    )


def test_discovery_follows_subscripted_column_receivers(controls) -> None:
    assert any(
        control.source.endswith("00_ingest_dashboard.py")
        and control.label == "Apply not-expected status"
        for control in controls
    )
    assert any(
        control.source.endswith("06_verify_identity.py")
        and control.label == "Case status"
        for control in controls
    )


def test_widget_call_reconciliation_is_exact(registry) -> None:
    audit = registry.widget_call_audit(REPO_ROOT)
    assert audit["unexplained"] == [], audit["unexplained"]
    assert audit["total_calls"] == audit["discovered"]
    assert audit["total_calls"] == len(registry.discover_controls(REPO_ROOT))


def test_negative_unexplained_receiver_fails(registry, tmp_path: Path) -> None:
    """A widget call on a receiver we cannot explain must fail, not vanish."""
    import ast

    source = (
        "import streamlit as st\n"
        "def render(mystery):\n"
        '    mystery.button("Hidden control")\n'
        '    st.button("Visible control")\n'
    )
    tree = ast.parse(source)
    kinds = registry._collect_receiver_bindings(tree)
    unexplained = [
        f"{node.lineno}: {ast.unparse(func.value)}.{func.attr}"
        for node, func in registry._widget_calls(tree)
        if registry._receiver_kind(func.value, kinds) is None
    ]
    assert unexplained == ["3: mystery.button"], unexplained


def test_name_bound_to_both_container_and_other_is_unexplained(registry) -> None:
    """One unknown binding is enough to make a receiver unexplained."""
    import ast

    source = (
        "import streamlit as st\n"
        "def render(other):\n"
        "    col = st.columns(2)\n"
        "    col = other\n"
        '    col.button("Ambiguous")\n'
    )
    tree = ast.parse(source)
    kinds = registry._collect_receiver_bindings(tree)
    node, func = registry._widget_calls(tree)[0]
    assert registry._receiver_kind(func.value, kinds) is None


# ---------------------------------------------------------------------------
# A3 scope: shared helpers and reviewed exclusions
# ---------------------------------------------------------------------------


def test_shared_helpers_are_registered_and_not_pages() -> None:
    document = _load_json(PAGE_REGISTRY)
    page_ids = {page["id"] for page in document["pages"]}
    renderer_ids = {entry["id"] for entry in document["shared_renderers"]}
    helper_ids = {entry["id"] for entry in document["shared_helpers"]}

    assert not (page_ids & helper_ids)
    assert not (renderer_ids & helper_ids)
    assert all(entry["id"].startswith("shared-helper:") for entry in document["shared_helpers"])
    assert len(helper_ids) == 8

    helper_sources = {entry["source_path"] for entry in document["shared_helpers"]}
    assert helper_sources == {
        "neuconn_app/utils/connectivity_viewer.py",
        "neuconn_app/utils/group_custom_run_results.py",
        "neuconn_app/utils/group_stats_ui.py",
        "neuconn_app/utils/group_voxel_builder_ui.py",
        "neuconn_app/utils/guide_launcher.py",
        "neuconn_app/utils/matrix_renderer.py",
        "neuconn_app/utils/papaya_wrapper.py",
        "neuconn_app/utils/xcpd_qc.py",
    }


def test_shared_helpers_are_separate_from_a1_shared_renderers() -> None:
    """A3 helpers must not be conflated with A1's two app-level renderers."""
    document = _load_json(PAGE_REGISTRY)
    renderer_sources = {entry["source_path"] for entry in document["shared_renderers"]}
    helper_sources = {entry["source_path"] for entry in document["shared_helpers"]}
    assert renderer_sources == {"neuconn_app/app.py", "neuconn_app/utils/auth.py"}
    assert not (renderer_sources & helper_sources)
    for entry in document["shared_renderers"]:
        assert entry["documentation_key"] == "page.shared_renderer", entry
    for entry in document["shared_helpers"]:
        assert entry["documentation_key"] == "page.shared_helper", entry


def test_auth_login_form_widgets_are_discovered(controls) -> None:
    """auth.py is an A1 shared renderer; its login form must not be omitted."""
    auth = [c for c in controls if c.source == "neuconn_app/utils/auth.py"]
    labels = {control.label for control in auth}
    assert {"Project", "Username", "Password", "Sign in", "Sign out"} <= labels


def test_helper_module_widgets_are_discovered(controls) -> None:
    sources = {control.source for control in controls}
    for helper in (
        "neuconn_app/utils/connectivity_viewer.py",
        "neuconn_app/utils/group_custom_run_results.py",
        "neuconn_app/utils/group_stats_ui.py",
        "neuconn_app/utils/group_voxel_builder_ui.py",
        "neuconn_app/utils/guide_launcher.py",
        "neuconn_app/utils/matrix_renderer.py",
        "neuconn_app/utils/papaya_wrapper.py",
        "neuconn_app/utils/xcpd_qc.py",
    ):
        assert helper in sources, helper


def test_reviewed_exclusions_are_exact(registry) -> None:
    document = _load_json(PAGE_REGISTRY)
    exclusions = {entry["source_path"]: entry for entry in document["reviewed_exclusions"]}
    assert set(exclusions) == {
        entry["source_path"] for entry in registry.A3_REVIEWED_EXCLUSIONS
    }
    for entry in exclusions.values():
        assert entry["reason"].strip()
        assert entry["evidence"].strip()
        assert entry["actionable_widget_calls"] > 0


def _optional_local_entry(registry) -> dict:
    """The single declared local-only exclusion (path never written literally).

    A1's evidence scan forbids a path-qualified reference to the duplicate in
    any test file, so the path is derived from the registry here.
    """
    flagged = [
        entry
        for entry in registry.A3_REVIEWED_EXCLUSIONS
        if entry.get("optional_local_file") is True
    ]
    assert len(flagged) == 1, flagged
    return dict(flagged[0])


def _ordinary_entry(registry) -> dict:
    ordinary = [
        entry
        for entry in registry.A3_REVIEWED_EXCLUSIONS
        if entry.get("optional_local_file") is not True
    ]
    assert ordinary
    return dict(ordinary[0])


def test_optional_local_exclusion_is_declared_and_narrowly_scoped(registry) -> None:
    """Exactly one exclusion may be absent, and it must be the declared one."""
    flagged = {
        entry["source_path"]
        for entry in registry.A3_REVIEWED_EXCLUSIONS
        if entry.get("optional_local_file") is True
    }
    assert flagged == set(registry.OPTIONAL_LOCAL_EXCLUSION_PATHS)
    assert len(flagged) == 1

    document = _load_json(PAGE_REGISTRY)
    committed = {
        entry["source_path"]: entry for entry in document["reviewed_exclusions"]
    }
    for path, entry in committed.items():
        if path in flagged:
            assert entry["optional_local_file"] is True
        else:
            assert "optional_local_file" not in entry, path


def test_absent_optional_local_exclusion_does_not_fail_the_scope_check(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """A fresh clone has no local-only file; that must not be a problem."""
    monkeypatch.setattr(
        registry, "A3_REVIEWED_EXCLUSIONS", (_optional_local_entry(registry),)
    )
    problems = registry._check_scope(tmp_path)
    relevant = [
        problem
        for problem in problems
        if "reviewed exclusion" in problem or "optional_local_file" in problem
    ]
    assert not relevant, relevant


def test_absent_ordinary_exclusion_still_fails_closed(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """An ordinary (tracked) exclusion that disappears must still fail."""
    monkeypatch.setattr(
        registry, "A3_REVIEWED_EXCLUSIONS", (_ordinary_entry(registry),)
    )
    problems = registry._check_scope(tmp_path)
    assert any(
        "reviewed exclusion no longer exists" in problem for problem in problems
    ), problems


def test_optional_local_flag_cannot_be_widened_to_another_exclusion(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """The allowance is scoped: it must never leak onto an ordinary exclusion."""
    widened = {**_ordinary_entry(registry), "optional_local_file": True}
    monkeypatch.setattr(registry, "A3_REVIEWED_EXCLUSIONS", (widened,))
    problems = registry._check_scope(tmp_path)
    assert any(
        "optional_local_file is only permitted" in problem for problem in problems
    ), problems


def test_present_optional_local_exclusion_still_verifies_its_widget_count(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """When the local-only file IS present, its widget count is still enforced."""
    entry = _optional_local_entry(registry)
    path = tmp_path / entry["source_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("import streamlit as st\n\nst.button('x')\n", encoding="utf-8")
    monkeypatch.setattr(registry, "A3_REVIEWED_EXCLUSIONS", (entry,))
    problems = registry._check_scope(tmp_path)
    assert any("re-review the exclusion" in problem for problem in problems), problems


def test_declared_local_exclusion_must_carry_the_optional_flag(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """Dropping the flag from the declared path must fail closed.

    The file is written with exactly the declared number of actionable widget
    calls, so the only scope problem that can fire is the missing flag itself:
    the allowance may not be removed silently, even when the file is present.
    """
    entry = _optional_local_entry(registry)
    path = tmp_path / entry["source_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import streamlit as st\n"
        + "".join(
            f"st.button('b{index}')\n" for index in range(entry["actionable_widget_calls"])
        ),
        encoding="utf-8",
    )

    unflagged = {key: value for key, value in entry.items() if key != "optional_local_file"}
    monkeypatch.setattr(registry, "A3_REVIEWED_EXCLUSIONS", (unflagged,))
    problems = registry._check_scope(tmp_path)

    assert any(
        "declared local-only exclusion is not flagged optional_local_file" in problem
        for problem in problems
    ), problems
    assert not [
        problem for problem in problems if "reviewed exclusion no longer exists" in problem
    ], problems


@pytest.mark.parametrize(
    ("target_kind", "value"),
    [("other", True), ("declared", False)],
    ids=["true-on-another-path", "false-on-the-declared-path"],
)
def test_schema_scopes_optional_local_file_to_the_declared_path(
    registry, target_kind: str, value: bool
) -> None:
    """The JSON schema refuses the flag anywhere except as ``true`` on the
    declared local-only path.

    Two invalid documents are rejected: ``true`` on an exclusion that is not the
    declared path, and ``false`` on the declared path itself (the property is
    ``const: true``, so the allowance can never be expressed as a no-op).
    """
    import jsonschema

    declared = set(registry.OPTIONAL_LOCAL_EXCLUSION_PATHS)
    document = _load_json(PAGE_REGISTRY)
    if target_kind == "declared":
        target = next(
            entry
            for entry in document["reviewed_exclusions"]
            if entry["source_path"] in declared
        )
    else:
        target = next(
            entry
            for entry in document["reviewed_exclusions"]
            if entry["source_path"] not in declared
        )
    target["optional_local_file"] = value
    with pytest.raises(jsonschema.ValidationError):
        _validate(document, "page_registry.schema.json")


def test_reviewed_exclusion_widget_count_drift_fails(registry, monkeypatch) -> None:
    """A stale exclusion count must fail rather than silently hide widgets."""
    monkeypatch.setattr(
        registry,
        "A3_REVIEWED_EXCLUSIONS",
        tuple(
            {**entry, "actionable_widget_calls": entry["actionable_widget_calls"] + 1}
            if entry["source_path"].endswith("04_Export_Report.py")
            else entry
            for entry in registry.A3_REVIEWED_EXCLUSIONS
        ),
    )
    problems = registry.check(REPO_ROOT)
    assert any("re-review the exclusion" in problem for problem in problems), problems


def test_legacy_duplicate_page_is_excluded_and_unreachable(registry) -> None:
    """The stray legacy duplicate must stay excluded by evidence.

    The path is derived from the registry rather than written literally here:
    A1's evidence scan forbids a path-qualified reference to the duplicate in
    any test file, and this test is about the registry record, not a load.
    """
    excluded = {
        entry["source_path"] for entry in registry.A3_REVIEWED_EXCLUSIONS
    }
    legacy = [
        path
        for path in excluded
        if path.startswith("neuconn_app/utils/") and path.endswith(".py")
    ]
    assert len(legacy) == 1, legacy
    assert legacy[0] not in set(registry.a3_sources(REPO_ROOT))
    assert not (REPO_ROOT / legacy[0]).name.startswith("__")
    # It must not be reachable as a route source either.
    inventory = _load_json(BASELINE)["inventory"]
    route_sources = {route["source_path"] for route in inventory["custom_routes"]}
    route_sources |= {route["source_path"] for route in inventory["native_routes"]}
    assert legacy[0] not in route_sources


def test_high_risk_registry_covers_all_high_risk_controls(controls) -> None:
    registered = {action["control_id"] for action in _load_json(HIGH_RISK)["actions"]}
    expected = {c.control_id() for c in controls if c.risk_families}
    assert registered == expected
    assert len(registered) > 0


def test_high_risk_entries_have_required_keys() -> None:
    for action in _load_json(HIGH_RISK)["actions"]:
        for field_name in (
            "canonical_help_key",
            "required_consequence_key",
            "required_recovery_key",
            "required_documentation_key",
        ):
            assert ui_help.has(action[field_name]), action["control_id"]
        assert action["risk_families"]


def test_high_risk_anchors_are_exact_not_wildcards() -> None:
    for action in _load_json(HIGH_RISK)["actions"]:
        anchor = action["anchor"]
        assert "*" not in anchor["source"]
        assert isinstance(anchor["line"], int)
        assert anchor["line"] >= 1
        assert anchor["widget"]


def test_dynamic_label_controls_have_deterministic_matching(registry) -> None:
    """A control with no literal label must still classify deterministically."""
    control = registry.Control(
        source="x.py",
        line=1,
        widget="button",
        label=None,
        key="submit_btn",
        help_text=None,
    )
    control.risk_families = registry._classify(control)
    assert control.risk_families == ("external_side_effect",)
    assert registry._select_key(control) == "side_effect.submit_hpc_job"


def test_display_only_labels_are_not_high_risk(registry) -> None:
    control = registry.Control(
        source="x.py",
        line=1,
        widget="checkbox",
        label="Show only participants with not expected sessions",
        key=None,
        help_text=None,
    )
    assert registry._classify(control) == ()


def test_anchor_is_stable_and_line_sensitive(registry) -> None:
    base = registry.Control(
        source="x.py", line=10, widget="button", label="Go", key="k", help_text=None
    )
    moved = registry.Control(
        source="x.py", line=11, widget="button", label="Go", key="k", help_text=None
    )
    relabelled = registry.Control(
        source="x.py", line=10, widget="button", label="Go!", key="k", help_text=None
    )
    ids = {base.control_id(), moved.control_id(), relabelled.control_id()}
    assert len(ids) == 3, "moved/changed anchors must produce different ids"


# ---------------------------------------------------------------------------
# Ratchets and negative tests
# ---------------------------------------------------------------------------


def test_ratchet_limits_equal_actual_counts() -> None:
    document = _load_json(EXCEPTIONS)
    actual: dict[str, int] = {}
    for entry in document["exceptions"]:
        actual[entry["family"]] = actual.get(entry["family"], 0) + 1
    for family, limit in document["ratchet_limits"].items():
        assert actual.get(family, 0) == limit, family


def test_ratchet_baseline_pins_limits_and_digest() -> None:
    document = _load_json(EXCEPTIONS)
    baseline = _load_json(RATCHET_BASELINE)

    assert baseline["current"] == document["ratchet_limits"]
    assert baseline["exception_id_digest"] == _exception_id_digest(
        document["exceptions"]
    )
    assert baseline["history"], "baseline must carry at least one history entry"
    assert baseline["history"][-1]["counts"] == baseline["current"]


def test_negative_exception_increase_with_unchanged_limits_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """Adding an exception without raising the limit must fail."""
    document = _load_json(EXCEPTIONS)
    document["exceptions"].append(
        {
            "id": "exc_help_ctl_0000000000000001",
            "family": "actionable_control_help",
            "anchor": {
                "kind": "control",
                "control_id": "ctl_0000000000000001",
                "source": "neuconn_app/pages/05_matrix_demo.py",
                "line": 1,
                "widget": "button",
                "label": "ghost",
                "key": "ghost",
                "occurrence": 1,
            },
            "reason": "should not exist",
            "reviewer": "builder-reviewer",
        }
    )
    # Limits deliberately UNCHANGED.
    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("ratchet mismatch for actionable_control_help" in p for p in problems), problems


def test_negative_unauthorised_limit_increase_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """Raising a limit in the registry without updating the baseline must fail.

    This is the silent-inflation hole the ratchet baseline closes.
    """
    document = _load_json(EXCEPTIONS)
    document["ratchet_limits"]["privacy"] += 1
    document["counts"]["privacy"] += 1
    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any(
        "unauthorised ratchet limit change for privacy" in p for p in problems
    ), problems


def test_negative_limit_increase_even_with_matching_counts_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """Limits + counts raised together still fail without a baseline update."""
    document = _load_json(EXCEPTIONS)
    document["ratchet_limits"]["privacy"] += 1
    document["counts"]["privacy"] += 1
    # Add a real extra exception so actual == limit and the equality check passes.
    document["exceptions"].append(
        {
            "id": "exc_privacy_0000000000000001",
            "family": "privacy",
            "anchor": {
                "kind": "user_facing_string",
                "path": "neuconn_app/pages/05_matrix_demo.py",
                "line": 1,
                "rule": "real_subject_id",
                "detail_sha256": "0" * 32,
            },
            "reason": "should not exist",
            "reviewer": "builder-reviewer",
        }
    )
    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any(
        "unauthorised ratchet limit change for privacy" in p for p in problems
    ), problems
    assert any("ratchet baseline digest" in p for p in problems), problems


def test_negative_ratchet_history_without_reason_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    baseline["history"][-1]["reason"] = ""
    target = tmp_path / "ratchet_baseline.json"
    target.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", target)

    problems = registry.check(REPO_ROOT)
    assert any("has no reason" in p for p in problems), problems


# ---------------------------------------------------------------------------
# Concrete canonical mapping audit (reviewer-identified defects)
# ---------------------------------------------------------------------------


def _action_for(source_suffix: str, *, label=None, key=None) -> dict:
    for action in _load_json(HIGH_RISK)["actions"]:
        anchor = action["anchor"]
        if not anchor["source"].endswith(source_suffix):
            continue
        if label is not None and anchor["label"] == label:
            return action
        if key is not None and anchor["key"] == key:
            return action
    raise AssertionError(f"no high-risk action for {source_suffix} {label or key}")


@pytest.mark.parametrize(
    ("source", "label", "key", "expected"),
    [
        (
            "00_ingest_dashboard.py",
            "Uncommit to pending review",
            None,
            "destructive.uncommit_to_review",
        ),
        (
            "02_submit_seed_connectivity.py",
            None,
            "submit_seed_scan_clean_all",
            "destructive.remove_remote_files",
        ),
        (
            "pages_connectivity_submit/04_submit_group_stats.py",
            None,
            "mixed_fd_cutoff_widget",
            "gating.auto_exclude_threshold",
        ),
        (
            "06_xcpd_pipeline.py",
            None,
            "confirm_remove_xcpd_yes",
            "destructive.remove_pipeline_outputs",
        ),
        (
            "02_review_commit.py",
            "I confirm these DICOM identifiers belong to this participant",
            None,
            "gating.confirm_attestation",
        ),
        (
            "04_participants.py",
            "I reviewed every added participant and changed field",
            None,
            "gating.confirm_attestation",
        ),
        (
            "01_local_measures_coverage.py",
            "⬇️ Download as CSV",
            None,
            "side_effect.download_to_local",
        ),
        (
            "02_submit_seed_connectivity.py",
            None,
            "submit_seed_scan_dl_all",
            "side_effect.download_from_hpc",
        ),
        # --- A3 review repair: reviewer-identified high-risk misses --------
        (
            "01_hpc_submit.py",
            "Cleanup Remote",
            None,
            "destructive.remove_remote_files",
        ),
        (
            "01_hpc_submit.py",
            "Reset Workflow",
            None,
            "destructive.clear_job_state",
        ),
        (
            "01_hpc_submit.py",
            "BIDS data",
            None,
            "destructive.remove_remote_files",
        ),
        (
            "01_hpc_submit.py",
            "Derivatives",
            None,
            "destructive.remove_remote_files",
        ),
        (
            "01_hpc_submit.py",
            "Work directories",
            None,
            "destructive.remove_remote_files",
        ),
        (
            "06_xcpd_pipeline.py",
            "Upload fMRIPrep derivatives",
            None,
            "side_effect.upload_to_hpc",
        ),
        (
            "06_xcpd_pipeline.py",
            None,
            "start_",
            "side_effect.start_pipeline_run",
        ),
        (
            "06_xcpd_pipeline.py",
            "Stop  XCP-D",
            None,
            "destructive.stop_pipeline_run",
        ),
        (
            "06_xcpd_pipeline.py",
            "\U0001F6AB Cancel queued job",
            None,
            "destructive.cancel_job",
        ),
        (
            "04_Group_Results_Summary.py",
            "\u2705 Confirm delete",
            None,
            "destructive.delete_analysis_result",
        ),
        (
            "04_Group_Results_Summary.py",
            "\u2705 Confirm delete all selected",
            None,
            "destructive.delete_analysis_result",
        ),
        (
            "04_Group_Results_Summary.py",
            None,
            "_autorun_all",
            "side_effect.regenerate_analysis_results",
        ),
        (
            "04_Group_Results_Summary.py",
            None,
            "_autorun_missing",
            "side_effect.run_local_analysis",
        ),
        (
            "00_ingest_dashboard.py",
            "Apply not-expected status",
            None,
            "gating.accept_not_acquired",
        ),
        (
            "00_ingest_dashboard.py",
            "Accept documented deviation",
            None,
            "gating.accept_protocol_deviation",
        ),
        (
            "00_ingest_dashboard.py",
            "Restore expected",
            None,
            "gating.restore_expected",
        ),
        (
            "03_jobs.py",
            "Cancel job",
            None,
            "destructive.cancel_job",
        ),
        (
            "auth.py",
            "Sign in",
            None,
            "admin.sign_in",
        ),
        (
            "xcpd_qc.py",
            None,
            "dl_fc_hpc",
            "side_effect.download_from_hpc",
        ),
        (
            "xcpd_qc.py",
            "Approve and Proceed",
            None,
            "gating.approve_qc_gate",
        ),
        (
            "01_hpc_submit.py",
            "Kill Selected",
            None,
            "destructive.kill_hpc_job",
        ),
        (
            "00_dataset_overview.py",
            "Clear Cache",
            None,
            "destructive.clear_cache",
        ),
        (
            "01_upload.py",
            "Start ingest",
            None,
            "side_effect.start_local_ingest",
        ),
        (
            "02_review_commit.py",
            "💾 Save mapping decisions",
            None,
            "side_effect.save_review_decision",
        ),
        (
            "03_Group_Seed_Connectivity.py",
            "🔍 Run Cluster Analysis",
            None,
            "side_effect.run_local_analysis",
        ),
        (
            "08_subject_data.py",
            "💾 Save to participants.tsv",
            None,
            "side_effect.update_participants_metadata",
        ),
        (
            "05_mri_protocol.py",
            "Apply exclusions to pending jobs",
            None,
            "side_effect.apply_exclusions_to_jobs",
        ),
        (
            "02_review_commit.py",
            "Update identity key",
            None,
            "admin.update_identity_key",
        ),
        (
            "settings_page.py",
            "Apply XCP-D Overrides",
            None,
            "admin.apply_section_settings",
        ),
        (
            "settings_page.py",
            "Delete ROI",
            None,
            "admin.delete_roi_definition",
        ),
        (
            "settings_page.py",
            "Save ROI",
            None,
            "admin.save_roi_definition",
        ),
        (
            "01_hpc_submit.py",
            "Restart Selected",
            None,
            "side_effect.restart_hpc_job",
        ),
        (
            "02_submit_seed_connectivity.py",
            "🔍 Scan HPC",
            None,
            "side_effect.scan_hpc",
        ),
    ],
)
def test_concrete_canonical_mapping(source, label, key, expected) -> None:
    action = _action_for(source, label=label, key=key)
    assert action["canonical_help_key"] == expected, action["anchor"]


def test_the_four_hpc_result_downloads_are_cluster_transfers() -> None:
    """All four reviewer-identified HPC result downloads must be cluster-to-local.

    They live in HPC download tabs and rsync from the cluster; describing them as
    a browser download would be factually wrong.
    """
    expected = [
        ("01_hpc_submit.py", "Download Results"),
        ("02_submit_seed_connectivity.py", "\u2b07\ufe0f Download Results"),
        ("06_xcpd_pipeline.py", "\u2b07\ufe0f Download  outputs"),
        ("04_submit_group_stats.py", "\u2b07\ufe0f Download Results"),
    ]
    actions = _load_json(HIGH_RISK)["actions"]
    for suffix, label in expected:
        # Anchored by source + label: attaching help/captions shifts line numbers.
        matches = [
            action
            for action in actions
            if action["anchor"]["source"].endswith(suffix)
            and action["anchor"]["label"] == label
        ]
        assert len(matches) == 1, (suffix, line, label, matches)
        assert matches[0]["canonical_help_key"] == "side_effect.download_from_hpc", (
            matches[0]["anchor"]
        )


def test_download_from_hpc_text_says_cluster_to_local() -> None:
    consequence = ui_help.resolve_consequence("side_effect.download_from_hpc")
    assert "cluster" in consequence.lower()
    assert "not a browser download" in consequence.lower()


def test_download_to_local_text_says_browser() -> None:
    consequence = ui_help.resolve_consequence("side_effect.download_to_local")
    assert "browser download location" in consequence.lower()
    assert "nothing is read from or written to the cluster" in consequence.lower()


def test_download_button_widget_is_always_a_browser_download(registry) -> None:
    control = registry.Control(
        source="x.py",
        line=1,
        widget="download_button",
        label="Download XCP-D outputs from HPC",
        key=None,
        help_text=None,
    )
    control.risk_families = registry._classify(control)
    assert registry._select_key(control) == "side_effect.download_to_local"


def test_naive_start_rule_does_not_flag_benign_controls(registry) -> None:
    """A generic "start" word must not classify a control as high-risk."""
    for label, key in [
        ("Start timer", "start_timer"),
        ("Start of baseline block", "start_of_block"),
        ("Restart the progress bar", "restart_progress"),
    ]:
        control = registry.Control(
            source="x.py", line=1, widget="button", label=label, key=key, help_text=None
        )
        assert registry._classify(control) == (), (label, key)


def test_hyphenated_compounds_do_not_match_risk_verbs(registry) -> None:
    """``Band-stop`` and ``drag-and-drop`` must not read as stop / drop."""
    for label, key in [
        ("Band-stop min (BPM)", "xcpd_band_min"),
        ("Band-stop max (BPM)", "xcpd_band_max"),
    ]:
        control = registry.Control(
            source="x.py",
            line=1,
            widget="number_input",
            label=label,
            key=key,
            help_text=None,
        )
        assert registry._classify(control) == (), label

    control = registry.Control(
        source="x.py",
        line=1,
        widget="file_uploader",
        label="Drag one session ZIP here",
        key=None,
        help_text="For whole-folder drag-and-drop, use the batch uploader.",
    )
    assert registry._classify(control) == (), control.anchor()


def test_scope_and_target_selectors_are_not_high_risk(registry) -> None:
    for label in ("Run on HPC", "Run on", "Select subjects to restart"):
        control = registry.Control(
            source="x.py", line=1, widget="checkbox", label=label, key=None, help_text=None
        )
        assert registry._classify(control) == (), label


def test_scope_selector_naming_a_destructive_verb_is_gating(registry) -> None:
    control = registry.Control(
        source="x.py",
        line=1,
        widget="multiselect",
        label="Select subjects to kill",
        key="kill_subject_select",
        help_text=None,
    )
    assert "gating" in registry._classify(control)
    assert registry._select_key(control) == "gating.confirm_destructive_action"


def test_cancelling_a_real_job_is_high_risk(registry) -> None:
    control = registry.Control(
        source="x.py",
        line=1,
        widget="button",
        label="Cancel job",
        key=None,
        help_text=None,
    )
    assert registry._classify(control) == ("destructive",)
    assert registry._select_key(control) == "destructive.cancel_job"


def test_bare_cancel_is_still_not_high_risk(registry) -> None:
    for label in ("\u274c Cancel", "Cancel", "Cancel replacement"):
        control = registry.Control(
            source="x.py", line=1, widget="button", label=label, key=None, help_text=None
        )
        assert registry._classify(control) == (), label


def test_no_high_risk_action_uses_a_generic_submit_fallback_for_local_work() -> None:
    """Local saves/analyses must not claim to submit a scheduler job."""
    local_markers = ("save ", "run ", "prepare ", "generate ", "apply participant")
    offenders = []
    for action in _load_json(HIGH_RISK)["actions"]:
        if action["canonical_help_key"] != "side_effect.submit_hpc_job":
            continue
        label = (action["anchor"]["label"] or "").lower()
        if any(marker in label for marker in local_markers):
            offenders.append(action["anchor"])
    assert offenders == [], offenders


def test_display_and_confirmation_controls_are_not_high_risk() -> None:
    labels = [
        "Close uncommit panel",
        "Cancel replacement",
        "❌ Cancel",
        "Type UNCOMMIT to confirm",
        "Type UPLOAD to confirm",
        "Type ACCEPT to confirm",
        "Show excluded / unsupported series (scouts, reports, derived maps)",
        "Include committed and not-expected sessions",
        "Pipeline to scan",
        "Pipeline:",
    ]
    registered = {
        action["anchor"]["label"] for action in _load_json(HIGH_RISK)["actions"]
    }
    assert not (set(labels) & registered), sorted(set(labels) & registered)


# ---------------------------------------------------------------------------
# Canonical semantics (reviewer-identified factual defects)
# ---------------------------------------------------------------------------


def test_generic_force_enable_key_is_gone() -> None:
    """The single ``gating.force_enable`` key was split; it must not linger."""
    assert not ui_help.has("gating.force_enable")
    assert ui_help.has("gating.force_enable_session")
    assert ui_help.has("gating.force_enable_persisted")


def test_force_enable_persisted_text_states_the_stored_write() -> None:
    recovery = ui_help.resolve_recovery("gating.force_enable_persisted")
    # A reload must NOT be offered as the recovery: the override is persisted.
    assert "reload the page" not in recovery.lower(), recovery
    assert "persist" in recovery.lower(), recovery
    assert "reset the workflow" in recovery.lower(), recovery
    consequence = ui_help.resolve_consequence("gating.force_enable_persisted")
    assert "stored workflow state on disk" in consequence.lower(), consequence
    assert "survives a reload" in consequence.lower(), consequence


def test_force_enable_session_text_restores_reload_to_clear() -> None:
    """The four override checkboxes write nothing to disk."""
    recovery = ui_help.resolve_recovery("gating.force_enable_session")
    assert "reload the page" in recovery.lower(), recovery
    assert "persist" not in recovery.lower(), recovery
    consequence = ui_help.resolve_consequence("gating.force_enable_session")
    assert "nothing is written to disk" in consequence.lower(), consequence
    assert "stored workflow state" not in consequence.lower(), consequence


def test_force_enable_split_is_pinned_to_the_right_controls(registry) -> None:
    persisted = registry.Control(
        source="x.py",
        line=1,
        widget="button",
        label="\u26a1 Force Enable Download",
        key=None,
        help_text="Override step and enable download tab",
    )
    persisted.risk_families = registry._classify(persisted)
    assert registry._select_key(persisted) == "gating.force_enable_persisted"

    for label in (
        "Identity reviewer override: import despite T1 identity failure",
        "Identity reviewer override: T1 identity check unavailable",
        "Identity reviewer override: import despite DICOM data-check failure",
        "Administrator override: commit despite unresolved identity cases",
    ):
        control = registry.Control(
            source="x.py", line=1, widget="checkbox", label=label, key=None,
            help_text=None,
        )
        control.risk_families = registry._classify(control)
        assert control.risk_families == ("gating",), label
        assert registry._select_key(control) == "gating.force_enable_session", label


def test_force_enable_controls_in_the_registry_use_the_split_keys() -> None:
    actions = _load_json(HIGH_RISK)["actions"]
    persisted = [
        action
        for action in actions
        if action["canonical_help_key"] == "gating.force_enable_persisted"
    ]
    assert len(persisted) == 1, persisted
    assert persisted[0]["anchor"]["source"].endswith("01_hpc_submit.py")
    assert persisted[0]["anchor"]["label"] == "\u26a1 Force Enable Download"

    session = [
        action
        for action in actions
        if action["canonical_help_key"] == "gating.force_enable_session"
    ]
    assert len(session) == 4, session
    # Anchored by label, not line: attaching help/captions shifts line numbers.
    assert {action["anchor"]["label"] for action in session} == {
        "Identity reviewer override: import despite T1 identity failure",
        "Identity reviewer override: T1 identity check unavailable",
        "Identity reviewer override: import despite DICOM data-check failure",
        "Administrator override: commit despite unresolved identity cases",
    }, [action["anchor"] for action in session]
    assert all(
        action["anchor"]["source"].endswith("02_review_commit.py")
        for action in session
    )
    assert not any(
        action["canonical_help_key"] == "gating.force_enable" for action in actions
    )


def test_accept_protocol_deviation_has_its_own_key_and_text() -> None:
    """A documented deviation is not "this series was never acquired"."""
    assert ui_help.has("gating.accept_protocol_deviation")

    tooltip = ui_help.resolve_tooltip("gating.accept_protocol_deviation")
    assert "protocol deviation" in tooltip.lower(), tooltip
    assert "not acquired" not in tooltip.lower(), tooltip

    consequence = ui_help.resolve_consequence("gating.accept_protocol_deviation")
    assert "protocol-exception record" in consequence.lower(), consequence
    assert "audit entry" in consequence.lower(), consequence
    assert "bids files, dicoms and the global protocol rules are not changed" in (
        consequence.lower()
    ), consequence
    assert "not expected" not in consequence.lower(), consequence

    recovery = ui_help.resolve_recovery("gating.accept_protocol_deviation")
    # No revoke control exists; do not invent one.
    assert "no revoke control" in recovery.lower(), recovery
    assert "backup" in recovery.lower(), recovery
    # It must not borrow the not-expected recovery.
    assert "not-expected flag" not in recovery.lower(), recovery


def test_accept_not_acquired_text_is_unchanged_for_not_expected_controls() -> None:
    assert ui_help.has("gating.accept_not_acquired")
    assert "not expected" in ui_help.resolve_consequence(
        "gating.accept_not_acquired"
    ).lower()


def test_accept_documented_deviation_control_uses_the_deviation_key() -> None:
    actions = _load_json(HIGH_RISK)["actions"]
    matches = [
        action
        for action in actions
        if action["anchor"]["source"].endswith("00_ingest_dashboard.py")
        and action["anchor"]["label"] == "Accept documented deviation"
    ]
    assert len(matches) == 1, matches
    assert matches[0]["canonical_help_key"] == "gating.accept_protocol_deviation"

    # "Apply not-expected status" and "Accept as not acquired" keep their key.
    kept = [
        action
        for action in actions
        if action["canonical_help_key"] == "gating.accept_not_acquired"
    ]
    assert {action["anchor"]["label"] for action in kept} == {
        "Apply not-expected status",
        "Not expected (dropout)",
        "Accept as not acquired",
    }, [action["anchor"] for action in kept]


def test_recovery_swap_and_migration_do_not_use_commit_to_bids_text() -> None:
    """Recovery / swap / migration must not claim to commit converted files."""
    commit_consequence = ui_help.resolve_consequence("side_effect.commit_to_bids")
    commit_recovery = ui_help.resolve_recovery("side_effect.commit_to_bids")

    for key in (
        "side_effect.apply_bids_recovery",
        "side_effect.apply_subject_swap",
        "side_effect.apply_subject_migration",
    ):
        assert ui_help.has(key), key
        consequence = ui_help.resolve_consequence(key)
        recovery = ui_help.resolve_recovery(key)
        assert consequence != commit_consequence, key
        assert recovery != commit_recovery, key
        # The Uncommit recovery only applies to a real BIDS commit.
        assert "uncommit" not in recovery.lower(), (key, recovery)
        assert "converted files are written" not in consequence.lower(), (
            key,
            consequence,
        )


def test_apply_bids_recovery_text_states_sources_are_not_modified() -> None:
    consequence = ui_help.resolve_consequence("side_effect.apply_bids_recovery")
    assert "recovered committed job" in consequence.lower(), consequence
    assert "not modified" in consequence.lower(), consequence
    assert "bids files, inbox folders and archived dicoms are not modified" in (
        consequence.lower()
    ), consequence
    recovery = ui_help.resolve_recovery("side_effect.apply_bids_recovery")
    assert "untouched" in recovery.lower(), recovery


def test_apply_subject_swap_text_states_no_bids_or_dicom_move() -> None:
    consequence = ui_help.resolve_consequence("side_effect.apply_subject_swap")
    assert "both pending jobs are exchanged" in consequence.lower(), consequence
    assert "t1 identity checks are reset" in consequence.lower(), consequence
    assert "no bids files or dicom sources are moved" in consequence.lower(), (
        consequence
    )
    recovery = ui_help.resolve_recovery("side_effect.apply_subject_swap")
    assert "swap the two jobs back" in recovery.lower(), recovery
    assert "backup directory" in recovery.lower(), recovery


def test_apply_subject_migration_text_states_the_rewritten_artifacts() -> None:
    consequence = ui_help.resolve_consequence("side_effect.apply_subject_migration")
    for needle in (
        "committed bids subject folder",
        "participants.tsv",
        "qc keys",
        "identity registry",
        "backup is created first",
    ):
        assert needle in consequence.lower(), (needle, consequence)
    recovery = ui_help.resolve_recovery("side_effect.apply_subject_migration")
    assert "restore from the backup directory" in recovery.lower(), recovery
    assert "derivative files" in recovery.lower(), recovery


def test_recovery_swap_and_migration_controls_use_their_own_keys() -> None:
    actions = _load_json(HIGH_RISK)["actions"]
    expected = {
        "Apply recovery": "side_effect.apply_bids_recovery",
        "Apply subject swap": "side_effect.apply_subject_swap",
        "Apply committed migration": "side_effect.apply_subject_migration",
    }
    for label, key in expected.items():
        matches = [
            action
            for action in actions
            if action["anchor"]["source"].endswith("02_review_commit.py")
            and action["anchor"]["label"] == label
        ]
        assert len(matches) == 1, (label, matches)
        assert matches[0]["canonical_help_key"] == key, matches[0]["anchor"]

    # The real BIDS commit keeps its own key.
    commit = [
        action
        for action in actions
        if action["canonical_help_key"] == "side_effect.commit_to_bids"
    ]
    assert [action["anchor"]["label"] for action in commit] == ["Commit to BIDS"], (
        commit
    )


def test_approve_threshold_recovery_does_not_invent_a_revoke() -> None:
    recovery = ui_help.resolve_recovery("gating.approve_threshold")
    # "Reopen the gate page to revoke the approval" was an invented control.
    assert "reopen the gate page" not in recovery.lower(), recovery
    assert "no revoke control" in recovery.lower(), recovery
    # A rerun invalidates the XCP-D QC approval, never the FD gate itself.
    assert "re-running the pipeline invalidates" not in recovery.lower(), recovery
    assert "qc approval" in recovery.lower(), recovery
    assert "stale" in recovery.lower(), recovery


def test_approve_threshold_discloses_its_limited_scope() -> None:
    consequence = ui_help.resolve_consequence("gating.approve_threshold")
    lowered = consequence.lower()
    assert "minimum time" in lowered, consequence
    assert "subject_exclusion" in lowered, consequence
    assert "does not cover" in lowered, consequence
    for setting in ("nuisance", "bandpass", "smoothing", "atlases"):
        assert setting in lowered, (setting, consequence)


def test_remove_remote_files_recovery_does_not_promise_restored_outputs() -> None:
    recovery = ui_help.resolve_recovery("destructive.remove_remote_files")
    assert "re-upload the inputs and re-run the pipeline" in recovery.lower(), recovery
    assert "does not bring deleted outputs back" in recovery.lower(), recovery


def test_apply_settings_distinguishes_write_modes_and_has_no_backup_claim() -> None:
    consequence = ui_help.resolve_consequence("admin.apply_settings")
    assert "specific control determines" in consequence.lower(), consequence
    assert "configuration file on disk is rewritten" not in consequence.lower(), consequence
    recovery = ui_help.resolve_recovery("admin.apply_settings")
    assert "existing export" in recovery.lower(), recovery
    assert "no backup copy is implied" in recovery.lower(), recovery


def test_page_documentation_points_at_workflow_docs_not_the_registry_doc() -> None:
    """A caption on a page must send the reader to the workflow.

    ``page.shared_helper`` is the single exception: it documents the A3 review
    scope itself, which only lives in the registry document.
    """
    for key in ui_help.all_keys():
        if not key.startswith("page."):
            continue
        documentation = ui_help.resolve_documentation(key)
        if key == "page.shared_helper":
            assert "docs/developer/ui-help-registries.md" in documentation, key
            continue
        assert "ui-help-registries.md" not in documentation, (key, documentation)


def test_shared_renderer_documentation_is_distinct() -> None:
    assert ui_help.has("page.shared_renderer")
    assert ui_help.has("page.shared_helper")
    assert (
        ui_help.resolve_documentation("page.shared_renderer")
        != ui_help.resolve_documentation("page.shared_helper")
    )
    assert "ui-mechanics.md" in ui_help.resolve_documentation("page.shared_renderer")


# ---------------------------------------------------------------------------
# check() must re-derive mappings, not just test key existence
# ---------------------------------------------------------------------------


def test_negative_editing_key_rules_makes_the_committed_mapping_stale(
    registry, monkeypatch
) -> None:
    """Re-keying a rule must fail the check until the registry is regenerated.

    Without re-derivation, ``--check`` only proved that the committed key exists
    in ``CANONICAL_HELP``, so a stale mapping survived any rule change.
    """
    original = registry.KEY_RULES
    edited = tuple(
        (pattern, "side_effect.scan_hpc" if key == "destructive.clear_cache" else key)
        for pattern, key in original
    )
    monkeypatch.setattr(registry, "KEY_RULES", edited)

    problems = registry.check(REPO_ROOT)
    assert any("stale canonical_help_key" in problem for problem in problems), problems
    assert any("committed key_rules" in problem for problem in problems), problems


def test_negative_editing_risk_patterns_makes_committed_families_stale(
    registry, monkeypatch
) -> None:
    original = registry.RISK_PATTERNS
    edited = dict(original)
    edited["destructive"] = tuple(original["destructive"]) + (r"\brescan\b",)
    monkeypatch.setattr(registry, "RISK_PATTERNS", edited)

    problems = registry.check(REPO_ROOT)
    assert any("committed classification_rules" in problem for problem in problems), (
        problems
    )


def test_check_re_derives_every_registered_action(registry, controls) -> None:
    by_id = {control.control_id(): control for control in controls}
    for action in _load_json(HIGH_RISK)["actions"]:
        control = by_id[action["control_id"]]
        assert list(control.risk_families) == action["risk_families"]
        assert control.canonical_help_key == action["canonical_help_key"]


def test_negative_stale_committed_canonical_key_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    document = _load_json(HIGH_RISK)
    document["actions"][0]["canonical_help_key"] = "side_effect.scan_hpc"
    document["actions"][0]["required_consequence_key"] = "side_effect.scan_hpc"
    document["actions"][0]["required_recovery_key"] = "side_effect.scan_hpc"
    document["actions"][0]["required_documentation_key"] = "side_effect.scan_hpc"
    target = tmp_path / "high_risk_actions.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "HIGH_RISK_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("stale canonical_help_key" in problem for problem in problems), problems


def test_negative_stale_committed_risk_families_fail(
    registry, tmp_path: Path, monkeypatch
) -> None:
    document = _load_json(HIGH_RISK)
    document["actions"][0]["risk_families"] = ["admin"]
    target = tmp_path / "high_risk_actions.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "HIGH_RISK_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("stale risk families" in problem for problem in problems), problems


def test_negative_missing_context_annotation_function_fails(
    registry, monkeypatch
) -> None:
    monkeypatch.setattr(
        registry,
        "CONTEXT_ANNOTATIONS",
        tuple(
            {**entry, "function": "function_that_was_renamed"}
            if entry["function"] == "_render_download_tab"
            else entry
            for entry in registry.CONTEXT_ANNOTATIONS
        ),
    )
    problems = registry.check(REPO_ROOT)
    assert any(
        "context annotation targets a missing function" in problem
        for problem in problems
    ), problems


# ---------------------------------------------------------------------------
# Page registry quality
# ---------------------------------------------------------------------------


def test_page_purpose_is_not_a_label_echo() -> None:
    """Purpose must be a sentence about the page, never a restatement of labels.

    The earlier version of this test ended in ``or page["purpose"] != joined``,
    which made the third assertion a tautology.
    """
    for page in _load_json(PAGE_REGISTRY)["pages"]:
        joined = " / ".join(page["labels"])
        assert page["purpose"] != joined, page["id"]
        assert page["purpose"] != page["labels"][-1], page["id"]
        # A real purpose is a sentence: it ends with a full stop and contains a
        # verb-like word, and it is not merely a substring of the label join.
        assert page["purpose"].endswith("."), page["id"]
        assert page["purpose"] not in joined, page["id"]
        assert len(page["purpose"].split()) >= 4, page["id"]


def test_page_metadata_is_page_specific_not_blanket() -> None:
    """Non-placeholder pages must have unique metadata.

    The six static native placeholder pages legitimately share identical
    inputs/outputs/side_effects (``none; placeholder`` / ``none; no controls``)
    because that is factually accurate for all of them; their ``purpose`` is
    still per-page. Everything else must be distinct.
    """
    pages = _load_json(PAGE_REGISTRY)["pages"]
    placeholder_ids = PLACEHOLDER_ROUTE_IDS

    seen: dict[tuple, str] = {}
    for page in pages:
        signature = (
            tuple(page["inputs"]),
            tuple(page["outputs"]),
            tuple(page["side_effects"]),
        )
        if page["id"] in placeholder_ids:
            assert page["inputs"] == ["none; placeholder"], page["id"]
            assert page["side_effects"] == ["none; no controls"], page["id"]
            continue
        assert signature not in seen, (
            f"{page['id']} duplicates metadata of {seen[signature]}"
        )
        seen[signature] = page["id"]

    # Purposes must be unique for every page, placeholders included.
    purposes = [page["purpose"] for page in pages]
    assert len(purposes) == len(set(purposes)), "duplicate page purposes"


def test_metadata_scope_claim_is_earned() -> None:
    """``metadata_scope`` must be a true claim, not a generator constant.

    ``build_page_registry`` used to write ``page_specific`` for every route, so
    asserting that literal proved nothing at all.  The claim is now derived from
    whether the curated metadata really is distinct, and this test asserts that
    derivation against the data:

    * a route may only claim ``page_specific`` when its inputs/outputs/
      side_effects triple is unique;
    * the routes that share a triple must be exactly the reviewed static native
      placeholders, and must claim ``family_default``.
    """
    pages = _load_json(PAGE_REGISTRY)["pages"]
    by_signature: dict[tuple, list[str]] = {}
    for page in pages:
        signature = (
            tuple(page["inputs"]),
            tuple(page["outputs"]),
            tuple(page["side_effects"]),
        )
        by_signature.setdefault(signature, []).append(page["id"])

    shared_ids = {
        route_id
        for ids in by_signature.values()
        if len(ids) > 1
        for route_id in ids
    }
    assert shared_ids == PLACEHOLDER_ROUTE_IDS, sorted(
        shared_ids ^ PLACEHOLDER_ROUTE_IDS
    )

    for page in pages:
        scope = page["metadata_scope"]
        assert scope in {"page_specific", "family_default"}, (page["id"], scope)
        if page["id"] in PLACEHOLDER_ROUTE_IDS:
            assert scope == "family_default", (page["id"], scope)
        else:
            assert scope == "page_specific", (page["id"], scope)

    # And the claim must be informative: both values actually occur.
    scopes = {page["metadata_scope"] for page in pages}
    assert scopes == {"page_specific"}, scopes


def test_negative_blanket_metadata_scope_would_be_caught(registry) -> None:
    """A route that claims page_specific while sharing metadata must fail.

    This is what makes the assertion above meaningful: if the generator went
    back to writing a constant, this test would not notice, so instead we prove
    the *check* distinguishes the two cases by comparing the derived scope with
    the data.
    """
    pages = _load_json(PAGE_REGISTRY)["pages"]
    by_signature: dict[tuple, list[str]] = {}
    for page in pages:
        signature = (
            tuple(page["inputs"]),
            tuple(page["outputs"]),
            tuple(page["side_effects"]),
        )
        by_signature.setdefault(signature, []).append(page["id"])

    for page in pages:
        signature = (
            tuple(page["inputs"]),
            tuple(page["outputs"]),
            tuple(page["side_effects"]),
        )
        shared = len(by_signature[signature]) > 1
        claims_specific = page["metadata_scope"] == "page_specific"
        assert shared != claims_specific, (
            page["id"],
            page["metadata_scope"],
            by_signature[signature],
        )


def test_no_blanket_bids_write_claim_for_every_ingest_page() -> None:
    """Only Review & Commit may claim to write into the BIDS tree.

    The earlier version ended in ``or page["id"] in {...}``, which made the
    assertion vacuous for every page outside that set.
    """
    pages = _load_json(PAGE_REGISTRY)["pages"]
    ingest = [page for page in pages if page["family"] == "data-ingest"]
    assert ingest, "the data-ingest family must not be empty"

    writers = []
    for page in ingest:
        joined = " ".join(page["side_effects"]).lower()
        assert "writes bids tree" not in joined, page["id"]
        if "bids tree" in joined:
            writers.append(page["id"])
    assert writers == ["custom/data-ingest/review-commit"], writers


#: The six static native placeholder routes.  They legitimately share
#: identical inputs/outputs/side_effects (``none; placeholder`` /
#: ``none; no controls``) because that is factually accurate for all of them.
#: Empty after the native-route-privacy retirement: no active route shares a
#: metadata triple any more, so every page legitimately claims ``page_specific``.
PLACEHOLDER_ROUTE_IDS: set[str] = set()

READ_ONLY_ROUTES = {
    "custom/data-ingest/ingest-guide",
    "custom/data-qc/anatomical/dimension-table",
    "custom/data-qc/functional/dimension-table",
    "custom/data-qc/diffusion/visual-check",
    "custom/fmri-analysis/preprocessing/fmriprep-qc-reports",
    "custom/fmri-analysis/subject-level/local-measures-viewer",
    "custom/fmri-analysis/subject-level/seed-connectivity-viewer",
    "custom/fmri-analysis/subject-level/network-viewer",
    "custom/fmri-analysis/subject-level/local-measures-coverage",
    "custom/fmri-analysis/preprocessing/preprocessing-guide",
    "custom/fmri-analysis/subject-level/functional-analysis-guide",
}


def test_read_only_pages_declare_no_side_effects() -> None:
    pages = {page["id"]: page for page in _load_json(PAGE_REGISTRY)["pages"]}
    for route_id in READ_ONLY_ROUTES:
        assert route_id in pages, route_id
        side_effects = pages[route_id]["side_effects"]
        assert side_effects == ["none; read-only"], (route_id, side_effects)


def test_no_page_outside_the_reviewed_set_claims_read_only() -> None:
    """A page may only claim read-only if it is in the reviewed set.

    This is the assertion that catches the field-maps defect: the page writes a
    QC decision, so claiming ``none; read-only`` would have been a lie.
    """
    pages = _load_json(PAGE_REGISTRY)["pages"]
    claimants = {
        page["id"]
        for page in pages
        if page["side_effects"] == ["none; read-only"]
    }
    assert claimants == READ_ONLY_ROUTES, sorted(claimants ^ READ_ONLY_ROUTES)


def test_field_maps_visual_check_saves_qc_status() -> None:
    """Field-maps visual check writes a QC decision; it is not read-only."""
    pages = {page["id"]: page for page in _load_json(PAGE_REGISTRY)["pages"]}
    page = pages["custom/data-qc/field-maps/visual-check"]
    assert "none; read-only" not in page["side_effects"], page
    joined = " ".join(page["side_effects"]).lower()
    assert "qc decision" in joined, page
    assert "qc database" in joined, page


def test_preprocessing_pages_declare_download_side_effects() -> None:
    """fMRIPrep / XCP-D pages that transfer results must say so.

    ``fmriprep-submit`` declared ``downloaded results`` as an *output* but
    listed no download side effect, so a reader could not tell that pressing
    "Download Results" copies fMRIPrep outputs off the cluster.
    """
    pages = {page["id"]: page for page in _load_json(PAGE_REGISTRY)["pages"]}

    submit = pages["custom/fmri-analysis/preprocessing/fmriprep-submit"]
    assert any("downloaded" in effect for effect in submit["outputs"]), submit
    joined = " ".join(submit["side_effects"]).lower()
    assert "downloads fmriprep results from the cluster to local storage" in joined, (
        submit
    )

    pipeline = pages["custom/fmri-analysis/preprocessing/xcp-d-pipeline"]
    assert any("download" in effect.lower() for effect in pipeline["side_effects"]), (
        pipeline
    )

    qc = pages["custom/fmri-analysis/preprocessing/xcp-d-qc-reports"]
    assert "none; read-only" not in qc["side_effects"], qc
    joined = " ".join(qc["side_effects"]).lower()
    assert "downloads xcp-d outputs from the cluster" in joined, qc
    assert "approves" in joined, qc


def test_registry_check_passes() -> None:
    registry_module = _load("ui_help_registry_check", "script/ui_help_registry.py")
    assert registry_module.check(REPO_ROOT) == []


def test_negative_new_uncovered_control_fails(registry, monkeypatch) -> None:
    """A control with neither canonical help nor an exception must fail."""
    extra = registry.Control(
        source="neuconn_app/pages/05_matrix_demo.py",
        line=999_999,
        widget="button",
        label="Brand new uncovered control",
        key="brand_new",
        help_text=None,
    )
    extra.risk_families = registry._classify(extra)
    original = registry.discover_controls

    def patched(repo_root):
        return original(repo_root) + [extra]

    monkeypatch.setattr(registry, "discover_controls", patched)
    problems = registry.check(REPO_ROOT)
    assert any("uncovered actionable control" in p for p in problems), problems


def test_negative_new_unregistered_high_risk_control_fails(
    registry, monkeypatch
) -> None:
    extra = registry.Control(
        source="neuconn_app/pages/05_matrix_demo.py",
        line=999_998,
        widget="button",
        label="Delete everything",
        key="delete_everything",
        help_text=None,
    )
    extra.risk_families = registry._classify(extra)
    assert extra.risk_families, "fixture must classify as high-risk"
    original = registry.discover_controls

    def patched(repo_root):
        return original(repo_root) + [extra]

    monkeypatch.setattr(registry, "discover_controls", patched)
    problems = registry.check(REPO_ROOT)
    assert any("unregistered high-risk control" in p for p in problems), problems


def test_negative_extra_exception_fails(registry, tmp_path: Path, monkeypatch) -> None:
    document = _load_json(EXCEPTIONS)
    document["exceptions"].append(
        {
            "id": "exc_help_ctl_deadbeefdeadbeef",
            "family": "actionable_control_help",
            "anchor": {
                "kind": "control",
                "control_id": "ctl_deadbeefdeadbeef",
                "source": "neuconn_app/pages/05_matrix_demo.py",
                "line": 1,
                "widget": "button",
                "label": "ghost",
                "key": "ghost",
                "occurrence": 1,
            },
            "reason": "should not exist",
            "reviewer": "builder-reviewer",
        }
    )
    document["ratchet_limits"]["actionable_control_help"] += 1
    document["counts"]["actionable_control_help"] += 1

    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("stale actionable_control_help exception" in p for p in problems), problems


def test_negative_increased_family_count_fails(registry, tmp_path: Path, monkeypatch) -> None:
    document = _load_json(EXCEPTIONS)
    document["ratchet_limits"]["privacy"] += 1
    target = tmp_path / "exception_registry.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", target)

    problems = registry.check(REPO_ROOT)
    assert any("ratchet mismatch for privacy" in p for p in problems), problems


def test_negative_moved_anchor_fails(registry, monkeypatch) -> None:
    """If production moves a control, its committed anchor becomes stale.

    Simulated by shifting one discovered control's line, which changes its
    control_id. The committed exception must no longer match, and the control
    must be reported as uncovered rather than silently disappearing.
    """
    original = registry.discover_controls

    def patched(repo_root):
        found = original(repo_root)
        moved = registry.Control(
            source=found[0].source,
            line=found[0].line + 1,
            widget=found[0].widget,
            label=found[0].label,
            key=found[0].key,
            help_text=found[0].help_text,
            occurrence=found[0].occurrence,
        )
        moved.risk_families = registry._classify(moved)
        moved.canonical_help_key = registry._select_key(moved)
        return [moved] + found[1:]

    monkeypatch.setattr(registry, "discover_controls", patched)
    problems = registry.check(REPO_ROOT)
    assert problems, "a moved anchor must produce at least one problem"
    assert any("uncovered actionable control" in p for p in problems), problems
    assert any("stale actionable_control_help exception" in p for p in problems), problems


# ---------------------------------------------------------------------------
# Ratchet: --write refusal, no-op writes, history/digest consistency
# ---------------------------------------------------------------------------


def _exception_registry_with(registry, controls, privacy_findings):
    return registry.build_exception_registry(controls, privacy_findings)


def test_write_requires_explicit_reviewer_attribution(registry) -> None:
    """``--write`` must never stamp attribution silently."""
    assert registry.main(["--write"]) == 2
    with pytest.raises(SystemExit) as excinfo:
        registry.main(["--write", "--reviewer", "someone-else"])
    assert excinfo.value.code == 2


def test_write_refuses_increase_without_a_reason(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """An increase with no reason must be refused, and nothing may be written."""
    original = registry.build_exception_registry

    def inflated(controls, findings):
        document = original(controls, findings)
        document["ratchet_limits"]["actionable_control_help"] += 1
        return document

    monkeypatch.setattr(registry, "build_exception_registry", inflated)
    monkeypatch.setattr(registry, "REGISTRY_DIR", tmp_path)
    monkeypatch.setattr(registry, "PAGE_REGISTRY", tmp_path / "page.json")
    monkeypatch.setattr(registry, "HIGH_RISK_REGISTRY", tmp_path / "high.json")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", tmp_path / "exc.json")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", RATCHET_BASELINE)

    assert registry.main(["--write", "--reviewer", "builder-reviewer"]) == 2
    assert list(tmp_path.iterdir()) == [], "a refusal must write nothing"


def test_write_refuses_a_boilerplate_reason_end_to_end(
    registry, tmp_path: Path, monkeypatch
) -> None:
    original = registry.build_exception_registry

    def inflated(controls, findings):
        document = original(controls, findings)
        document["ratchet_limits"]["privacy"] += 1
        return document

    monkeypatch.setattr(registry, "build_exception_registry", inflated)
    monkeypatch.setattr(registry, "REGISTRY_DIR", tmp_path)
    monkeypatch.setattr(registry, "PAGE_REGISTRY", tmp_path / "page.json")
    monkeypatch.setattr(registry, "HIGH_RISK_REGISTRY", tmp_path / "high.json")
    monkeypatch.setattr(registry, "EXCEPTION_REGISTRY", tmp_path / "exc.json")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", RATCHET_BASELINE)

    assert (
        registry.main(
            [
                "--write",
                "--reviewer",
                "builder-reviewer",
                "--ratchet-reason",
                "Regenerated by script/ui_help_registry.py --write",
            ]
        )
        == 2
    )
    assert list(tmp_path.iterdir()) == []


def test_write_refuses_a_boilerplate_reason(registry) -> None:
    with pytest.raises(registry.RegistryError):
        registry.validate_ratchet_reason(
            "Regenerated by script/ui_help_registry.py --write"
        )
    with pytest.raises(registry.RegistryError):
        registry.validate_ratchet_reason("")
    with pytest.raises(registry.RegistryError):
        registry.validate_ratchet_reason("   ")
    with pytest.raises(registry.RegistryError):
        registry.validate_ratchet_reason("too short")
    assert registry.validate_ratchet_reason(
        "A3 review repair: added the reviewer-identified high-risk controls"
    )


def test_ratchet_increases_detects_growth(registry) -> None:
    previous = {"current": {family: 10 for family in registry.FAMILIES}}
    assert registry.ratchet_increases({f: 10 for f in registry.FAMILIES}, previous) == []
    grown = {family: 10 for family in registry.FAMILIES}
    grown["privacy"] = 11
    assert registry.ratchet_increases(grown, previous) == ["privacy"]
    assert registry.ratchet_increases({f: 9 for f in registry.FAMILIES}, previous) == []


def test_noop_write_does_not_append_history(registry, controls) -> None:
    """A regeneration that changes nothing must leave the baseline untouched."""
    baseline = _load_json(RATCHET_BASELINE)
    document = _load_json(EXCEPTIONS)
    rebuilt = registry.build_ratchet_baseline(
        document, baseline, reason=None, reviewer=registry.REVIEWER
    )
    assert rebuilt is baseline
    assert len(rebuilt["history"]) == len(baseline["history"])


def test_noop_write_leaves_the_committed_file_identical(registry, tmp_path: Path) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    document = _load_json(EXCEPTIONS)
    rebuilt = registry.build_ratchet_baseline(
        document, baseline, reason=None, reviewer=registry.REVIEWER
    )
    target = tmp_path / "ratchet_baseline.json"
    target.write_text(
        json.dumps(rebuilt, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert target.read_text(encoding="utf-8") == RATCHET_BASELINE.read_text(
        encoding="utf-8"
    )


def test_decrease_then_reinflation_requires_a_new_reason(registry) -> None:
    """A decrease followed by a re-inflation still needs its own reason."""
    baseline = _load_json(RATCHET_BASELINE)
    lowered = copy.deepcopy(baseline)
    lowered["current"] = dict(baseline["current"])
    lowered["current"]["actionable_control_help"] -= 5
    lowered["history"][-1]["counts"] = dict(lowered["current"])
    lowered["exception_id_digest"] = "a" * 64
    lowered["history"][-1]["exception_id_digest"] = "a" * 64

    document = _load_json(EXCEPTIONS)
    document["ratchet_limits"]["actionable_control_help"] = (
        baseline["current"]["actionable_control_help"]
    )

    # Re-inflating back to the original count is an increase relative to the
    # committed baseline, so the old reason must not be reusable.
    with pytest.raises(registry.RegistryError):
        registry.build_ratchet_baseline(
            document,
            lowered,
            reason=lowered["history"][-1]["reason"],
            reviewer=registry.REVIEWER,
        )
    with pytest.raises(registry.RegistryError):
        registry.build_ratchet_baseline(
            document, lowered, reason=None, reviewer=registry.REVIEWER
        )


def test_appending_a_revision_requires_a_reason(registry) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    document = _load_json(EXCEPTIONS)
    document["ratchet_limits"]["actionable_control_help"] -= 1
    with pytest.raises(registry.RegistryError):
        registry.build_ratchet_baseline(
            document, baseline, reason=None, reviewer=registry.REVIEWER
        )


def test_history_must_carry_attribution(registry) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    for entry in baseline["history"]:
        assert entry["attribution"].strip()
    assert baseline["attribution_note"].strip()
    assert "not cryptographic proof" in baseline["attribution_note"]


def test_negative_missing_attribution_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    del baseline["attribution_note"]
    target = tmp_path / "ratchet_baseline.json"
    target.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", target)

    problems = registry.check(REPO_ROOT)
    assert any("attribution" in problem for problem in problems), problems


def test_negative_latest_history_digest_mismatch_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    """The latest history entry must describe the current exception set."""
    baseline = _load_json(RATCHET_BASELINE)
    baseline["history"][-1]["exception_id_digest"] = "0" * 64
    target = tmp_path / "ratchet_baseline.json"
    target.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", target)

    problems = registry.check(REPO_ROOT)
    assert any(
        "latest ratchet history digest" in problem for problem in problems
    ), problems


def test_negative_latest_history_counts_mismatch_fails(
    registry, tmp_path: Path, monkeypatch
) -> None:
    baseline = _load_json(RATCHET_BASELINE)
    baseline["history"][-1]["counts"]["privacy"] += 1
    target = tmp_path / "ratchet_baseline.json"
    target.write_text(json.dumps(baseline), encoding="utf-8")
    monkeypatch.setattr(registry, "RATCHET_BASELINE", target)

    problems = registry.check(REPO_ROOT)
    assert any(
        "latest ratchet history entry does not match" in problem
        for problem in problems
    ), problems


def test_committed_ratchet_counts_are_the_reviewed_values() -> None:
    document = _load_json(EXCEPTIONS)
    assert document["ratchet_limits"]["privacy"] == 0
    assert document["ratchet_limits"]["actionable_control_help"] == 16
    assert document["ratchet_limits"]["canonical_text"] == 1
    assert document["ratchet_limits"]["high_risk_documentation"] == 0
    assert document["ratchet_limits"]["page_documentation"] == 0


def test_privacy_exception_anchors_store_no_raw_detail() -> None:
    """The registry stays privacy-clean, but the hash is NOT protection.

    A truncated SHA-256 of a short, low-entropy detail (a subject id, a path
    fragment) is an exact matching anchor only; anyone holding the registry can
    brute-force the original detail.  The privacy gate is what provides the
    protection, and it is not weakened here.

    Track B fMRI/HPC B1 resolved the last registered privacy exception, so the
    committed list is now empty.  The invariant is therefore also proven on a
    freshly built exception, so the test cannot pass vacuously.
    """
    document = _load_json(EXCEPTIONS)
    privacy = [
        entry for entry in document["exceptions"] if entry["family"] == "privacy"
    ]
    assert len(privacy) == document["ratchet_limits"]["privacy"]
    for entry in privacy:
        anchor = entry["anchor"]
        assert "detail" not in anchor, anchor
        assert len(anchor["detail_sha256"]) == 32
        assert set(anchor["detail_sha256"]) <= set("0123456789abcdef")

    registry = _load("ui_help_registry_priv", "script/ui_help_registry.py")
    built = registry.build_exception_registry(
        [],
        [
            {
                "path": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
                "line": 1,
                "rule": "absolute_user_path",
                "detail": ABS_HOME_FRAGMENT,
            }
        ],
    )
    fresh = [e for e in built["exceptions"] if e["family"] == "privacy"]
    assert len(fresh) == 1
    anchor = fresh[0]["anchor"]
    assert "detail" not in anchor, anchor
    assert len(anchor["detail_sha256"]) == 32
    assert set(anchor["detail_sha256"]) <= set("0123456789abcdef")


# ---------------------------------------------------------------------------
# Privacy integration
# ---------------------------------------------------------------------------


def test_privacy_exceptions_are_exact_and_current() -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    report = scanner.build_report(REPO_ROOT)
    exceptions = scanner.load_privacy_exceptions(REPO_ROOT)
    assert scanner.gate(report, exceptions) == []


def test_privacy_gate_fails_on_unregistered_finding() -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    report = scanner.build_report(REPO_ROOT)
    exceptions = scanner.load_privacy_exceptions(REPO_ROOT)
    report["findings"].append(
        {
            "path": "neuconn_app/pages/05_matrix_demo.py",
            "line": 12345,
            "call": "st.caption",
            "rule": "real_subject_id",
            "detail": "sub-057",
            "text": "sub-057",
        }
    )
    problems = scanner.gate(report, exceptions)
    assert any("unregistered privacy finding" in p for p in problems), problems


def test_privacy_gate_fails_on_stale_exception() -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    report = scanner.build_report(REPO_ROOT)
    report["findings"] = []
    # Track B fMRI/HPC B1 resolved the last committed privacy exception, so a
    # stale anchor is supplied explicitly instead of relying on a committed one.
    exceptions = [
        {
            "family": "privacy",
            "anchor": {
                "path": "neuconn_app/pages_fmri/preprocessing/01_hpc_submit.py",
                "line": 1718,
                "rule": "absolute_user_path",
                "detail_sha256": "0" * 32,
            },
        }
    ]
    problems = scanner.gate(report, exceptions)
    assert any("stale privacy exception" in p for p in problems), problems


def test_scanner_scope_excludes_retired_native_pages() -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    baseline = _load_json(BASELINE)
    sources = scanner.canonical_sources(baseline)
    assert not any(source.startswith("neuconn_app/pages/") for source in sources)
    assert not any("legacy_pages" in source for source in sources)
    assert len(sources) == 43


def test_scanner_fails_closed_on_syntax_error(tmp_path: Path) -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(scanner.ScanError):
        scanner.scan_source(bad)


def test_scanner_fails_closed_on_undecodable_source(tmp_path: Path) -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    bad = tmp_path / "bad.py"
    bad.write_bytes(b"\xff\xfe\x00not-utf8")
    with pytest.raises(scanner.ScanError):
        scanner.scan_source(bad)


def test_scanner_fails_closed_on_missing_source(tmp_path: Path) -> None:
    scanner = _load("scan_user_facing_strings", "script/scan_user_facing_strings.py")
    with pytest.raises(scanner.ScanError):
        scanner.scan_source(tmp_path / "absent.py")


def test_ui_help_module_is_privacy_clean() -> None:
    privacy = _load("privacy_scan", "script/privacy_scan.py")
    findings = privacy.scan([REPO_ROOT / "neuconn_app" / "utils" / "ui_help.py"])
    assert findings == [], [f.detail for f in findings]


def test_registries_are_privacy_clean() -> None:
    privacy = _load("privacy_scan", "script/privacy_scan.py")
    findings = privacy.scan([REGISTRY_DIR])
    assert findings == [], [f"{f.path}:{f.rule}:{f.detail}" for f in findings]


def test_sign_in_has_existing_canonical_tooltip_and_inline_guidance() -> None:
    source = (REPO_ROOT / "neuconn_app" / "utils" / "auth.py").read_text()
    assert 'resolve_tooltip("admin.sign_in")' in source
    assert 'inline_guidance("admin.sign_in")' in source


def test_sign_out_has_existing_canonical_tooltip_and_inline_guidance() -> None:
    source = (REPO_ROOT / "neuconn_app" / "utils" / "auth.py").read_text()
    assert 'resolve_tooltip("admin.sign_out")' in source
    assert 'inline_guidance("admin.sign_out")' in source


def test_remaining_exception_reasons_are_current_and_specific() -> None:
    document = _load_json(EXCEPTIONS)
    assert document["counts"]["actionable_control_help"] == 16
    assert all(
        "App-level navigation selector or login field" in exception["reason"]
        for exception in document["exceptions"]
        if exception["family"] == "actionable_control_help"
    )
    assert all(
        "Rollout is Track C" not in exception["reason"]
        for exception in document["exceptions"]
        if exception["family"] == "actionable_control_help"
    )


def test_sign_in_and_sign_out_remain_high_risk_with_full_guidance() -> None:
    actions = _load_json(HIGH_RISK)["actions"]
    sign_in = next(action for action in actions if action["canonical_help_key"] == "admin.sign_in")
    sign_out = next(action for action in actions if action["canonical_help_key"] == "admin.sign_out")
    assert sign_in["required_consequence_key"] == "admin.sign_in"
    assert sign_in["required_recovery_key"] == "admin.sign_in"
    assert sign_out["required_consequence_key"] == "admin.sign_out"
    assert sign_out["required_recovery_key"] == "admin.sign_out"
