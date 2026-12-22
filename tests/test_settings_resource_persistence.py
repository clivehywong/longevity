"""Focused regression tests for the Settings resource section and its write target.

Three properties are proven here:

1. Settings edits and saves the **active project's own registry configuration
   file**, not a disconnected per-user override.
2. The resource discovery and planning section is administrator-only.
3. The save / reset / import path is conflict-safe: it never writes an
   untouched default or a derived path, it refuses a stale file, and it only
   writes after an explicit typed confirmation.

Nothing is rendered, no cluster is contacted and every file written lives in
``tmp_path``.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

SOURCE = REPO_ROOT / "neuconn_app" / "pages_settings" / "settings_page.py"

#: A sparse project document: templates, ``~`` and keys Settings never edits.
SPARSE_RAW = """\
project_root: "~/proj"
project:
  name: "Original"
paths:
  bids_dir: "${project_root}/bids"
unrelated:
  keep: true
"""


def _load_settings_page():
    spec = importlib.util.spec_from_file_location("settings_page_under_test", SOURCE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["settings_page_under_test"] = module
    spec.loader.exec_module(module)
    return module


class _StubProject:
    def __init__(self, config_path):
        self.config_path = config_path


class _SessionState(dict):
    """Minimal stand-in for Streamlit's attribute-accessible session state."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - mirrors Streamlit
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class _StubStreamlit:
    def __init__(self, session_state):
        self.session_state = _SessionState(session_state)
        self.messages = []
        self.reruns = 0

    def _record(self, kind, text):
        self.messages.append((kind, str(text)))

    def error(self, text):
        self._record("error", text)

    def info(self, text):
        self._record("info", text)

    def success(self, text):
        self._record("success", text)

    def warning(self, text):
        self._record("warning", text)

    def rerun(self):
        self.reruns += 1

    def kinds(self):
        return [kind for kind, _ in self.messages]

    def text(self):
        return " | ".join(text for _, text in self.messages)


def _session(module, monkeypatch, state=None):
    stub = _StubStreamlit(state if state is not None else {})
    monkeypatch.setattr(module, "st", stub)
    return stub


def _project_config(tmp_path: Path, text: str = SPARSE_RAW) -> Path:
    target = tmp_path / "project.yaml"
    target.write_text(text, encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Persistence target
# ---------------------------------------------------------------------------


def test_active_config_path_comes_from_the_active_project(monkeypatch):
    module = _load_settings_page()
    target = REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"
    monkeypatch.setattr(
        module, "st", _StubStreamlit({"active_project_obj": _StubProject(target)})
    )
    assert module._active_config_path() == target


def test_active_config_path_is_none_without_an_active_project(monkeypatch):
    module = _load_settings_page()
    monkeypatch.setattr(module, "st", _StubStreamlit({}))
    assert module._active_config_path() is None


def test_active_config_path_accepts_a_string_path(monkeypatch):
    module = _load_settings_page()
    monkeypatch.setattr(
        module, "st", _StubStreamlit({"active_project_obj": _StubProject("/tmp/x.yaml")})
    )
    assert module._active_config_path() == Path("/tmp/x.yaml")


def test_settings_no_longer_targets_a_disconnected_user_file():
    text = SOURCE.read_text(encoding="utf-8")
    assert "neuconn_projects" not in text
    assert "Path.home()" not in text


def test_render_resolves_the_config_path_from_the_active_project():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    render = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render"
    )
    calls = [
        node
        for node in ast.walk(render)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_active_config_path"
    ]
    assert calls, "render() must resolve its config path from the active project"


def test_save_writes_the_resolved_active_path():
    """Save must route through the conflict-safe helpers on the active path."""

    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    render = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render"
    )
    saves = [
        node
        for node in ast.walk(render)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_save_configuration"
    ]
    assert saves, "render() must still save the configuration"
    for call in saves:
        assert len(call.args) == 1
        assert isinstance(call.args[0], ast.Name)
        assert call.args[0].id == "config_path"

    saver = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_save_configuration"
    )
    writers = {
        node.func.id
        for node in ast.walk(saver)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "patch_config" in writers, writers
    assert "replace_config" not in writers, writers

    for node in ast.walk(saver):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"patch_config", "replace_config"}
        ):
            continue
        first = node.args[0]
        assert isinstance(first, ast.Call) and isinstance(first.func, ast.Name)
        assert first.func.id == "str"
        inner = first.args[0]
        assert isinstance(inner, ast.Name) and inner.id == "config_path"


def test_save_never_uses_the_unsecured_generic_writer():
    """No production Settings path may call the legacy unlocked save_config."""

    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    offenders = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "save_config"
    ]
    assert not offenders, offenders


def test_save_passes_the_loaded_hash_and_a_bounded_timeout():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    saver = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_save_configuration"
    )
    text = ast.unparse(saver)
    assert "expected" in text
    assert "SETTINGS_LOCK_TIMEOUT" in text
    assert "settings_sha256" in text


# ---------------------------------------------------------------------------
# Administrator gate
# ---------------------------------------------------------------------------


def test_resource_section_is_administrator_gated():
    text = SOURCE.read_text(encoding="utf-8")
    assert "def render_resource_settings" in text
    assert "from utils.auth import current_user, is_admin" in text
    assert "if not is_admin(current_user()):" in text


def test_resource_section_gates_before_any_query():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render_resource_settings"
    )
    guard_index = None
    discovery_index = None
    for index, stmt in enumerate(fn.body):
        for inner in ast.walk(stmt):
            if (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "is_admin"
            ):
                guard_index = index if guard_index is None else guard_index
            if (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "discover_partitions"
            ):
                discovery_index = index if discovery_index is None else discovery_index
    assert guard_index is not None
    assert discovery_index is not None
    assert guard_index < discovery_index


def test_discovery_only_runs_from_an_explicit_button():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render_resource_settings"
    )
    discovery_calls = [
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "discover_partitions"
    ]
    assert len(discovery_calls) == 1
    # It must sit inside an ``if st.button(...)`` block, never at render time.
    guarded = False
    for node in ast.walk(fn):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Call):
            func = node.test.func
            if isinstance(func, ast.Attribute) and func.attr == "button":
                for inner in ast.walk(node):
                    if inner is discovery_calls[0]:
                        guarded = True
    assert guarded, "discovery must be behind an explicit button"


def test_every_new_control_carries_canonical_help():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render_resource_settings"
    )
    widgets = {
        "button",
        "form_submit_button",
        "multiselect",
        "selectbox",
        "checkbox",
    }
    problems = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in widgets):
            continue
        help_kw = next((kw for kw in node.keywords if kw.arg == "help"), None)
        if help_kw is None:
            problems.append(f"{func.attr} without help=")
            continue
        value = help_kw.value
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "resolve_tooltip"
            and value.args
            and isinstance(value.args[0], ast.Constant)
        ):
            problems.append(f"{func.attr} with non-canonical help=")
    assert not problems, problems


def test_new_apply_control_uses_the_section_apply_key():
    text = SOURCE.read_text(encoding="utf-8")
    assert (
        'st.form_submit_button("Apply Resource Settings", '
        'help=ui_help.resolve_tooltip("admin.apply_section_settings"))' in text
    )
    assert 'st.caption(ui_help.inline_guidance("admin.apply_section_settings"))' in text


def test_query_control_uses_the_canonical_partition_key():
    text = SOURCE.read_text(encoding="utf-8")
    assert '"side_effect.query_remote_partitions"' in text


def test_apply_does_not_write_to_disk_directly():
    """The section only edits the session config; Save Configuration persists."""

    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render_resource_settings"
    )
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "save_config"


# ---------------------------------------------------------------------------
# Session state and the conflict-safe save path
# ---------------------------------------------------------------------------


def test_initialisation_stores_raw_mapping_hash_and_hydrated_baseline(
    tmp_path, monkeypatch
):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)

    module._init_settings_state(target)

    state = stub.session_state
    assert state["settings_config_path"] == str(target)
    assert state["settings_sha256"] and len(state["settings_sha256"]) == 64
    assert state["settings_raw"]["project_root"] == "~/proj"
    assert state["settings_raw"]["paths"]["bids_dir"] == "${project_root}/bids"
    # The editing copy and the baseline are independent objects.
    assert state["settings_config"] is not state["settings_baseline"]
    assert state["settings_config"] == state["settings_baseline"]
    assert state["settings_imported"] is False
    assert state["settings_conflict"] is False


def test_a_save_without_changes_writes_nothing(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]
    assert "info" in stub.kinds()


def test_a_save_writes_only_the_edited_allowlisted_leaf(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    stub.session_state["settings_config"]["project"]["name"] = "Renamed"
    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written == {
        "project_root": "~/proj",
        "project": {"name": "Renamed"},
        "paths": {"bids_dir": "${project_root}/bids"},
        "unrelated": {"keep": True},
    }
    assert "success" in stub.kinds()
    # Both the Settings copy and the application session config come from the
    # reloaded file, and the stored hash advanced.
    assert stub.session_state["settings_config"]["project"]["name"] == "Renamed"
    assert stub.session_state["config"]["project"]["name"] == "Renamed"
    assert len(stub.session_state["settings_sha256"]) == 64
    assert stub.session_state["settings_baseline"]["project"]["name"] == "Renamed"


def test_a_save_against_a_changed_file_keeps_disk_and_offers_reload(
    tmp_path, monkeypatch
):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    stub.session_state["settings_config"]["project"]["name"] = "Renamed"
    target.write_text(SPARSE_RAW + 'external: "edited elsewhere"\n', encoding="utf-8")
    externally_written = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == externally_written
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]
    assert stub.session_state["settings_conflict"] is True
    assert "error" in stub.kinds()
    # The in-memory edit is retained so the administrator can still save it
    # after an explicit reload.
    assert stub.session_state["settings_config"]["project"]["name"] == "Renamed"


def test_reload_replaces_the_session_copy_with_the_file(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    stub.session_state["settings_config"]["project"]["name"] = "Unsaved"
    stub.session_state["settings_conflict"] = True

    module._init_settings_state(target)

    assert stub.session_state["settings_config"]["project"]["name"] == "Original"
    assert stub.session_state["settings_conflict"] is False


def test_reset_requires_the_typed_word_and_writes_nothing(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    default_path = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._reset_to_defaults(target, default_path, "")
    assert "error" in stub.kinds()
    assert stub.reruns == 0

    module._reset_to_defaults(target, default_path, "reset")
    assert "error" in stub.kinds()
    assert stub.reruns == 0

    module._reset_to_defaults(target, default_path, "RESET")

    assert stub.reruns == 1
    assert target.read_bytes() == before
    # Editable values return to the shipped defaults...
    assert (
        stub.session_state["settings_config"]["group_analysis"]["permutations"]
        == 5000
    )
    # ...but the active project keeps its root path and its identity.
    assert stub.session_state["settings_config"]["project"]["name"] == "Original"
    assert (
        stub.session_state["settings_config"]["project_root"]
        == stub.session_state["settings_baseline"]["project_root"]
    )
    assert stub.session_state["settings_baseline"]["project"]["name"] == "Original"
    assert stub.session_state["settings_imported"] is False
    # Widget values must be re-initialised on the next render.
    assert stub.session_state["settings_widget_state_dirty"] is True
    assert stub.session_state["settings_explicit_bind_mounts"] is None


def test_reset_then_save_never_repoints_the_active_project(tmp_path, monkeypatch):
    """Reset + Save must leave raw, hydrated paths and identity on this project."""

    module = _load_settings_page()
    # A project that differs from the shipped defaults in editable values, so
    # Reset really does produce a diff that Save then writes.
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "hpc:\n"
        + '  host: "project-host"\n'
        + "group_analysis:\n"
        + "  permutations: 1234\n",
    )
    default_path = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    active_root = stub.session_state["settings_baseline"]["project_root"]
    active_bids = stub.session_state["settings_baseline"]["paths"]["bids_dir"]

    module._reset_to_defaults(target, default_path, "RESET")
    module._save_configuration(target)

    assert "success" in stub.kinds(), stub.text()
    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    # Editable values were reset...
    assert written["hpc"]["host"] == "your-hpc-cluster.edu"
    assert written["group_analysis"]["permutations"] == 5000
    # ...and the active project was not repointed or renamed.
    assert written["project_root"] == "~/proj"
    assert written["project"] == {"name": "Original"}
    assert written["paths"]["bids_dir"] == "${project_root}/bids"

    from utils.config import load_config_document

    document = load_config_document(target)
    assert document.hydrated["project_root"] == active_root
    assert document.hydrated["paths"]["bids_dir"] == active_bids
    assert document.hydrated["project"]["name"] == "Original"
    assert stub.session_state["settings_config"]["project_root"] == active_root


def test_reset_discloses_that_identity_is_retained():
    text = SOURCE.read_text(encoding="utf-8")
    assert "keeps this project's root path" in text
    assert "project name and" in text


def test_reset_and_import_invalidate_keyed_widget_state(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    default_path = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    stub.session_state["remote_base"] = "stale"
    stub.session_state["settings_xcpd_fc_fd"] = 0.9
    stub.session_state["profile_name_strict"] = "stale"
    stub.session_state["settings_reset_confirmation"] = "RESET"
    stub.session_state["settings_import_confirmation"] = "IMPORT"
    stub.session_state["settings_import_uploader"] = "stale-upload"
    stub.session_state["settings_discovered_partitions"] = [{"name": "keep"}]
    stub.session_state["xcpd_selected_subjects"] = ["sub-001"]

    module._reset_to_defaults(target, default_path, "RESET")
    module._clear_settings_widget_state()

    for stale in (
        "remote_base",
        "settings_xcpd_fc_fd",
        "profile_name_strict",
        "settings_reset_confirmation",
        "settings_import_confirmation",
        "settings_import_uploader",
    ):
        assert stale not in stub.session_state, stale
    # The read-only discovery cache is not a widget value and must survive.
    assert stub.session_state["settings_discovered_partitions"] == [{"name": "keep"}]
    # Another page's xcpd_* key must survive too.
    assert stub.session_state["xcpd_selected_subjects"] == ["sub-001"]


def test_import_then_widget_edit_is_written_once(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    uploaded = {
        "project": {"name": "Uploaded"},
        "project_root": "~/uploaded",
        "hpc": {"host": "imported-host", "user": "imported-user"},
    }

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    # The on-disk file stays the baseline; the upload only stages a candidate.
    assert stub.session_state["settings_baseline"]["hpc"]["host"] == (
        "your-hpc-cluster.edu"
    )

    stub.session_state["settings_config"]["hpc"]["host"] = "edited-host"
    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written == {
        "project_root": "~/proj",
        "project": {"name": "Original"},
        "paths": {"bids_dir": "${project_root}/bids"},
        "unrelated": {"keep": True},
        "hpc": {"host": "edited-host", "user": "imported-user"},
    }
    # Exactly one backup: the staged candidate and the edit are written once.
    assert len([p for p in tmp_path.iterdir() if p.name.endswith(".bak")]) == 1
    assert stub.session_state["settings_imported"] is False


def test_a_default_derived_qc_profile_delete_is_refused(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    refusal = module._qc_profile_delete_refusal("strict")

    assert refusal and "shipped defaults" in refusal
    assert stub.kinds() == []


def test_a_raw_stored_qc_profile_delete_is_allowed(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "group_analysis:\n"
        + "  qc_profiles:\n"
        + "    project_only:\n"
        + '      name: "Project only"\n',
    )
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    assert module._qc_profile_delete_refusal("project_only") is None


def test_a_profile_defined_by_both_file_and_defaults_is_refused(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "group_analysis:\n"
        + "  qc_profiles:\n"
        + "    strict:\n"
        + '      name: "Project strict"\n',
    )
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    refusal = module._qc_profile_delete_refusal("strict")

    assert refusal and "shipped defaults" in refusal


def test_a_session_only_profile_delete_is_allowed(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    assert module._qc_profile_delete_refusal("added_in_session") is None


def test_a_raw_stored_profile_delete_persists_after_reload(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "group_analysis:\n"
        + "  qc_profiles:\n"
        + "    project_only:\n"
        + '      name: "Project only"\n',
    )
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    assert (
        "project_only"
        in stub.session_state["settings_config"]["group_analysis"]["qc_profiles"]
    )

    del stub.session_state["settings_config"]["group_analysis"]["qc_profiles"][
        "project_only"
    ]
    module._save_configuration(target)

    from utils.config import load_config_document

    reloaded = load_config_document(target)
    assert (
        "project_only"
        not in reloaded.raw.get("group_analysis", {}).get("qc_profiles", {})
    )
    assert (
        "project_only"
        not in reloaded.hydrated["group_analysis"]["qc_profiles"]
    )


def test_an_explicit_bind_mount_edit_is_written_without_generated_mounts(
    tmp_path, monkeypatch
):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    current = stub.session_state["settings_config"]
    displayed = list(current["software"]["singularity_bind_mounts"])
    stub.session_state["settings_explicit_bind_mounts"] = displayed + ["/data/extra"]

    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["software"]["singularity_bind_mounts"] == ["/data/extra"]
    assert stub.session_state["settings_explicit_bind_mounts"] is None


def test_the_reload_control_says_it_discards_held_edits():
    text = SOURCE.read_text(encoding="utf-8")
    assert "Reload from disk and discard my unsaved edits" in text


# ---------------------------------------------------------------------------
# Import -> Reset -> Save must diff against the file on disk
# ---------------------------------------------------------------------------


def test_reset_after_an_import_diffs_against_the_file_on_disk(tmp_path, monkeypatch):
    module = _load_settings_page()
    default_path = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "hpc:\n"
        + '  host: "disk-host"\n'
        + "group_analysis:\n"
        + "  permutations: 1111\n",
    )
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    uploaded = {
        "project": {"name": "Uploaded"},
        "project_root": "~/uploaded",
        "hpc": {"host": "uploaded-host"},
        "group_analysis": {"permutations": 2222},
    }

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    # An import never becomes the baseline: the file on disk stays the baseline.
    assert stub.session_state["settings_imported"] is True
    assert stub.session_state["settings_baseline"]["hpc"]["host"] == "disk-host"

    module._reset_to_defaults(target, default_path, "RESET")

    # The import is discarded and the baseline is still the file on disk.
    assert stub.session_state["settings_imported"] is False
    assert stub.session_state["settings_baseline"]["hpc"]["host"] == "disk-host"
    assert stub.session_state["settings_baseline"]["group_analysis"][
        "permutations"
    ] == 1111
    assert stub.session_state["settings_raw"]["hpc"]["host"] == "disk-host"

    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    # Defaults, not the imported values and not a diff against the import.
    assert written["hpc"]["host"] == "your-hpc-cluster.edu"
    assert written["group_analysis"]["permutations"] == 5000
    # The active project identity and unrelated keys survive.
    assert written["project_root"] == "~/proj"
    assert written["project"] == {"name": "Original"}
    assert written["unrelated"] == {"keep": True}


# ---------------------------------------------------------------------------
# Widget clearing must not reach other pages' keys
# ---------------------------------------------------------------------------


def test_clearing_widget_state_spares_foreign_xcpd_keys(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    stub.session_state["settings_xcpd_fc_fd"] = 0.9
    stub.session_state["xcpd_selected_subjects"] = ["sub-001"]
    stub.session_state["xcpd_partition"] = "shared_cpu"
    stub.session_state["xcpd_available_partitions"] = ["shared_cpu"]
    stub.session_state["xcpd_fc_run_atlases"] = ["Tian"]

    module._clear_settings_widget_state()

    assert "settings_xcpd_fc_fd" not in stub.session_state
    for foreign in (
        "xcpd_selected_subjects",
        "xcpd_partition",
        "xcpd_available_partitions",
        "xcpd_fc_run_atlases",
    ):
        assert foreign in stub.session_state, foreign
    assert stub.session_state["xcpd_selected_subjects"] == ["sub-001"]


def test_settings_xcpd_widget_keys_are_namespaced():
    text = SOURCE.read_text(encoding="utf-8")
    assert 'key=f"settings_xcpd_{pipeline_name}_fd"' in text
    assert 'key=f"xcpd_{pipeline_name}_fd"' not in text


# ---------------------------------------------------------------------------
# Explicit bind-mount edit in the same session as a project-root edit
# ---------------------------------------------------------------------------


def test_explicit_bind_mounts_are_stripped_against_both_roots(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    baseline = stub.session_state["settings_baseline"]
    baseline_mounts = list(baseline["software"]["singularity_bind_mounts"])

    # Edit the project root in the same session, then submit the bind-mount
    # list that was displayed for the previous root plus a user entry.
    current = stub.session_state["settings_config"]
    current["project_root"] = "/tmp/opencode/root-b"
    current.update(
        __import__("utils.config", fromlist=["project_config"]).project_config
        .ensure_project_defaults(current)
    )
    stub.session_state["settings_explicit_bind_mounts"] = baseline_mounts + [
        "/data/extra"
    ]

    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["software"]["singularity_bind_mounts"] == ["/data/extra"]

    from utils.config import load_config_document

    reloaded = load_config_document(target)
    mounts = reloaded.hydrated["software"]["singularity_bind_mounts"]
    assert "/data/extra" in mounts
    # No path generated for the previous root survives.
    assert not [
        entry
        for entry in mounts
        if entry.startswith(baseline["project_root"]) and entry != "/data/extra"
    ], mounts


def test_import_requires_the_typed_word_and_a_mapping(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._apply_uploaded_configuration(target, {"project": {"name": "Up"}}, "")
    assert "error" in stub.kinds()
    assert stub.reruns == 0

    module._apply_uploaded_configuration(target, ["not", "a", "mapping"], "IMPORT")
    assert "error" in stub.kinds()
    assert stub.reruns == 0

    module._apply_uploaded_configuration(target, {"paths": "broken"}, "IMPORT")
    assert "error" in stub.kinds()
    assert stub.reruns == 0

    assert target.read_bytes() == before
    assert stub.session_state["settings_imported"] is False


def test_an_import_is_staged_without_touching_the_file(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    original_baseline = stub.session_state["settings_baseline"]
    original_sha = stub.session_state["settings_sha256"]
    uploaded = {"project": {"name": "Uploaded"}, "project_root": "~/uploaded"}

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")

    assert stub.reruns == 1
    assert target.read_bytes() == before
    assert stub.session_state["settings_imported"] is True
    # The on-disk baseline and hash are untouched: Save still patches the file.
    assert stub.session_state["settings_baseline"] == original_baseline
    assert stub.session_state["settings_sha256"] == original_sha
    # Identity comes from the active project, never from the upload.
    assert stub.session_state["settings_config"]["project"]["name"] == "Original"
    assert (
        stub.session_state["settings_config"]["project_root"]
        == original_baseline["project_root"]
    )


def test_an_import_save_never_persists_foreign_identity_or_unlisted_keys(
    tmp_path, monkeypatch
):
    """The auditor case: a foreign upload must not repoint or extend the file."""

    module = _load_settings_page()
    target = _project_config(
        tmp_path,
        SPARSE_RAW
        + "hpc:\n"
        + '  host: "disk-host"\n'
        + "subject_exclusion:\n"
        + "  mean_fd_threshold: 0.4\n",
    )
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    uploaded = {
        "project_root": "/somewhere/else",
        "project": {"name": "Foreign project", "description": "Foreign"},
        "hpc": {"host": "imported-host"},
        "subject_exclusion": {"mean_fd_threshold": 0.9, "min_scan_time": 1},
        "arbitrary_key": {"nested": "must not persist"},
        "pipeline": {"steps": ["hijacked"]},
    }

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    module._save_configuration(target)

    assert "success" in stub.kinds(), stub.text()
    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    # Identity stays the active project.
    assert written["project_root"] == "~/proj"
    assert written["project"] == {"name": "Original"}
    # The allowlisted value from the upload is applied...
    assert written["hpc"]["host"] == "imported-host"
    # ...and nothing else from the upload is stored.
    assert written["subject_exclusion"] == {"mean_fd_threshold": 0.4}
    assert "arbitrary_key" not in written
    assert "pipeline" not in written
    assert written["unrelated"] == {"keep": True}
    assert written["paths"]["bids_dir"] == "${project_root}/bids"


def test_an_import_save_includes_later_widget_edits(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    uploaded = {"hpc": {"host": "imported-host"}}

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    stub.session_state["settings_config"]["hpc"]["user"] = "edited-user"
    module._save_configuration(target)

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["hpc"] == {"host": "imported-host", "user": "edited-user"}
    assert len([p for p in tmp_path.iterdir() if p.name.endswith(".bak")]) == 1


def test_an_import_that_changes_nothing_editable_writes_nothing(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    # Only unlisted keys and identity: nothing this page can write.
    uploaded = {
        "project_root": "/somewhere/else",
        "project": {"name": "Foreign"},
        "subject_exclusion": {"mean_fd_threshold": 0.9},
        "arbitrary_key": 1,
    }

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    module._save_configuration(target)

    assert target.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]
    assert "info" in stub.kinds()


def test_an_import_save_refuses_a_conflicting_external_edit(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")
    target.write_text(SPARSE_RAW + 'external: "edited elsewhere"\n', encoding="utf-8")
    externally_written = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == externally_written
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]
    assert stub.session_state["settings_conflict"] is True
    assert "error" in stub.kinds()


def test_the_settings_page_has_no_whole_document_replace_path():
    text = SOURCE.read_text(encoding="utf-8")
    assert "replace_config" not in text
    assert "apply_config_updates" not in text


def test_reset_and_import_refuse_a_changed_file(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    default_path = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    target.write_text(SPARSE_RAW + 'external: "edited elsewhere"\n', encoding="utf-8")

    module._reset_to_defaults(target, default_path, "RESET")
    module._apply_uploaded_configuration(target, {"project": {}}, "IMPORT")

    assert stub.reruns == 0
    assert stub.session_state["settings_conflict"] is True
    assert stub.session_state["settings_imported"] is False
