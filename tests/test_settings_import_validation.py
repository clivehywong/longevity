"""Focused regressions for the Settings import staging guards (FIX-IMPORT).

Three properties are proven here, each of which was an audited residual:

1. A malformed, non-mapping section in an upload is refused **during staging**
   with a bounded, actionable error, so it can never reach the allowlisted
   diff and make Save delete that section's explicit values.
2. A cyclic alias (or an alias bomb / an over-deep document) is refused with a
   bounded, user-facing error instead of an uncaught ``RecursionError`` or a
   hang. Nothing is written before a confirmed Save.
3. ``settings_imported`` is actually read: a visible staged-import indicator
   exists, and it is cleared on Save, on a Save with nothing to write, on Reset
   to Defaults and on an explicit reload from disk.

The allowlist-only patch, the active project identity, the typed confirmation,
the typed in-memory hydration and the conflict-safe Save against the original
on-disk document are re-asserted here so this file stands on its own.

Nothing is rendered, no cluster is contacted, no real project data is read and
every file written lives in ``tmp_path``.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.config import (  # noqa: E402
    ConfigFormatError,
    ConfigStructureError,
    MAX_CONFIG_DEPTH,
    MAX_CONFIG_NODES,
    assert_document_structure,
    hydrate_config,
    load_config_document,
    validate_section_mappings,
)

SOURCE = REPO_ROOT / "neuconn_app" / "pages_settings" / "settings_page.py"
DEFAULT_CONFIG = REPO_ROOT / "neuconn_app" / "config" / "default_config.yaml"

#: A sparse project document carrying explicit values in sections Settings
#: edits. The explicit values are what a malformed upload must never erase.
SPARSE_RAW = """\
project_root: "~/proj"
project:
  name: "Original"
paths:
  bids_dir: "${project_root}/bids"
hpc:
  host: "disk-host"
  user: "disk-user"
  slurm:
    partition: "disk-partition"
group_analysis:
  statistical_model: "disk-model"
  permutations: 1111
connectivity:
  local_measures:
    tr: 0.8
unrelated:
  keep: true
"""


#: The same document without the extra explicit sections, so an upload that
#: only carries identity and unlisted keys really is a no-op for Save.
MINIMAL_RAW = """\
project_root: "~/proj"
project:
  name: "Original"
paths:
  bids_dir: "${project_root}/bids"
unrelated:
  keep: true
"""


def _load_settings_page():
    spec = importlib.util.spec_from_file_location("settings_page_import_test", SOURCE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["settings_page_import_test"] = module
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


def _leftovers(directory: Path) -> list[Path]:
    return sorted(
        p
        for p in directory.iterdir()
        if p.name.endswith(".bak") or p.name.endswith(".tmp")
    )


def _cyclic_document():
    """A real YAML anchor cycle, exactly as ``yaml.safe_load`` builds it."""

    document = yaml.safe_load("section: &loop\n  child: *loop\n")
    assert document["section"]["child"] is document["section"]
    return document


# ---------------------------------------------------------------------------
# Structural guard: cycles, depth and size
# ---------------------------------------------------------------------------


def test_a_cyclic_alias_is_refused_instead_of_recursing():
    document = _cyclic_document()

    with pytest.raises(ConfigStructureError) as excinfo:
        assert_document_structure(document, source="The uploaded configuration")

    message = str(excinfo.value)
    assert "recursive alias" in message
    assert "section.child" in message
    assert "Nothing was applied" in message


def test_hydration_refuses_a_cyclic_alias_instead_of_raising_recursionerror():
    with pytest.raises(ConfigStructureError) as excinfo:
        hydrate_config(_cyclic_document())

    assert not isinstance(excinfo.value, RecursionError)
    assert "recursive alias" in str(excinfo.value)


def test_a_shared_but_acyclic_alias_is_still_accepted():
    shared = {"value": 1}
    document = {"first": shared, "second": shared}

    assert_document_structure(document)


def test_an_over_deep_document_is_refused():
    node: object = "leaf"
    for _ in range(MAX_CONFIG_DEPTH + 8):
        node = {"child": node}

    with pytest.raises(ConfigStructureError) as excinfo:
        assert_document_structure(node)

    assert "nests deeper than" in str(excinfo.value)


def test_an_alias_bomb_is_refused_within_a_bounded_number_of_visits():
    node: object = {"leaf": 1}
    for _ in range(20):  # 2**20 expansion paths, only 20 unique nodes
        node = {"a": node, "b": node}

    with pytest.raises(ConfigStructureError) as excinfo:
        assert_document_structure(node)

    assert str(MAX_CONFIG_NODES) in str(excinfo.value)


def test_a_non_mapping_document_is_refused():
    with pytest.raises(ConfigStructureError):
        assert_document_structure(["not", "a", "mapping"])


def test_the_shipped_defaults_and_a_real_project_document_pass_the_guard():
    assert_document_structure(yaml.safe_load(DEFAULT_CONFIG.read_text()))
    assert_document_structure(yaml.safe_load(SPARSE_RAW))
    # The guard must not disturb the ordinary hydration path.
    assert hydrate_config(yaml.safe_load(SPARSE_RAW))["project"]["name"] == "Original"


# ---------------------------------------------------------------------------
# Section-shape guard
# ---------------------------------------------------------------------------


def test_a_non_mapping_section_is_refused_and_named():
    reference = {"hpc": {"host": "x", "slurm": {"partition": "p"}}}

    with pytest.raises(ConfigFormatError) as excinfo:
        validate_section_mappings({"hpc": "broken"}, reference)

    message = str(excinfo.value)
    assert "must be a mapping" in message
    assert "hpc (str)" in message
    assert "Nothing was applied" in message


def test_a_nested_non_mapping_section_is_refused_and_named():
    reference = {"hpc": {"slurm": {"partition": "p"}}}

    with pytest.raises(ConfigFormatError) as excinfo:
        validate_section_mappings({"hpc": {"slurm": ["a"]}}, reference)

    assert "hpc.slurm (list)" in str(excinfo.value)


def test_a_null_section_is_refused_and_described_as_empty():
    with pytest.raises(ConfigFormatError) as excinfo:
        validate_section_mappings({"hpc": None}, {"hpc": {"host": "x"}})

    assert "hpc (empty (null))" in str(excinfo.value)


def test_an_absent_section_and_a_foreign_key_are_both_accepted():
    reference = {"hpc": {"host": "x"}}

    # Omitted entirely: the reference values are kept.
    validate_section_mappings({}, reference)
    validate_section_mappings({"paths": "unrelated-to-hpc"}, reference)
    # A foreign key the reference does not have is never inspected.
    validate_section_mappings({"arbitrary_key": 1}, reference)


def test_the_section_message_is_bounded():
    reference = {name: {"leaf": 1} for name in ("a", "b", "c", "d", "e", "f", "g", "h")}
    candidate = {name: "broken" for name in reference}

    with pytest.raises(ConfigFormatError) as excinfo:
        validate_section_mappings(candidate, reference)

    message = str(excinfo.value)
    assert "8 section(s)" in message
    assert "and 3 more" in message
    # Bounded: only the first five offenders are spelled out.
    assert sum(f"{name} (str)" in message for name in reference) == 5
    assert len(message) < 400


# ---------------------------------------------------------------------------
# Staging refuses a malformed section
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "uploaded",
    [
        {"group_analysis": "broken"},
        {"group_analysis": ["broken"]},
        {"hpc": None},
        {"connectivity": ["a"]},
        {"hpc": {"slurm": "broken"}},
        {"group_analysis": {"qc_profiles": "broken"}},
    ],
)
def test_a_malformed_section_is_refused_during_staging(tmp_path, monkeypatch, uploaded):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    baseline = copy.deepcopy(stub.session_state["settings_baseline"])

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")

    assert stub.kinds() == ["error"], stub.text()
    assert "must be a mapping" in stub.text()
    assert stub.reruns == 0
    # Nothing was staged, nothing was written and no backup was created.
    assert stub.session_state["settings_imported"] is False
    assert stub.session_state["settings_config"] == baseline
    assert stub.session_state["settings_baseline"] == baseline
    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []


def test_a_refused_malformed_upload_never_erases_explicit_section_values(
    tmp_path, monkeypatch
):
    """The audited residual: staging passed, then Save deleted the section."""

    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._apply_uploaded_configuration(target, {"group_analysis": "broken"}, "IMPORT")
    module._save_configuration(target)

    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []
    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert written["group_analysis"] == {
        "statistical_model": "disk-model",
        "permutations": 1111,
    }
    assert written["hpc"] == {
        "host": "disk-host",
        "user": "disk-user",
        "slurm": {"partition": "disk-partition"},
    }
    assert written["connectivity"] == {"local_measures": {"tr": 0.8}}


def test_a_malformed_upload_still_requires_the_typed_word(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._apply_uploaded_configuration(target, {"hpc": "broken"}, "")

    assert stub.kinds() == ["error"]
    assert stub.reruns == 0
    assert stub.session_state["settings_imported"] is False


def test_a_foreign_non_mapping_key_is_not_a_reason_to_refuse(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._apply_uploaded_configuration(
        target, {"arbitrary_key": 1, "hpc": {"host": "imported-host"}}, "IMPORT"
    )

    assert stub.reruns == 1
    assert stub.session_state["settings_imported"] is True
    assert stub.session_state["settings_config"]["hpc"]["host"] == "imported-host"


# ---------------------------------------------------------------------------
# Staging refuses a cyclic alias without an uncaught RecursionError
# ---------------------------------------------------------------------------


def test_a_cyclic_upload_is_refused_without_writing_anything(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    baseline = copy.deepcopy(stub.session_state["settings_baseline"])

    module._apply_uploaded_configuration(target, _cyclic_document(), "IMPORT")

    assert stub.kinds() == ["error"], stub.text()
    assert "recursive alias" in stub.text()
    assert "Nothing was applied" in stub.text()
    assert stub.reruns == 0
    assert stub.session_state["settings_imported"] is False
    assert stub.session_state["settings_config"] == baseline
    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []


def test_a_cyclic_upload_is_refused_before_any_save_is_possible(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._apply_uploaded_configuration(target, _cyclic_document(), "IMPORT")
    module._save_configuration(target)

    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []


def test_the_page_never_lets_a_recursion_error_escape_staging():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_apply_uploaded_configuration"
    )
    handled = {
        exc.id
        for node in ast.walk(fn)
        if isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Tuple)
        for exc in node.type.elts
        if isinstance(exc, ast.Name)
    }
    assert "RecursionError" in handled, handled
    assert "ConfigError" in handled, handled
    # The structural guard is called before anything is hydrated.
    called = {
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "assert_document_structure" in called, called
    assert "validate_section_mappings" in called, called


# ---------------------------------------------------------------------------
# Visible staged-import indicator
# ---------------------------------------------------------------------------


def test_no_notice_without_a_staged_upload(tmp_path, monkeypatch):
    module = _load_settings_page()
    stub = _session(module, monkeypatch)

    assert module._staged_import_notice() == ""

    stub.session_state["settings_imported"] = False
    assert module._staged_import_notice() == ""


def test_a_staged_upload_produces_a_visible_notice(tmp_path, monkeypatch):
    module = _load_settings_page()
    stub = _session(module, monkeypatch)

    stub.session_state["settings_imported"] = True
    notice = module._staged_import_notice()

    assert notice
    assert "staged" in notice
    assert "has not been saved" in notice
    # The notice is truthful about what Save will write.
    assert "only the values this page can edit" in notice


def test_render_shows_the_staged_notice_and_still_saves():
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
        and node.func.id == "_staged_import_notice"
    ]
    assert len(calls) == 1, "render() must read the staged-import state exactly once"

    saves = [
        node
        for node in ast.walk(render)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_save_configuration"
    ]
    assert saves, "render() must still save the configuration"
    # The notice must be resolved AFTER the save, otherwise a successful Save
    # would leave a "has not been saved" banner next to "Configuration saved".
    assert calls[0].lineno > saves[0].lineno, (calls[0].lineno, saves[0].lineno)


def test_the_upload_is_structurally_checked_before_it_is_previewed():
    """A recursive or bomb-shaped upload must never reach the preview dump."""

    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "render_import_export"
    )
    guard_line = None
    preview_line = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "assert_document_structure":
            guard_line = node.lineno if guard_line is None else guard_line
        # The uploaded preview is the only dump that serialises the upload.
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "dump"
            and any(
                isinstance(arg, ast.Name) and arg.id == "uploaded_config"
                for arg in node.args
            )
            and preview_line is None
        ):
            preview_line = node.lineno
    assert guard_line is not None, "the upload must be structurally checked"
    assert preview_line is not None, "the uploaded preview dump must still exist"
    assert guard_line < preview_line, (guard_line, preview_line)

    # A cyclic structure must not reach the preview serialiser at all.
    from utils.config import assert_document_structure as guard

    with pytest.raises(ConfigStructureError):
        guard(_cyclic_document(), source="The uploaded configuration")


def test_the_staged_flag_is_read_and_not_only_written():
    text = SOURCE.read_text(encoding="utf-8")
    reads = [
        line.strip()
        for line in text.splitlines()
        if "settings_imported" in line and "st.session_state.settings_imported =" not in line
    ]
    assert reads, "settings_imported must be read, not only assigned"
    assert any("get(" in line for line in reads), reads


# ---------------------------------------------------------------------------
# Indicator transitions
# ---------------------------------------------------------------------------


def test_import_sets_the_indicator_and_save_clears_it(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")
    assert stub.session_state["settings_imported"] is True
    assert module._staged_import_notice()

    module._save_configuration(target)

    assert "success" in stub.kinds(), stub.text()
    assert stub.session_state["settings_imported"] is False
    assert module._staged_import_notice() == ""
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["hpc"]["host"] == "imported"


def test_a_save_with_nothing_to_write_clears_the_indicator(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path, MINIMAL_RAW)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    # Only identity and unlisted keys: nothing this page can write.
    uploaded = {
        "project_root": "/somewhere/else",
        "project": {"name": "Foreign"},
        "arbitrary_key": 1,
    }

    module._apply_uploaded_configuration(target, uploaded, "IMPORT")
    assert stub.session_state["settings_imported"] is True

    module._save_configuration(target)

    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []
    assert stub.session_state["settings_imported"] is False
    assert module._staged_import_notice() == ""
    assert "no longer marked as staged" in stub.text()


def test_a_plain_no_op_save_reports_no_staged_upload(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._save_configuration(target)

    assert stub.session_state["settings_imported"] is False
    assert "no longer marked as staged" not in stub.text()


def test_reset_clears_the_indicator(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)

    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")
    assert stub.session_state["settings_imported"] is True

    module._reset_to_defaults(target, DEFAULT_CONFIG, "RESET")

    assert stub.session_state["settings_imported"] is False
    assert module._staged_import_notice() == ""


def test_reload_from_disk_clears_the_indicator(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")
    assert stub.session_state["settings_imported"] is True

    module._init_settings_state(target)

    assert stub.session_state["settings_imported"] is False
    assert module._staged_import_notice() == ""


def test_a_conflicting_save_keeps_the_upload_staged(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")
    target.write_text(SPARSE_RAW + 'external: "edited elsewhere"\n', encoding="utf-8")
    externally_written = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == externally_written
    assert stub.session_state["settings_conflict"] is True
    # The edits are still held in this session, so the upload is still staged.
    assert stub.session_state["settings_imported"] is True
    assert module._staged_import_notice()


def test_a_refused_upload_after_a_staged_one_keeps_the_previous_indicator(
    tmp_path, monkeypatch
):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")

    module._apply_uploaded_configuration(target, {"hpc": "broken"}, "IMPORT")

    assert stub.session_state["settings_imported"] is True
    assert stub.session_state["settings_config"]["hpc"]["host"] == "imported"


# ---------------------------------------------------------------------------
# Preserved behaviour: allowlist, identity, no-op and conflict safety
# ---------------------------------------------------------------------------


def test_save_writes_only_allowlisted_values(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    uploaded = {
        "project_root": "/somewhere/else",
        "project": {"name": "Foreign", "description": "Foreign"},
        "hpc": {"host": "imported-host"},
        "subject_exclusion": {"mean_fd_threshold": 0.9},
        "arbitrary_key": {"nested": "must not persist"},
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
    assert "subject_exclusion" not in written
    assert "arbitrary_key" not in written
    assert written["unrelated"] == {"keep": True}
    assert written["paths"]["bids_dir"] == "${project_root}/bids"


def test_the_upload_is_staged_without_touching_the_file(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()
    original_baseline = stub.session_state["settings_baseline"]
    original_sha = stub.session_state["settings_sha256"]

    module._apply_uploaded_configuration(target, {"hpc": {"host": "imported"}}, "IMPORT")

    assert stub.reruns == 1
    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []
    assert stub.session_state["settings_baseline"] == original_baseline
    assert stub.session_state["settings_sha256"] == original_sha


def test_a_save_without_changes_writes_nothing(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    before = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == before
    assert _leftovers(tmp_path) == []
    assert "info" in stub.kinds()


def test_a_save_against_a_changed_file_writes_nothing(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    stub.session_state["settings_config"]["project"]["name"] = "Renamed"
    target.write_text(SPARSE_RAW + 'external: "edited elsewhere"\n', encoding="utf-8")
    externally_written = target.read_bytes()

    module._save_configuration(target)

    assert target.read_bytes() == externally_written
    assert _leftovers(tmp_path) == []
    assert stub.session_state["settings_conflict"] is True
    assert "error" in stub.kinds()
    assert stub.session_state["settings_config"]["project"]["name"] == "Renamed"


def test_there_is_still_no_whole_document_replace_path():
    text = SOURCE.read_text(encoding="utf-8")
    assert "replace_config" not in text
    assert "apply_config_updates" not in text

    tree = ast.parse(text)
    offenders = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "save_config"
    ]
    assert not offenders, offenders


def test_a_legitimate_round_trip_of_the_real_project_file_is_accepted(
    tmp_path, monkeypatch
):
    """The shipped project document must still be importable after a save."""

    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    module._save_configuration(target)
    exported = yaml.safe_load(target.read_text(encoding="utf-8"))

    stub.session_state.clear()
    module._init_settings_state(target)
    module._apply_uploaded_configuration(target, exported, "IMPORT")

    assert stub.reruns == 1, stub.text()
    assert stub.session_state["settings_imported"] is True
    # The active project identity still wins over the exported document.
    assert stub.session_state["settings_config"]["project"]["name"] == "Original"


def test_the_shipped_default_document_is_importable(tmp_path, monkeypatch):
    module = _load_settings_page()
    target = _project_config(tmp_path)
    stub = _session(module, monkeypatch)
    module._init_settings_state(target)
    defaults = yaml.safe_load(DEFAULT_CONFIG.read_text(encoding="utf-8"))

    module._apply_uploaded_configuration(target, defaults, "IMPORT")

    assert stub.reruns == 1, stub.text()
    assert stub.session_state["settings_imported"] is True
    assert stub.session_state["settings_config"]["project"]["name"] == "Original"


def test_the_real_project_configuration_document_still_loads():
    """The guard must not disturb the configuration the app actually uses."""

    document = load_config_document(
        REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"
    )
    assert document.hydrated["project"]["name"]
    assert document.sha256 and len(document.sha256) == 64
