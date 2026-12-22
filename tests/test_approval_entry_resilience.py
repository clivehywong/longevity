"""Focused regressions for malformed approval entries and rollback wording.

Everything is synthetic and lives in ``tmp_path``: no real project
configuration, no real users file, no real pipeline state, no cluster and no
real cohort data. The subject identifier used here is deliberately outside the
real study range.

What is proven
--------------
1. A non-object ``fd_gate`` / ``qc_gate`` entry no longer crashes the FD
   Inspection tab, the XCP-D run tab, the shared QC panel or the sidebar QC
   indicator: each renders a bounded, truthful warning instead.
2. Execution still refuses in every malformed case, before any side effect.
3. The pipeline-state loader still returns the stored value verbatim (no silent
   repair), and an explicit re-approval replaces a malformed entry.
4. The approval rollback failure message matches the state that is actually on
   disk, including third-party writer replacement, and never reports a false
   approval or success.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import auth as auth_module  # noqa: E402
from utils import pipeline_state as state_module  # noqa: E402
from utils import xcpd as xcpd_module  # noqa: E402
from utils import xcpd_approval as approval  # noqa: E402
from utils.config import load_config_document  # noqa: E402
from utils.pipeline_state import (  # noqa: E402
    approval_entry,
    approval_entry_warning,
    approval_is_approved,
)
from utils.xcpd_approval import (  # noqa: E402
    APPROVAL_KEY,
    FDGateApprovalError,
    FDGateApprovalLockedError,
    approve_fd_gate,
    build_approval_record,
    canonical_fd_gate_payload,
    current_fd_gate_payload,
    require_current_fd_gate,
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
  fmriprep_dir: "{root}/fmriprep"
  fd_inspection_dir: "{root}/fd_inspection"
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
unrelated:
  keep: true
"""

VALUES = {
    "xcpd.fc.fd_thresh": 0.25,
    "xcpd.fc.min_time": 200,
    "xcpd.fc_gsr.fd_thresh": 0.35,
    "xcpd.fc_gsr.min_time": 250,
    "xcpd.ec.fd_thresh": 0.5,
    "xcpd.ec.min_time": 300,
    "subject_exclusion.mean_fd_threshold": 0.45,
    "subject_exclusion.min_scan_time": 200,
}

#: Non-object approval entries a hand-edited or third-party-written state file
#: can legitimately contain.
MALFORMED_ENTRIES = ("yes", 1, 1.5, True, ["approved"], None)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


def _write_config(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "bids").mkdir(parents=True, exist_ok=True)
    target = root / "project.yaml"
    target.write_text(SPARSE_RAW.format(root=root), encoding="utf-8")
    return target


def _state_path(config_path: Path) -> Path:
    document = load_config_document(config_path)
    return state_module.get_pipeline_state_path(document.hydrated)


def _write_state(config_path: Path, document: dict) -> Path:
    path = _state_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _auth(tmp_path: Path) -> dict:
    return {
        "users_file": str(tmp_path / "auth" / "users.yaml"),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }


def _account(tmp_path: Path, username: str = "ann", role: str = "analyst") -> dict:
    auth = _auth(tmp_path)
    auth_module.create_user(
        auth,
        username=username,
        password="correct-horse-battery",
        role=role,
        projects=["longevity"],
    )
    return auth


class _Recorder:
    """Audit sink that records events and can fail on a chosen event."""

    def __init__(self, fail_on=None):
        self.events = []
        self.fail_on = fail_on

    def __call__(self, auth, event, **fields):
        if self.fail_on is not None and event == self.fail_on:
            raise OSError(f"audit sink refused {event}")
        self.events.append((event, fields))

    def names(self):
        return [event for event, _ in self.events]

    def last(self):
        return self.events[-1][1]


def _approve(tmp_path, config_path, *, audit=None, auth=None):
    if auth is None:
        auth = _account(tmp_path)
    return approve_fd_gate(
        config_path=config_path,
        project_id="longevity",
        username="ann",
        values=VALUES,
        expected_sha256=load_config_document(config_path).sha256,
        auth=auth,
        audit=audit if audit is not None else _Recorder(),
    )


def _load(source: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: Values a hand-edited state file can carry in an otherwise well-shaped
#: ``approved`` field. None of them is the JSON literal ``true``, so none of
#: them may ever turn an indicator green.
NON_BOOLEAN_APPROVED = ("no", "yes", 1, 0, [], {})


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", MALFORMED_ENTRIES)
def test_a_non_object_entry_is_reported_not_crashed(value):
    state = {"approvals": {APPROVAL_KEY: value}}
    entry, problem = approval_entry(state, APPROVAL_KEY)
    assert entry == {}
    assert problem is not None
    assert APPROVAL_KEY in problem
    assert "not an object" in problem


def test_an_absent_entry_is_not_a_problem():
    assert approval_entry({"approvals": {}}, APPROVAL_KEY) == ({}, None)
    assert approval_entry({}, APPROVAL_KEY) == ({}, None)


def test_a_wrong_shaped_approvals_section_is_reported():
    entry, problem = approval_entry({"approvals": []}, APPROVAL_KEY)
    assert entry == {}
    assert problem is not None and "approvals section" in problem


def test_a_non_object_state_is_reported():
    entry, problem = approval_entry("not a state", APPROVAL_KEY)
    assert entry == {}
    assert problem is not None


def test_the_read_helpers_never_approve_a_malformed_entry():
    for value in MALFORMED_ENTRIES:
        assert approval_is_approved({"approvals": {APPROVAL_KEY: value}}, APPROVAL_KEY) is False
    assert approval_is_approved({"approvals": {"qc_gate": "yes"}}, "qc_gate") is False
    assert approval_is_approved(
        {"approvals": {APPROVAL_KEY: {"approved": True}}}, APPROVAL_KEY
    ) is True


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_only_the_json_true_ever_reads_as_approved(value):
    """A truthy non-boolean ``approved`` must never turn an indicator green."""

    state = {"approvals": {APPROVAL_KEY: {"approved": value}}}
    assert approval_is_approved(state, APPROVAL_KEY) is False
    assert approval_is_approved({"approvals": {"qc_gate": {"approved": value}}}, "qc_gate") is False


def test_the_strict_read_still_accepts_a_real_approval():
    assert approval_is_approved(
        {"approvals": {"qc_gate": {"approved": True, "approved_at": "t"}}}, "qc_gate"
    ) is True
    # A well-shaped entry that simply says "not approved" stays unapproved.
    assert approval_is_approved(
        {"approvals": {"qc_gate": {"approved": False}}}, "qc_gate"
    ) is False


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_execution_still_refuses_a_non_boolean_approved_flag(tmp_path, value):
    """A bare entry whose only claim is a non-boolean ``approved`` is refused."""

    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: {"approved": value}}})
    document = load_config_document(config_path)

    with pytest.raises(FDGateApprovalError):
        require_current_fd_gate(document.hydrated, config_path=config_path)


def test_the_warning_is_bounded_and_never_claims_an_approval():
    message = approval_entry_warning("qc_gate", "the qc_gate approval entry is a JSON string")
    assert "qc_gate" in message
    assert "not approved" in message
    assert "refuses to start" in message
    assert len(message) < 400


def test_the_loader_returns_a_malformed_entry_verbatim(tmp_path):
    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {"fd_gate": "yes", "qc_gate": 3}})
    state = state_module.load_pipeline_state(load_config_document(config_path).hydrated)
    # No silent repair: the stored value is still what a caller sees.
    assert state["approvals"]["fd_gate"] == "yes"
    assert state["approvals"]["qc_gate"] == 3


def test_an_explicit_reapproval_replaces_a_malformed_entry(tmp_path):
    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: "yes"}})
    record = _approve(tmp_path, config_path)

    state = state_module.load_pipeline_state(load_config_document(config_path).hydrated)
    assert state["approvals"][APPROVAL_KEY]["approval_id"] == record["approval_id"]
    assert state["approvals"][APPROVAL_KEY]["approved"] is True


def test_invalidating_a_malformed_entry_writes_an_unapproved_object(tmp_path):
    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {"qc_gate": ["approved"]}})
    config = load_config_document(config_path).hydrated

    state = state_module.set_approval(config, "qc_gate", False)

    assert state["approvals"]["qc_gate"]["approved"] is False
    assert approval_is_approved(state, "qc_gate") is False


# ---------------------------------------------------------------------------
# Execution must fail closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", MALFORMED_ENTRIES)
def test_the_gate_refuses_a_malformed_approval_entry(tmp_path, value):
    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: value}})
    document = load_config_document(config_path)

    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)
    message = str(excinfo.value)
    assert "malformed" in message
    assert "Re-approve" in message


def _forbidden_seams(monkeypatch) -> list:
    """Patch every side-effecting seam of the run starters with sentinels."""

    calls: list = []

    class _Forbidden:
        def __init__(self, name):
            self.name = name

        def __call__(self, *args, **kwargs):
            calls.append(self.name)
            raise AssertionError(f"{self.name} must not run before the gate is verified")

    for name in (
        "_run_artifact_paths",
        "run_xcpd_preflight",
        "build_xcpd_command",
        "generate_xcpd_slurm_script",
        "HPCConfig",
        "HPCConnection",
        "set_run_info",
        "set_step_status",
        "append_pipeline_log",
    ):
        monkeypatch.setattr(xcpd_module, name, _Forbidden(name), raising=True)
    monkeypatch.setattr(xcpd_module.subprocess, "Popen", _Forbidden("subprocess.Popen"))
    return calls


def _fully_formed_record(config_path: Path, approved) -> dict:
    """Return a complete, reviewed-shape approval record carrying *approved*."""

    document = load_config_document(config_path)
    record = build_approval_record(
        approved_by="ann",
        approved_role="analyst",
        project_id="longevity",
        payload=current_fd_gate_payload(document.hydrated),
        config_path=config_path,
        config_sha256_before=document.sha256,
        config_sha256_after=document.sha256,
    )
    record["approved"] = approved
    return record


def test_execution_refuses_a_malformed_entry_before_any_side_effect(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: "yes"}})
    config = load_config_document(config_path).hydrated
    calls = _forbidden_seams(monkeypatch)

    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_run(config, "fc", config_path=config_path)

    assert calls == []
    runs_root = Path(config["paths"]["pipeline_runs_dir"])
    assert not runs_root.exists()


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_the_gate_refuses_a_fully_formed_record_with_a_non_boolean_flag(tmp_path, value):
    """A complete record is still refused when ``approved`` is not ``true``.

    Everything else about the record is valid — schema version, approver, role,
    payload and hashes — so this is exactly the case the strict flag closes.
    """

    config_path = _write_config(tmp_path)
    record = _fully_formed_record(config_path, value)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: record}})
    document = load_config_document(config_path)

    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)

    message = str(excinfo.value)
    assert "not the JSON boolean true" in message
    assert "Re-approve" in message
    assert "Repair or remove the pipeline state file" in message
    assert len(message) < 400


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_execution_refuses_a_non_boolean_flag_before_any_side_effect(
    tmp_path, monkeypatch, value
):
    config_path = _write_config(tmp_path)
    record = _fully_formed_record(config_path, value)
    state_path = _write_state(config_path, {"approvals": {APPROVAL_KEY: record}})
    before_state = state_path.read_bytes()
    config = load_config_document(config_path).hydrated
    calls = _forbidden_seams(monkeypatch)

    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_run(config, "fc", config_path=config_path)

    assert calls == []
    runs_root = Path(config["paths"]["pipeline_runs_dir"])
    assert not runs_root.exists()
    assert state_path.read_bytes() == before_state


def test_a_valid_true_flag_still_permits_the_gate_and_a_mocked_run(tmp_path, monkeypatch):
    """Valid ``approved: true`` behaviour is unchanged, lineage included."""

    config_path = _write_config(tmp_path)
    record = _fully_formed_record(config_path, True)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: record}})
    document = load_config_document(config_path)

    approval = require_current_fd_gate(document.hydrated, config_path=config_path)
    assert approval["approval_id"] == record["approval_id"]
    assert approval["approved"] is True
    assert approval["payload"] == record["payload"]
    assert approval["config_sha256_before"] == record["config_sha256_before"]
    assert approval["config_sha256_after"] == record["config_sha256_after"]

    # The same approval permits a fully mocked local run that records lineage.
    run_dir = tmp_path / "runs" / "run_1"
    run_dir.mkdir(parents=True)
    artifacts = {
        "run_dir": run_dir,
        "log_file": run_dir / "fc_xcpd.log",
        "command_file": run_dir / "fc_command.txt",
        "manifest_file": run_dir / "fc_manifest.json",
    }
    recorded: dict = {"run_info": [], "steps": [], "log": []}
    monkeypatch.setattr(xcpd_module, "_run_artifact_paths", lambda *a, **k: artifacts)
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": "/synthetic/fmriprep", "work_dir": "/synthetic/work"},
    )
    monkeypatch.setattr(xcpd_module, "build_xcpd_command", lambda *a, **k: ["singularity", "run"])
    monkeypatch.setattr(
        xcpd_module,
        "set_run_info",
        lambda config, key, info, **kw: recorded["run_info"].append((key, info)),
    )
    monkeypatch.setattr(
        xcpd_module,
        "set_step_status",
        lambda config, step, status, summary="", **kw: recorded["steps"].append((step, status)),
    )
    monkeypatch.setattr(
        xcpd_module,
        "append_pipeline_log",
        lambda config, message, level="info", **kw: recorded["log"].append(message),
    )

    class _Proc:
        pid = 4321

    monkeypatch.setattr(xcpd_module.subprocess, "Popen", lambda *a, **k: _Proc())

    run_info = xcpd_module.start_xcpd_run(
        document.hydrated, "fc", config_path=config_path
    )

    assert run_info["pid"] == 4321
    assert run_info["fd_gate_approval_id"] == record["approval_id"]
    assert run_info["fd_gate_payload_digest"]
    manifest = json.loads(artifacts["manifest_file"].read_text(encoding="utf-8"))
    assert manifest["fd_gate_approval_id"] == record["approval_id"]
    assert manifest["fd_gate_payload_digest"] == run_info["fd_gate_payload_digest"]


def test_a_false_flag_still_reports_plainly_that_the_gate_is_not_approved(tmp_path):
    config_path = _write_config(tmp_path)
    record = _fully_formed_record(config_path, False)
    _write_state(config_path, {"approvals": {APPROVAL_KEY: record}})
    document = load_config_document(config_path)

    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)

    message = str(excinfo.value)
    assert "The FD gate is not approved." in message
    assert "not the JSON boolean true" not in message


# ---------------------------------------------------------------------------
# Rendering: bounded warnings, never a crash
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
        self.captions: list = []
        self.markdowns: list = []

    def caption(self, text):
        self.captions.append(text)

    def markdown(self, text):
        self.markdowns.append(text)


class _StubProject:
    def __init__(self, config_path, project_id="longevity"):
        self.config_path = config_path
        self.id = project_id


class _RenderStreamlit:
    """Minimal Streamlit stub for the FD Inspection tab."""

    def __init__(self, session_state):
        self.session_state = session_state
        self.sidebar = _StubSidebar()
        self.warnings: list = []
        self.errors: list = []
        self.infos: list = []
        self.successes: list = []
        self.dataframes: list = []

    # containers
    def columns(self, spec, **kwargs):
        count = spec if isinstance(spec, int) else len(spec)
        return [nullcontext() for _ in range(count)]

    def form(self, *args, **kwargs):
        return nullcontext()

    def expander(self, *args, **kwargs):
        return nullcontext()

    def tabs(self, labels):
        return [nullcontext() for _ in labels]

    # display
    def header(self, *args, **kwargs):
        return None

    def subheader(self, *args, **kwargs):
        return None

    def caption(self, *args, **kwargs):
        return None

    def markdown(self, *args, **kwargs):
        return None

    def metric(self, *args, **kwargs):
        return None

    def image(self, *args, **kwargs):
        return None

    def dataframe(self, data, **kwargs):
        self.dataframes.append(data)
        return None

    def info(self, text):
        self.infos.append(text)

    def warning(self, text):
        self.warnings.append(text)

    def error(self, text):
        self.errors.append(text)

    def success(self, text):
        self.successes.append(text)

    # controls
    def button(self, *args, **kwargs):
        return False

    def number_input(self, label, **kwargs):
        return kwargs.get("value")

    def form_submit_button(self, *args, **kwargs):
        return False

    def download_button(self, *args, **kwargs):
        return False

    def code(self, *args, **kwargs):
        return None

    def rerun(self):  # pragma: no cover - never reached in these renders
        raise AssertionError("a read-only render must not rerun")


@pytest.fixture(scope="module")
def page():
    return _load(PAGE_SOURCE, "xcpd_page_resilience_under_test")


@pytest.fixture(scope="module")
def app():
    return _load(APP_SOURCE, "neuconn_app_resilience_under_test")


def _fd_inspection_fixture(tmp_path: Path, approvals: dict) -> dict:
    """Return a project whose FD summary exists and whose state holds *approvals*."""

    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    config = document.hydrated

    fd_dir = Path(config["paths"]["fd_inspection_dir"])
    fd_dir.mkdir(parents=True, exist_ok=True)
    confounds = fd_dir / "confounds.tsv"
    confounds.write_text(
        "framewise_displacement\n0.1\n0.2\n0.3\n", encoding="utf-8"
    )
    pd.DataFrame(
        [
            {
                "subject_id": "sub-901",
                "session": "ses-01",
                "mean_fd": 0.2,
                "median_fd": 0.2,
                "peak_fd": 0.3,
                "confounds_file": str(confounds),
            }
        ]
    ).to_csv(fd_dir / "fd_summary.csv", index=False)

    _write_state(config_path, {"approvals": approvals})
    return {"config_path": config_path, "config": config}


@pytest.mark.parametrize("value", MALFORMED_ENTRIES)
def test_the_fd_inspection_tab_warns_instead_of_crashing(page, tmp_path, value):
    project = _fd_inspection_fixture(tmp_path, {"fd_gate": value})
    state = state_module.load_pipeline_state(project["config"])
    stub = _RenderStreamlit(
        _SessionState(
            {
                "config": project["config"],
                "active_project_obj": _StubProject(project["config_path"]),
                "active_project": "longevity",
            }
        )
    )
    page.st = stub

    page.render_fd_inspection(project["config"], state)

    assert stub.errors == []
    assert len(stub.warnings) == 1
    assert "fd_gate" in stub.warnings[0]
    assert "not approved" in stub.warnings[0]
    # A truthful warning must never claim an approval exists.
    assert not any("last approved" in text for text in stub.infos)


def test_a_valid_fd_entry_still_renders_the_approval_note(page, tmp_path):
    project = _fd_inspection_fixture(
        tmp_path, {"fd_gate": {"approved": True, "approved_at": "2026-12-20T00:00:00"}}
    )
    state = state_module.load_pipeline_state(project["config"])
    stub = _RenderStreamlit(
        _SessionState(
            {
                "config": project["config"],
                "active_project_obj": _StubProject(project["config_path"]),
                "active_project": "longevity",
            }
        )
    )
    page.st = stub

    page.render_fd_inspection(project["config"], state)

    assert stub.warnings == []
    assert any("last approved" in text for text in stub.infos)


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_the_fd_tab_never_shows_an_approval_for_a_non_boolean_flag(page, tmp_path, value):
    project = _fd_inspection_fixture(
        tmp_path, {"fd_gate": {"approved": value, "approved_at": "2026-12-20T00:00:00"}}
    )
    state = state_module.load_pipeline_state(project["config"])
    stub = _RenderStreamlit(
        _SessionState(
            {
                "config": project["config"],
                "active_project_obj": _StubProject(project["config_path"]),
                "active_project": "longevity",
            }
        )
    )
    page.st = stub

    page.render_fd_inspection(project["config"], state)

    assert stub.errors == []
    # A well-shaped entry with a non-boolean flag is not an approval, and it is
    # not malformed either, so no "last approved" note may appear.
    assert not any("last approved" in text for text in stub.infos)
    assert stub.warnings == []


@pytest.mark.parametrize("value", MALFORMED_ENTRIES)
def test_the_sidebar_qc_indicator_warns_instead_of_crashing(app, tmp_path, value):
    config_path = _write_config(tmp_path)
    config = load_config_document(config_path).hydrated
    _write_state(config_path, {"approvals": {"qc_gate": value}})

    stub = _RenderStreamlit(
        _SessionState(
            {
                "config": config,
                "active_project_obj": _StubProject(config_path),
            }
        )
    )
    app.st = stub

    app.render_pipeline_gate_summary(config)

    assert not any("🟢 XCP-D QC approval" in c for c in stub.sidebar.captions)
    assert any("🟠 XCP-D QC approval" in c for c in stub.sidebar.captions)
    assert any("qc_gate" in c for c in stub.sidebar.captions)


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_the_sidebar_never_turns_green_for_a_non_boolean_flag(app, tmp_path, value):
    config_path = _write_config(tmp_path)
    config = load_config_document(config_path).hydrated
    _write_state(config_path, {"approvals": {"qc_gate": {"approved": value}}})

    stub = _RenderStreamlit(
        _SessionState(
            {"config": config, "active_project_obj": _StubProject(config_path)}
        )
    )
    app.st = stub

    app.render_pipeline_gate_summary(config)

    assert not any("🟢 XCP-D QC approval" in c for c in stub.sidebar.captions)
    assert any("🟠 XCP-D QC approval" in c for c in stub.sidebar.captions)
    assert not any("cannot be read" in c for c in stub.sidebar.captions)


def test_the_sidebar_still_shows_green_for_a_valid_qc_approval(app, tmp_path):
    config_path = _write_config(tmp_path)
    config = load_config_document(config_path).hydrated
    _write_state(config_path, {"approvals": {"qc_gate": {"approved": True}}})

    stub = _RenderStreamlit(
        _SessionState(
            {"config": config, "active_project_obj": _StubProject(config_path)}
        )
    )
    app.st = stub

    app.render_pipeline_gate_summary(config)

    assert any("🟢 XCP-D QC approval" in c for c in stub.sidebar.captions)
    assert not any("cannot be read" in c for c in stub.sidebar.captions)


def _render_qc_panel(tmp_path: Path, monkeypatch, approvals: dict):
    """Render the shared QC panel against a synthetic project and state."""

    from utils import xcpd_qc as qc_module

    config_path = _write_config(tmp_path)
    config = load_config_document(config_path).hydrated
    _write_state(config_path, {"approvals": approvals})
    state = state_module.load_pipeline_state(config)

    stub = _RenderStreamlit(_SessionState({"config": config}))
    monkeypatch.setattr(qc_module, "st", stub)
    report = tmp_path / "report.html"
    report.write_text("<html>synthetic</html>", encoding="utf-8")
    monkeypatch.setattr(
        qc_module,
        "ensure_xcpd_qc_dirs",
        lambda _config: {
            "fc": Path(config["paths"]["fd_inspection_dir"]),
            "fc_gsr": Path(config["paths"]["fd_inspection_dir"]),
            "ec": Path(config["paths"]["fd_inspection_dir"]),
        },
    )
    monkeypatch.setattr(
        qc_module,
        "collect_qc_reports",
        lambda directory: {
            "exec_reports": [report],
            "bold": [],
            "motion": [],
        },
    )
    monkeypatch.setattr(qc_module, "compute_qc_fc_summary", lambda _config: None)
    monkeypatch.setattr(qc_module, "collect_xcpd_motion_stats", lambda _dir: None)
    monkeypatch.setattr(qc_module, "build_ec_exclusion_table", lambda _config: None)

    qc_module.render_xcpd_qc_reports(config, state)
    return stub


def test_the_shared_qc_panel_warns_instead_of_crashing(tmp_path, monkeypatch):
    # The panel renders its own gate section; a malformed entry must warn.
    stub = _render_qc_panel(tmp_path, monkeypatch, {"qc_gate": "yes"})

    assert any("qc_gate" in text for text in stub.warnings)
    assert stub.errors == []


@pytest.mark.parametrize("value", NON_BOOLEAN_APPROVED)
def test_the_qc_panel_never_reports_approval_for_a_non_boolean_flag(
    tmp_path, monkeypatch, value
):
    stub = _render_qc_panel(tmp_path, monkeypatch, {"qc_gate": {"approved": value}})

    assert stub.errors == []
    assert not any("approved" in text.lower() for text in stub.successes)
    assert not any("unlocked" in text.lower() for text in stub.successes)


def test_the_qc_panel_still_reports_a_real_approval(tmp_path, monkeypatch):
    stub = _render_qc_panel(tmp_path, monkeypatch, {"qc_gate": {"approved": True}})

    assert any("Post-XCP-D QC approved" in text for text in stub.successes)


# ---------------------------------------------------------------------------
# Rollback outcome wording
# ---------------------------------------------------------------------------


def _locked_message(excinfo) -> str:
    return str(excinfo.value)


def test_a_locked_state_with_the_record_still_on_disk_says_so(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    audit = _Recorder()

    def _boom(_data):
        raise OSError("post-write digest read failed")

    monkeypatch.setattr(state_module, "sha256_bytes", _boom)

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    error = excinfo.value
    message = _locked_message(excinfo)
    assert error.headline in message
    assert "still in the pipeline state" in message
    assert "left as written" in message
    # The record is present and may still authorize the unchanged config, but
    # this attempt's success was never audit-logged.
    assert "remains present" in message
    assert "may still authorize the unchanged configuration" in message
    assert "never audit-logged" in message
    assert "Verify the stored approval" in message
    # The old headline claimed the approval simply failed; the record is there.
    assert "The FD gate approval failed and the change could not be rolled back" not in message
    # Never a false success, and never a false "nothing is recorded".
    assert "Thresholds approved" not in message
    assert "no FD gate approval" not in message
    assert error.approval_record_on_disk is True
    assert error.config_state == "as_written"

    failure = audit.last()
    assert failure["state_left_approved"] is True
    assert failure["approval_record_on_disk"] is True
    assert failure["state_rollback_failed"] is True
    assert failure["rolled_back"] is False


def test_a_third_party_state_writer_is_reported_truthfully(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    state_path = _state_path(config_path)
    audit = _Recorder(fail_on="xcpd_fd_gate_approval_succeeded")
    real_restore = state_module.restore_pipeline_state_bytes

    def _third_party_then_restore(config, previous_bytes, expected_sha256, **kwargs):
        state_path.write_text('{"third": "party"}', encoding="utf-8")
        return real_restore(config, previous_bytes, expected_sha256, **kwargs)

    monkeypatch.setattr(
        approval, "restore_pipeline_state_bytes", _third_party_then_restore
    )

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    error = excinfo.value
    message = _locked_message(excinfo)
    assert error.approval_record_on_disk is False
    # The record is gone, so the text must not claim it is still recorded.
    assert "still in the pipeline state" not in message
    assert "another writer" in message
    assert "approved nothing" in message
    # An earlier approval may still be stored, so the gate is not assumed.
    assert "an earlier approval may still be stored" in message
    assert "the gate is not approved" not in message
    assert "The FD gate approval failed and the change could not be rolled back" not in message

    failure = audit.last()
    assert failure["state_left_approved"] is False
    assert failure["approval_record_on_disk"] is False
    assert failure["state_rollback_failed"] is True


def test_a_locked_state_that_cannot_be_reread_is_reported_as_unknown(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    audit = _Recorder(fail_on="xcpd_fd_gate_approval_succeeded")
    state_path = _state_path(config_path)
    real_restore = state_module.restore_pipeline_state_bytes

    def _unreadable_then_restore(config, previous_bytes, expected_sha256, **kwargs):
        state_path.write_text('["not", "an", "object"]', encoding="utf-8")
        return real_restore(config, previous_bytes, expected_sha256, **kwargs)

    monkeypatch.setattr(
        approval, "restore_pipeline_state_bytes", _unreadable_then_restore
    )

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    error = excinfo.value
    assert error.approval_record_on_disk is None
    assert "could not be re-read" in _locked_message(excinfo)
    assert "still in the pipeline state" not in _locked_message(excinfo)
    assert "an earlier approval may still be stored" in _locked_message(excinfo)
    assert audit.last()["approval_record_on_disk"] is None


def test_a_locked_configuration_that_still_holds_our_write_says_so(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    audit = _Recorder()

    def _boom(*args, **kwargs):
        raise OSError("state disk full")

    def _no_restore(*args, **kwargs):
        raise FDGateApprovalError("changed again")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)
    monkeypatch.setattr(approval, "_restore_config_file", _no_restore)

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    error = excinfo.value
    message = _locked_message(excinfo)
    assert error.config_state == "as_written"
    assert "still holds the values this attempt wrote" in message
    assert ".bak" in message
    assert "approve the gate again" in message
    # This attempt approved nothing, but an earlier approval may remain, so the
    # gate must never be inferred to be unapproved.
    assert "this attempt approved nothing" in message
    assert "an earlier approval may still be stored" in message
    assert "the gate is not approved" not in message
    assert "no FD gate approval from this attempt is recorded" not in message
    # The old text told the operator to delete a legitimate prior approval.
    assert "remove the FD gate approval from the pipeline state file" not in message


def test_a_third_party_configuration_writer_is_not_told_to_overwrite_it(
    tmp_path, monkeypatch
):
    config_path = _write_config(tmp_path)
    audit = _Recorder()

    def _boom(*args, **kwargs):
        raise OSError("state disk full")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)

    real_restore = approval._restore_config_file

    def _third_party_then_restore(path, previous_bytes, expected_sha, **kwargs):
        path.write_text("third: party\n", encoding="utf-8")
        return real_restore(path, previous_bytes, expected_sha, **kwargs)

    monkeypatch.setattr(approval, "_restore_config_file", _third_party_then_restore)

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    error = excinfo.value
    message = _locked_message(excinfo)
    assert error.config_state == "replaced"
    assert "another writer" in message
    assert "do not restore it from the .bak sibling over that newer file" in message
    assert "attempt approved nothing" in message
    assert "an earlier approval may still be stored" in message
    assert "the gate is not approved" not in message
    assert audit.last()["config_state"] == "replaced"


def test_a_fully_rolled_back_failure_still_reports_the_original_error(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    audit = _Recorder()

    def _boom(*args, **kwargs):
        raise OSError("state disk full")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)

    with pytest.raises(OSError):
        _approve(tmp_path, config_path, audit=audit)

    assert config_path.read_bytes() == before
    failure = audit.last()
    assert failure["rolled_back"] is True
    assert failure["state_left_approved"] is False
    assert failure["state_rollback_failed"] is False
    assert failure["config_state"] == "rolled_back"


def test_a_successful_approval_is_unchanged(tmp_path):
    config_path = _write_config(tmp_path)
    audit = _Recorder()
    record = _approve(tmp_path, config_path, audit=audit)

    assert audit.names() == [
        "xcpd_fd_gate_approval_intent",
        "xcpd_fd_gate_approval_succeeded",
    ]
    state = state_module.load_pipeline_state(load_config_document(config_path).hydrated)
    assert state["approvals"][APPROVAL_KEY]["approval_id"] == record["approval_id"]
    assert current_fd_gate_payload(
        load_config_document(config_path).hydrated
    ) == canonical_fd_gate_payload(VALUES)


def test_the_page_reports_a_locked_approval_without_claiming_it_is_unapproved():
    source = PAGE_SOURCE.read_text(encoding="utf-8")
    assert "except FDGateApprovalLockedError as locked_error:" in source
    # The generic branch is the one that asserts the gate is not approved.
    generic = source.split("except FDGateApprovalLockedError as locked_error:")[1]
    assert "the gate is not approved" not in generic.split("except (")[0]
