"""Focused behaviour tests for the XCP-D page helpers and the sidebar gate.

These exercise the real page module and the real ``app.py`` function against a
stub Streamlit, so the assertions are about behaviour rather than source text.
Nothing is rendered, no cluster is contacted and every path lives in
``tmp_path``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import pipeline_state as state_module  # noqa: E402
from utils.config import load_config_document  # noqa: E402
from utils.xcpd_approval import (  # noqa: E402
    APPROVAL_KEY,
    build_approval_record,
    current_fd_gate_payload,
)

PAGE_SOURCE = (
    REPO_ROOT / "neuconn_app" / "pages_fmri" / "preprocessing" / "06_xcpd_pipeline.py"
)
APP_SOURCE = REPO_ROOT / "neuconn_app" / "app.py"

SPARSE_RAW = """\
project_root: "{root}"
project:
  name: "Synthetic"
paths:
  bids_dir: "{root}/bids"
xcpd:
  fc:
    fd_thresh: 0.3
    min_time: 240
    atlases: []
  fc_gsr:
    fd_thresh: 0.35
    min_time: 250
    atlases: []
  ec:
    fd_thresh: 0.5
    min_time: 300
    atlases: []
subject_exclusion:
  mean_fd_threshold: 0.4
  min_scan_time: 100
"""


# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------


class _SessionState(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - mirrors Streamlit
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class _StubSidebar:
    def __init__(self):
        self.captions = []
        self.markdowns = []

    def caption(self, text):
        self.captions.append(text)

    def markdown(self, text):
        self.markdowns.append(text)


class _StubStreamlit:
    def __init__(self, session_state=None):
        self.session_state = session_state or _SessionState()
        self.sidebar = _StubSidebar()


class _StubProject:
    def __init__(self, config_path, project_id="longevity"):
        self.config_path = config_path
        self.id = project_id


def _load(source: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def page():
    return _load(PAGE_SOURCE, "xcpd_page_under_test")


@pytest.fixture(scope="module")
def app():
    return _load(APP_SOURCE, "neuconn_app_under_test")


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "project"
    (root / "bids").mkdir(parents=True)
    config_path = root / "project.yaml"
    config_path.write_text(SPARSE_RAW.format(root=root), encoding="utf-8")
    document = load_config_document(config_path)
    return {
        "root": root,
        "config_path": config_path,
        "config": document.hydrated,
        "state_path": state_module.get_pipeline_state_path(document.hydrated),
    }


def _approve(project, **overrides):
    document = load_config_document(project["config_path"])
    record = build_approval_record(
        approved_by="ann",
        approved_role="analyst",
        project_id="longevity",
        payload=current_fd_gate_payload(document.hydrated),
        config_path=project["config_path"],
        config_sha256_before=document.sha256,
        config_sha256_after=document.sha256,
        **overrides,
    )
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text(
        json.dumps({"approvals": {APPROVAL_KEY: record}, "runs": {}, "log": []}),
        encoding="utf-8",
    )
    return record


def _stub(page, project):
    stub = _StubStreamlit(
        _SessionState(
            {
                "config": project["config"],
                "active_project_obj": _StubProject(project["config_path"]),
                "active_project": "longevity",
            }
        )
    )
    page.st = stub
    return stub


# ---------------------------------------------------------------------------
# fd_gate_is_current
# ---------------------------------------------------------------------------


def test_fd_gate_is_current_reports_a_valid_approval(page, project):
    _approve(project)
    _stub(page, project)
    ok, message = page.fd_gate_is_current(project["config"])
    assert ok is True
    assert message == ""


def test_fd_gate_is_current_reports_a_stale_approval(page, project):
    _approve(project)
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["xcpd"]["ec"]["fd_thresh"] = 0.9
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    _stub(page, project)

    ok, message = page.fd_gate_is_current(project["config"])
    assert ok is False
    assert "xcpd.ec.fd_thresh" in message


def test_fd_gate_is_current_never_raises_on_a_corrupt_state(page, project):
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text("{not json", encoding="utf-8")
    _stub(page, project)

    ok, message = page.fd_gate_is_current(project["config"])
    assert ok is False
    assert "could not be read" in message


def test_fd_gate_is_current_fails_closed_without_an_active_project(page, project):
    _approve(project)
    stub = _StubStreamlit(_SessionState({"config": project["config"]}))
    page.st = stub

    ok, message = page.fd_gate_is_current(project["config"])
    assert ok is False
    assert message


# ---------------------------------------------------------------------------
# state_after_refresh (review findings 1 and 2)
# ---------------------------------------------------------------------------


def test_a_stale_refresh_cannot_lose_a_concurrent_approval(page, project):
    """The page's refresh must not write back a whole stale document."""
    _stub(page, project)
    stale = state_module.load_pipeline_state(project["config"])
    stale["runs"]["xcpd_fc"] = {"status": "running", "job_id": "1"}

    # Another session approves the gate while this page holds the stale copy.
    _approve(project)

    state = page.state_after_refresh(project["config"], stale)

    assert state["approvals"][APPROVAL_KEY]["approved"] is True
    on_disk = state_module.load_pipeline_state(project["config"])
    assert on_disk["approvals"][APPROVAL_KEY]["approved"] is True


def test_a_stale_refresh_cannot_revert_a_qc_approval(page, project):
    _stub(page, project)
    stale = state_module.load_pipeline_state(project["config"])
    stale["approvals"]["qc_gate"] = {"approved": False, "approved_at": None}

    # Another session approves QC after this page loaded its copy.
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text(
        json.dumps({"approvals": {"qc_gate": {"approved": True}}, "runs": {}, "log": []}),
        encoding="utf-8",
    )

    state = page.state_after_refresh(project["config"], stale)
    assert state["approvals"]["qc_gate"]["approved"] is True


def test_a_stale_refresh_never_writes(page, project, monkeypatch):
    _stub(page, project)
    stale = state_module.load_pipeline_state(project["config"])
    stale["runs"]["xcpd_fc"] = {"status": "running", "job_id": "1"}
    before = (
        project["state_path"].read_bytes() if project["state_path"].exists() else None
    )
    writes = []
    real_write = state_module.atomic_write_json
    monkeypatch.setattr(
        state_module,
        "atomic_write_json",
        lambda path, payload, mode=0o664: writes.append(path) or real_write(path, payload, mode=mode),
    )

    page.state_after_refresh(project["config"], stale)

    assert writes == []
    after = (
        project["state_path"].read_bytes() if project["state_path"].exists() else None
    )
    assert after == before


def test_another_sessions_run_and_step_survive_polling(page, project):
    """A run another session submitted while this page polls is not overwritten."""
    _stub(page, project)
    stale = state_module.load_pipeline_state(project["config"])
    stale["runs"]["xcpd_fc"] = {"status": "queued", "job_id": "old"}

    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text(
        json.dumps(
            {
                "approvals": {},
                "runs": {"xcpd_fc": {"status": "running", "job_id": "new"}},
                "steps": {"xcpd_fc": {"status": "running", "summary": "SLURM job new"}},
                "log": [],
            }
        ),
        encoding="utf-8",
    )

    state = page.state_after_refresh(project["config"], stale)

    assert state["runs"]["xcpd_fc"] == {"status": "running", "job_id": "new"}
    assert state["steps"]["xcpd_fc"]["status"] == "running"
    on_disk = state_module.load_pipeline_state(project["config"])
    assert on_disk["runs"]["xcpd_fc"]["job_id"] == "new"


# ---------------------------------------------------------------------------
# Corrupt state at the top of render() (review finding 4)
# ---------------------------------------------------------------------------


def _render_stub(project):
    class _RenderStreamlit(_StubStreamlit):
        def __init__(self):
            super().__init__(_SessionState({"config": project["config"]}))
            self.errors = []

        def expander(self, *args, **kwargs):
            from contextlib import nullcontext

            return nullcontext()

        def caption(self, text):
            return None

        def header(self, text):
            return None

        def error(self, text):
            self.errors.append(text)

    return _RenderStreamlit()


def _forbid_refresh(*args, **kwargs):
    raise AssertionError("refresh_xcpd_run must not be called on corrupt state")


def test_render_stops_with_an_actionable_error_on_a_corrupt_state(
    page, project, monkeypatch
):
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text("{not json", encoding="utf-8")
    before = project["state_path"].read_bytes()
    stub = _render_stub(project)
    page.st = stub
    monkeypatch.setattr(page, "refresh_xcpd_run", _forbid_refresh)

    assert page.render() is None

    assert project["state_path"].read_bytes() == before
    assert stub.errors
    assert "could not be read" in stub.errors[0]
    assert "Repair or remove" in stub.errors[0]


def test_render_stops_on_a_non_object_state(page, project, monkeypatch):
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text('["not", "an", "object"]', encoding="utf-8")
    before = project["state_path"].read_bytes()
    stub = _render_stub(project)
    page.st = stub
    monkeypatch.setattr(page, "refresh_xcpd_run", _forbid_refresh)

    assert page.render() is None

    assert project["state_path"].read_bytes() == before
    assert "could not be read" in stub.errors[0]


# ---------------------------------------------------------------------------
# Stale-gate status is written only on a transition (review item 4)
# ---------------------------------------------------------------------------


def test_a_stale_gate_status_is_written_once_and_then_left_alone(page, project):
    _stub(page, project)

    first = page.mark_fd_gate_awaiting(project["config"])
    assert first["steps"]["fd_gate"]["status"] == "awaiting_approval"
    assert first["steps"]["fd_gate"]["summary"] == page.FD_GATE_AWAITING_SUMMARY
    after_first = project["state_path"].read_bytes()

    second = page.mark_fd_gate_awaiting(project["config"])
    assert project["state_path"].read_bytes() == after_first
    assert second["steps"]["fd_gate"] == first["steps"]["fd_gate"]


def test_a_stale_gate_rewrite_happens_only_on_a_real_transition(page, project):
    _stub(page, project)
    page.mark_fd_gate_awaiting(project["config"])

    # Someone moves the step back to completed; the next stale render must
    # write the transition again rather than skip it.
    state = state_module.load_pipeline_state(project["config"])
    state["steps"]["fd_gate"]["status"] = "completed"
    state_module.save_pipeline_state(project["config"], state)
    before = project["state_path"].read_bytes()

    page.mark_fd_gate_awaiting(project["config"])
    assert project["state_path"].read_bytes() != before
    assert state_module.load_pipeline_state(project["config"])["steps"]["fd_gate"][
        "status"
    ] == "awaiting_approval"


def test_a_repeated_stale_render_does_not_rewrite_the_state_file(page, project):
    _stub(page, project)
    page.mark_fd_gate_awaiting(project["config"])
    before = project["state_path"].read_bytes()

    for _ in range(3):
        page.mark_fd_gate_awaiting(project["config"])

    assert project["state_path"].read_bytes() == before


# ---------------------------------------------------------------------------
# Sidebar scope (review item 3)
# ---------------------------------------------------------------------------


def test_sidebar_is_unverified_without_an_active_config_path(app, project):
    _approve(project)
    stub = _StubStreamlit(_SessionState({"config": project["config"]}))
    app.st = stub

    verified, message = app._fd_gate_sidebar_state(project["config"])
    assert verified is False
    assert "No active project configuration" in message

    app.render_pipeline_gate_summary(project["config"])
    assert "🟢 FD approval" not in stub.sidebar.captions
    assert any("stale or unverified" in caption for caption in stub.sidebar.captions)


def test_the_fd_gate_scope_is_disclosed_on_the_page():
    source = PAGE_SOURCE.read_text(encoding="utf-8")
    assert "does not cover the other command-affecting XCP-D settings" in source
    for setting in ("nuisance regressors", "bandpass", "smoothing", "atlases"):
        assert setting in source


def test_the_fd_gate_field_set_stays_eight_values():
    from utils.xcpd_approval import FD_GATE_FIELDS

    assert len(FD_GATE_FIELDS) == 8
    assert all(
        field.startswith("xcpd.") or field.startswith("subject_exclusion.")
        for field in FD_GATE_FIELDS
    )


# ---------------------------------------------------------------------------
# Displayed-baseline session store (review finding 3)
# ---------------------------------------------------------------------------


def test_a_submission_uses_the_previously_displayed_values(page, project):
    from utils.xcpd_approval import approve_fd_gate, FDGateApprovalError

    _stub(page, project)
    displayed = load_config_document(project["config_path"])
    displayed_payload = current_fd_gate_payload(displayed.hydrated)
    page.record_displayed_fd_gate(project["config_path"], displayed, displayed_payload)

    # Hidden FC+GSR / EC values change on disk while the form is open.
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["xcpd"]["fc_gsr"]["fd_thresh"] = 0.77
    raw["xcpd"]["ec"]["min_time"] = 999
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    changed = project["config_path"].read_bytes()

    fresh_document = load_config_document(project["config_path"])
    fresh_payload = current_fd_gate_payload(fresh_document.hydrated)
    assert fresh_payload != displayed_payload

    seen_payload, seen_sha = page.submitted_fd_gate_baseline(
        project["config_path"], fresh_document, fresh_payload
    )
    assert seen_payload == displayed_payload
    assert seen_sha == displayed.sha256

    auth = {"users_file": str(project["root"] / "auth" / "users.yaml")}
    from utils import auth as auth_module

    auth_module.create_user(
        auth, username="ann", password="correct-horse-battery", role="analyst",
        projects=["longevity"],
    )
    with pytest.raises(FDGateApprovalError) as excinfo:
        approve_fd_gate(
            config_path=project["config_path"],
            project_id="longevity",
            username="ann",
            values=seen_payload,
            expected_sha256=seen_sha,
            auth=auth,
            audit=lambda *a, **k: None,
        )

    assert "changed on disk" in str(excinfo.value)
    assert project["config_path"].read_bytes() == changed


def test_the_baseline_is_ignored_for_a_different_configuration(page, project):
    _stub(page, project)
    document = load_config_document(project["config_path"])
    payload = current_fd_gate_payload(document.hydrated)
    page.record_displayed_fd_gate(project["config_path"], document, payload)

    other = project["root"] / "other.yaml"
    other.write_text(project["config_path"].read_text(encoding="utf-8"), encoding="utf-8")
    other_document = load_config_document(other)

    seen_payload, seen_sha = page.submitted_fd_gate_baseline(
        other, other_document, payload
    )
    assert seen_sha == other_document.sha256


def test_a_successful_approval_clears_the_displayed_baseline(page, project):
    _stub(page, project)
    document = load_config_document(project["config_path"])
    page.record_displayed_fd_gate(
        project["config_path"], document, current_fd_gate_payload(document.hydrated)
    )
    assert page.FD_GATE_DISPLAY_KEY in page.st.session_state

    page.clear_displayed_fd_gate()
    assert page.FD_GATE_DISPLAY_KEY not in page.st.session_state


# ---------------------------------------------------------------------------
# persist_xcpd_runtime_settings / reload_session_config
# ---------------------------------------------------------------------------


def test_persist_runtime_settings_writes_only_changed_fields(page, project):
    _stub(page, project)
    before = load_config_document(project["config_path"]).raw

    ok, message = page.persist_xcpd_runtime_settings(
        project["config"], "fc", ["4S256Parcels"], 12, 2
    )

    assert ok is True and message == ""
    after = load_config_document(project["config_path"]).raw
    assert after["xcpd"]["fc"]["atlases"] == ["4S256Parcels"]
    assert after["xcpd"]["fc"]["nprocs"] == 12
    assert after["xcpd"]["fc"]["omp_nthreads"] == 2
    # Nothing unrelated from the hydrated configuration reached the file.
    assert after["unrelated"] if "unrelated" in after else True
    assert after["paths"] == before["paths"]
    assert "derivatives_dir" not in after["paths"]


def test_persist_runtime_settings_writes_nothing_when_unchanged(page, project):
    _stub(page, project)
    before = project["config_path"].read_bytes()
    ok, message = page.persist_xcpd_runtime_settings(
        project["config"], "fc", [], 8, 1
    )
    assert ok is True
    assert project["config_path"].read_bytes() == before


def test_persist_runtime_settings_refuses_without_an_active_project(page, project):
    page.st = _StubStreamlit(_SessionState({"config": project["config"]}))
    ok, message = page.persist_xcpd_runtime_settings(
        project["config"], "fc", [], 8, 1
    )
    assert ok is False
    assert "No active project configuration" in message


def test_persist_runtime_settings_reports_a_conflict_and_writes_nothing(page, project):
    _stub(page, project)
    # The file changes after the page read it: the writer must refuse.
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["unrelated"] = {"keep": False}
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    changed = project["config_path"].read_bytes()

    original_load = page.load_config_document
    document = original_load(project["config_path"])

    def _stale_load(path):
        # Simulate the page having read the file before the concurrent change.
        return type(document)(
            path=document.path,
            raw=document.raw,
            hydrated=document.hydrated,
            sha256="0" * 64,
        )

    page.load_config_document = _stale_load
    try:
        ok, message = page.persist_xcpd_runtime_settings(
            project["config"], "fc", ["Tian"], 4, 1
        )
    finally:
        page.load_config_document = original_load

    assert ok is False
    assert "Nothing was started" in message
    assert project["config_path"].read_bytes() == changed


def test_reload_session_config_replaces_the_session_configuration(page, project):
    stub = _stub(page, project)
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["xcpd"]["fc"]["fd_thresh"] = 0.75
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    page.reload_session_config(project["config_path"])

    assert stub.session_state["config"]["xcpd"]["fc"]["fd_thresh"] == 0.75


# ---------------------------------------------------------------------------
# Sidebar (review finding 7)
# ---------------------------------------------------------------------------


def _sidebar(app, project):
    stub = _StubStreamlit(
        _SessionState(
            {
                "config": project["config"],
                "active_project_obj": _StubProject(project["config_path"]),
            }
        )
    )
    app.st = stub
    app.render_pipeline_gate_summary(project["config"])
    return stub.sidebar


def test_sidebar_shows_green_only_for_a_current_approval(app, project):
    _approve(project)
    sidebar = _sidebar(app, project)
    assert "🟢 FD approval" in sidebar.captions


def test_sidebar_warns_when_the_approval_is_stale(app, project):
    _approve(project)
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["xcpd"]["fc"]["min_time"] = 999
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    sidebar = _sidebar(app, project)
    assert "🟢 FD approval" not in sidebar.captions
    assert any("stale or unverified" in caption for caption in sidebar.captions)
    assert any("xcpd.fc.min_time" in caption for caption in sidebar.captions)


def test_sidebar_never_raises_on_a_corrupt_state(app, project):
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text("{not json", encoding="utf-8")

    sidebar = _sidebar(app, project)
    assert any("stale or unverified" in caption for caption in sidebar.captions)


def test_sidebar_never_raises_without_an_active_project(app, project):
    stub = _StubStreamlit(_SessionState({"config": project["config"]}))
    app.st = stub
    app.render_pipeline_gate_summary(project["config"])
    assert any("stale or unverified" in caption for caption in stub.sidebar.captions)


# ---------------------------------------------------------------------------
# EC display note follows the effective configuration
# ---------------------------------------------------------------------------


def test_ec_note_matches_effective_config_and_command_preview(page, project):
    from utils.xcpd import build_xcpd_command

    source = PAGE_SOURCE.read_text(encoding="utf-8")
    assert "extra_note=_ec_extra_note(config)" in source
    assert "0.008–0.09" not in source

    config = project["config"]
    note = page._ec_extra_note(config)
    assert "bandpass 0.01–0.10 Hz" in note
    assert "0.008" not in note
    command = build_xcpd_command(config, "ec")
    assert command[command.index("--lower-bpf") + 1] == "0.01"
    assert command[command.index("--upper-bpf") + 1] == "0.1"

    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    raw["xcpd"]["ec"]["high_pass"] = 0.02
    raw["xcpd"]["ec"]["low_pass"] = 0.12
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    changed = load_config_document(project["config_path"]).hydrated
    note = page._ec_extra_note(changed)
    assert "bandpass 0.02–0.12 Hz" in note
    command = build_xcpd_command(changed, "ec")
    assert command[command.index("--lower-bpf") + 1] == "0.02"
    assert command[command.index("--upper-bpf") + 1] == "0.12"

    raw["xcpd"]["ec"]["bandpass_filter"] = False
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    disabled = load_config_document(project["config_path"]).hydrated
    assert "bandpass disabled in configuration" in page._ec_extra_note(disabled)
    command = build_xcpd_command(disabled, "ec")
    assert "--disable-bandpass-filter" in command
