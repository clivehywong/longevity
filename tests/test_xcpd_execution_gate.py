"""Focused tests for the XCP-D execution gate.

Every run start refuses to do anything unless the FD gate approval currently
covers the values in the active project configuration. These tests prove the
refusal happens before any side effect (no artifact directory, no preflight, no
process, no cluster connection, no pipeline-state mutation), and that a matching
approval permits a fully mocked run whose run metadata and manifest record the
approval identity.

Nothing here executes XCP-D, contacts a cluster, or writes outside ``tmp_path``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import pipeline_state as state_module  # noqa: E402
from utils import xcpd as xcpd_module  # noqa: E402
from utils.config import load_config_document  # noqa: E402
from utils.xcpd_approval import (  # noqa: E402
    APPROVAL_KEY,
    FD_GATE_FIELDS,
    FDGateApprovalError,
    build_approval_record,
    current_fd_gate_payload,
    require_current_fd_gate,
)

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
# Fixtures
# ---------------------------------------------------------------------------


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


def _approve(project, **overrides) -> dict:
    """Write a current approval record derived from the configuration on disk."""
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
        json.dumps(
            {
                "approvals": {
                    APPROVAL_KEY: record,
                    "qc_gate": {"approved": False, "approved_at": None},
                },
                "thresholds": {},
                "runs": {},
                "log": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return record


def _write_legacy_approval(project) -> None:
    project["state_path"].parent.mkdir(parents=True, exist_ok=True)
    project["state_path"].write_text(
        json.dumps(
            {
                "approvals": {
                    APPROVAL_KEY: {
                        "approved": True,
                        "approved_at": "2026-12-08T00:00:00",
                        "payload": {
                            "fc_fd_thresh": 0.3,
                            "ec_mean_fd_threshold": 0.4,
                            "min_scan_time": 100,
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def _set_config_value(project, field: str, value) -> None:
    raw = yaml.safe_load(project["config_path"].read_text(encoding="utf-8"))
    node = raw
    parts = field.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    project["config_path"].write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")


class _Forbidden:
    """Sentinel patch target: records the call and fails the test."""

    def __init__(self, name: str, calls: list):
        self.name = name
        self.calls = calls

    def __call__(self, *args, **kwargs):
        self.calls.append(self.name)
        raise AssertionError(f"{self.name} must not run before the FD gate is verified")


@pytest.fixture
def forbidden(monkeypatch):
    """Patch every side-effecting seam of the run starters with sentinels."""
    calls: list = []

    def _patch(module, name):
        monkeypatch.setattr(module, name, _Forbidden(name, calls), raising=True)

    for name in (
        "_run_artifact_paths",
        "run_xcpd_preflight",
        "build_xcpd_command",
        "generate_xcpd_slurm_script",
        "_sync_remote_xcpd_atlas_dataset",
        "HPCConfig",
        "HPCConnection",
        "set_run_info",
        "set_step_status",
        "append_pipeline_log",
    ):
        _patch(xcpd_module, name)
    monkeypatch.setattr(
        xcpd_module.subprocess, "Popen", _Forbidden("subprocess.Popen", calls)
    )
    return calls


# ---------------------------------------------------------------------------
# Denials: nothing may happen
# ---------------------------------------------------------------------------


def test_local_start_without_config_path_fails_closed(project, forbidden):
    _approve(project)
    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(project["config"], "fc")
    assert "active project configuration file" in str(excinfo.value)
    assert forbidden == []


def test_remote_start_without_config_path_fails_closed(project, forbidden):
    _approve(project)
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_remote_xcpd_run(project["config"], "fc")
    assert forbidden == []


def test_parallel_start_without_config_path_fails_closed(project, forbidden):
    _approve(project)
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_parallel(project["config"])
    assert forbidden == []


def test_chain_start_without_config_path_fails_closed(project, forbidden):
    _approve(project)
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_chain(project["config"])
    assert forbidden == []


def test_start_without_any_approval_is_refused(project, forbidden):
    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            project["config"], "fc", config_path=project["config_path"]
        )
    assert "not approved" in str(excinfo.value)
    assert forbidden == []


def test_start_with_a_legacy_approval_is_refused(project, forbidden):
    _write_legacy_approval(project)
    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            project["config"], "fc", config_path=project["config_path"]
        )
    assert "Re-approve" in str(excinfo.value)
    assert forbidden == []


def test_a_denied_start_leaves_no_artifact_and_no_state_change(project, forbidden):
    before_state = (
        project["state_path"].read_bytes() if project["state_path"].exists() else None
    )
    runs_root = Path(project["config"]["paths"]["pipeline_runs_dir"])
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_run(
            project["config"], "fc", config_path=project["config_path"]
        )
    assert not runs_root.exists()
    after_state = (
        project["state_path"].read_bytes() if project["state_path"].exists() else None
    )
    assert after_state == before_state


@pytest.mark.parametrize("field", list(FD_GATE_FIELDS))
def test_every_variant_value_mismatch_blocks_the_run(project, forbidden, field):
    _approve(project)
    _set_config_value(project, field, float(_current_value(project, field)) + 1.0)
    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            project["config"], "fc", config_path=project["config_path"]
        )
    assert field in str(excinfo.value)
    assert forbidden == []


def _current_value(project, field: str):
    payload = current_fd_gate_payload(load_config_document(project["config_path"]).hydrated)
    return payload[field]


def test_the_gate_rereads_the_active_configuration(project, forbidden):
    """A session copy that still matches must not authorise a changed file."""
    _approve(project)
    session_config = project["config"]
    _set_config_value(project, "xcpd.ec.min_time", 999)

    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            session_config, "fc", config_path=project["config_path"]
        )
    assert "xcpd.ec.min_time" in str(excinfo.value)
    assert forbidden == []


def test_the_gate_reads_the_latest_state_on_disk(project, forbidden):
    """A revoked approval blocks the run even though the session copy is fine."""
    _approve(project)
    project["state_path"].write_text(
        json.dumps({"approvals": {APPROVAL_KEY: {"approved": False}}}),
        encoding="utf-8",
    )
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_run(
            project["config"], "fc", config_path=project["config_path"]
        )
    assert forbidden == []

    # The same rule holds for a direct check that passes a stale state copy.
    stale_state = {"approvals": {APPROVAL_KEY: {"approved": True}}}
    with pytest.raises(FDGateApprovalError):
        require_current_fd_gate(
            project["config"], config_path=project["config_path"], state=stale_state
        )


# ---------------------------------------------------------------------------
# Permitted, fully mocked execution
# ---------------------------------------------------------------------------


def _artifact_paths(tmp_path: Path):
    run_dir = tmp_path / "runs" / "run_1"
    run_dir.mkdir(parents=True, exist_ok=True)
    return {
        "run_dir": run_dir,
        "log_file": run_dir / "fc_xcpd.log",
        "command_file": run_dir / "fc_command.txt",
        "manifest_file": run_dir / "fc_manifest.json",
    }


def _state_recorders(monkeypatch):
    recorded = {"run_info": [], "steps": [], "log": []}
    monkeypatch.setattr(
        xcpd_module, "set_run_info", lambda config, key, info, **kw: recorded["run_info"].append((key, info))
    )
    monkeypatch.setattr(
        xcpd_module, "set_step_status", lambda config, step, status, summary="", **kw: recorded["steps"].append((step, status))
    )
    monkeypatch.setattr(
        xcpd_module, "append_pipeline_log", lambda config, message, level="info", **kw: recorded["log"].append(message)
    )
    return recorded


def test_matching_approval_permits_a_mocked_local_run(project, tmp_path, monkeypatch):
    record = _approve(project)
    config_bytes = project["config_path"].read_bytes()
    artifacts = _artifact_paths(tmp_path)
    recorded = _state_recorders(monkeypatch)

    monkeypatch.setattr(xcpd_module, "_run_artifact_paths", lambda *a, **k: artifacts)
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": "/synthetic/fmriprep", "work_dir": "/synthetic/work"},
    )
    monkeypatch.setattr(xcpd_module, "build_xcpd_command", lambda *a, **k: ["singularity", "run"])

    class _Proc:
        pid = 4321

    monkeypatch.setattr(xcpd_module.subprocess, "Popen", lambda *a, **k: _Proc())

    run_info = xcpd_module.start_xcpd_run(
        project["config"], "fc", config_path=project["config_path"]
    )

    assert run_info["pid"] == 4321
    assert run_info["fd_gate_approval_id"] == record["approval_id"]
    assert run_info["fd_gate_payload_digest"]
    assert recorded["run_info"] and recorded["run_info"][0][0] == "xcpd_fc"
    assert recorded["run_info"][0][1]["fd_gate_approval_id"] == record["approval_id"]

    manifest = json.loads(artifacts["manifest_file"].read_text(encoding="utf-8"))
    assert manifest["fd_gate_approval_id"] == record["approval_id"]
    assert manifest["fd_gate_payload_digest"] == run_info["fd_gate_payload_digest"]

    # Output layout is unchanged and the execution path writes no configuration.
    assert sorted(p.name for p in artifacts["run_dir"].iterdir()) == [
        "fc_command.txt",
        "fc_manifest.json",
        "fc_xcpd.log",
    ]
    assert project["config_path"].read_bytes() == config_bytes


class _StubHPC:
    remote_base = "/remote/project"
    remote_xcpd_fc = "/remote/project/out/fc"
    remote_xcpd_fc_gsr = "/remote/project/out/fc_gsr"
    remote_xcpd_ec = "/remote/project/out/ec"
    singularity_xcpd = "/remote/images/xcpd.sif"
    freesurfer_license = ""


class _StubConnection:
    def __init__(self, cfg, executed, written):
        self.cfg = cfg
        self.executed = executed
        self.written = written

    def connect(self):
        return None

    def execute(self, command, timeout=None):
        self.executed.append(command)
        if command.startswith("sbatch"):
            return ("Submitted batch job 4242", "", 0)
        return ("", "", 0)

    def write_file(self, content, path):
        self.written.append(path)

    def disconnect(self):
        return None


def test_matching_approval_permits_a_mocked_remote_run(project, tmp_path, monkeypatch):
    record = _approve(project)
    artifacts = _artifact_paths(tmp_path)
    recorded = _state_recorders(monkeypatch)
    executed: list = []
    written: list = []

    monkeypatch.setattr(xcpd_module, "_run_artifact_paths", lambda *a, **k: artifacts)
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": "/remote/fmriprep", "work_dir": "/remote/work"},
    )
    monkeypatch.setattr(
        xcpd_module, "_sync_remote_xcpd_atlas_dataset", lambda *a, **k: None
    )
    monkeypatch.setattr(
        xcpd_module, "generate_xcpd_slurm_script", lambda *a, **k: "#!/bin/bash\n"
    )

    class _HPCConfig:
        @staticmethod
        def from_config(config):
            return _StubHPC()

    monkeypatch.setattr(xcpd_module, "HPCConfig", _HPCConfig)
    monkeypatch.setattr(
        xcpd_module, "HPCConnection", lambda cfg: _StubConnection(cfg, executed, written)
    )

    run_info = xcpd_module.start_remote_xcpd_run(
        project["config"], "fc", config_path=project["config_path"]
    )

    assert run_info["job_id"] == "4242"
    assert run_info["fd_gate_approval_id"] == record["approval_id"]
    assert any(cmd.startswith("sbatch") for cmd in executed)
    assert len(written) == 2

    manifest = json.loads(artifacts["manifest_file"].read_text(encoding="utf-8"))
    assert manifest["fd_gate_approval_id"] == record["approval_id"]
    assert recorded["steps"] and recorded["steps"][0][1] == "queued"


def test_parallel_checks_the_gate_before_any_submission(project, monkeypatch):
    calls: list = []
    monkeypatch.setattr(
        xcpd_module,
        "start_remote_xcpd_run",
        _Forbidden("start_remote_xcpd_run", calls),
    )
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_parallel(
            project["config"], config_path=project["config_path"]
        )
    assert calls == []


def test_parallel_passes_the_active_config_path_to_every_run(project, monkeypatch):
    _approve(project)
    seen: list = []

    def _fake(config, pipeline, **kwargs):
        seen.append((pipeline, kwargs.get("config_path")))
        return {"pipeline": pipeline, "job_id": "1"}

    monkeypatch.setattr(xcpd_module, "start_remote_xcpd_run", _fake)
    results = xcpd_module.start_xcpd_parallel(
        project["config"], config_path=project["config_path"]
    )

    assert set(results) == {"fc", "fc_gsr", "ec"}
    assert {path for _, path in seen} == {project["config_path"]}


def test_parallel_reverifies_the_gate_for_each_run(project, tmp_path, monkeypatch):
    """An approval that disappears between two submissions blocks the later ones."""
    _approve(project)
    artifacts = _artifact_paths(tmp_path)
    recorded = _state_recorders(monkeypatch)
    executed: list = []
    written: list = []

    monkeypatch.setattr(xcpd_module, "_run_artifact_paths", lambda *a, **k: artifacts)
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": "/remote/fmriprep", "work_dir": "/remote/work"},
    )
    monkeypatch.setattr(xcpd_module, "_sync_remote_xcpd_atlas_dataset", lambda *a, **k: None)
    monkeypatch.setattr(xcpd_module, "generate_xcpd_slurm_script", lambda *a, **k: "#!/bin/bash\n")

    class _HPCConfig:
        @staticmethod
        def from_config(config):
            return _StubHPC()

    monkeypatch.setattr(xcpd_module, "HPCConfig", _HPCConfig)
    monkeypatch.setattr(
        xcpd_module, "HPCConnection", lambda cfg: _StubConnection(cfg, executed, written)
    )

    def _log_then_revoke(config, message, level="info", **kwargs):
        recorded["log"].append(message)
        # The approval is withdrawn after the first submission completes.
        project["state_path"].write_text(
            json.dumps({"approvals": {APPROVAL_KEY: {"approved": False}}}),
            encoding="utf-8",
        )

    monkeypatch.setattr(xcpd_module, "append_pipeline_log", _log_then_revoke)

    with pytest.raises(xcpd_module.XCPDParallelSubmissionError) as excinfo:
        xcpd_module.start_xcpd_parallel(
            project["config"], config_path=project["config_path"]
        )

    assert set(excinfo.value.results) == {"fc"}
    assert set(excinfo.value.failures) == {"fc_gsr", "ec"}
    assert "not approved" in excinfo.value.failures["fc_gsr"]


def test_chain_forwards_the_active_config_path(project, monkeypatch):
    _approve(project)
    seen: list = []

    def _fake(config, **kwargs):
        seen.append(kwargs.get("config_path"))
        return {"fc": {}}

    monkeypatch.setattr(xcpd_module, "start_xcpd_parallel", _fake)
    xcpd_module.start_xcpd_chain(project["config"], config_path=project["config_path"])
    assert seen == [project["config_path"]]


def test_chain_without_config_path_refuses_before_delegating(project, monkeypatch):
    _approve(project)
    calls: list = []
    monkeypatch.setattr(
        xcpd_module, "start_xcpd_parallel", _Forbidden("start_xcpd_parallel", calls)
    )
    with pytest.raises(FDGateApprovalError):
        xcpd_module.start_xcpd_chain(project["config"])
    assert calls == []


# ---------------------------------------------------------------------------
# Previews stay callable
# ---------------------------------------------------------------------------


def test_command_builder_still_works_without_any_approval(project):
    command = xcpd_module.build_xcpd_command(project["config"], "fc")
    assert command[0] == "singularity"
    assert "--min-time" in command
    assert not project["state_path"].exists()


def test_a_stale_session_configuration_is_refused_and_records_no_lineage(project, forbidden):
    """Reviewer reproduction: session B re-approves new values while session A
    still holds the old configuration. A must refuse before anything is built
    or started, and must not record B's approval as its own lineage.
    """
    _approve(project)
    session_a_config = project["config"]

    # Session B edits the values and re-approves them.
    _set_config_value(project, "xcpd.fc.fd_thresh", 0.44)
    _set_config_value(project, "xcpd.ec.min_time", 333)
    _approve(project)

    with pytest.raises(FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            session_a_config, "fc", config_path=project["config_path"]
        )

    message = str(excinfo.value)
    assert "xcpd.fc.fd_thresh" in message
    assert "xcpd.ec.min_time" in message
    assert forbidden == []
    # Nothing was started and no run record (hence no lineage) was written.
    assert state_module.load_pipeline_state(project["config"])["runs"] == {}


def test_the_page_passes_the_active_config_path_to_execution():
    source = (
        REPO_ROOT / "neuconn_app" / "pages_fmri" / "preprocessing" / "06_xcpd_pipeline.py"
    ).read_text(encoding="utf-8")
    for call in ("start_xcpd_run(", "start_remote_xcpd_run(", "start_xcpd_parallel("):
        assert call in source
    assert source.count("config_path=active_config_path()") == 3
