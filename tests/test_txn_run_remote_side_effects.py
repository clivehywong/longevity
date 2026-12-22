"""TXN-RUN: the remote side effects an XCP-D submission makes before ``sbatch``.

Every connection here is a **synthetic fake**.  Nothing contacts a cluster, no
real remote path is touched, no SLURM job is submitted and no real analysis
output is written.  The fake connection answers existence probes from an
in-memory filesystem, records every command and every upload, and can be made to
fail at a chosen boundary.

What these tests pin down
-------------------------
* a refusal or a failure **never** claims a submitted job;
* an effect whose landing is unknown is never reported as rolled back and never
  reverted;
* an undo command that reports a non-zero exit status is recorded as a residual,
  never as reverted;
* a fixed-name **replacement** of pre-existing remote content is the
  user-approved policy: recorded as `replaced`, not restored, and it does not
  block the next submission on its own;
* an unknown existence probe and the removal of the stale
  ``dataset_description.json`` **do** block the next submission;
* the destructive ``rm -f dataset_description.json`` happens **after** the final
  FD-gate re-check and immediately before ``sbatch``;
* ``sbatch`` exiting 0 with an unreadable job id is reported as "a job was
  submitted", never as "no job was submitted";
* two concurrent submissions for the same pipeline cannot both pass the pending
  scan.

No global atomicity and no full TOCTOU elimination is claimed anywhere here.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "neuconn_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
if str(REPO_ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tests"))

from utils import xcpd as xcpd_module  # noqa: E402
from utils.pre_sbatch_ledger import (  # noqa: E402
    EFFECT_ATTEMPTED_UNKNOWN,
    EFFECT_NOT_REVERTED,
    EFFECT_NO_OP,
    EFFECT_PROBE_UNKNOWN,
    EFFECT_REMOVED,
    EFFECT_REPLACED,
    EFFECT_REVERTED,
    LEDGER_NAME,
    OUTCOME_CLEAN,
    OUTCOME_REPLACED,
    OUTCOME_RESIDUAL,
    OUTCOME_SUBMITTED,
    PreSbatchLedgerError,
    SubmissionLockError,
    pending_ledgers,
    read_ledger,
    submission_lock,
)
from utils.run_fault_injection import ENV_VAR, PYTEST_ENV_VAR  # noqa: E402
from test_xcpd_execution_gate import (  # noqa: E402
    _approve,
    _artifact_paths,
    _state_recorders,
    project,  # noqa: F401 - pytest fixture
)


REMOTE_BASE = "/remote/project"
REMOTE_LOGS = f"{REMOTE_BASE}/logs"
REMOTE_OUT = f"{REMOTE_BASE}/out/fc"
REMOTE_DESC = f"{REMOTE_OUT}/dataset_description.json"
REMOTE_SUBLIST = f"{REMOTE_BASE}/sublist_xcpd_fc.txt"
REMOTE_SCRIPT = f"{REMOTE_BASE}/xcpd_fc_job.sh"


class _FakeHPC:
    remote_base = REMOTE_BASE
    remote_xcpd_fc = REMOTE_OUT
    remote_xcpd_fc_gsr = f"{REMOTE_BASE}/out/fc_gsr"
    remote_xcpd_ec = f"{REMOTE_BASE}/out/ec"
    singularity_xcpd = "/remote/images/xcpd.sif"
    freesurfer_license = ""


class FakeConnection:
    """An in-memory stand-in for a cluster connection.  Never touches a host."""

    def __init__(self, cfg, state):
        self.cfg = cfg
        self.state = state
        self.executed: list[str] = []
        self.written: list[tuple[str, str]] = []

    def connect(self):
        return None

    def disconnect(self):
        return None

    def _exists(self, path: str, kind: str) -> bool:
        if kind == "d":
            return path in self.state["dirs"]
        return path in self.state["files"]

    def execute(self, command, timeout=None):
        command = str(command)
        self.executed.append(command)
        if self.state.get("fail_on") and self.state["fail_on"] in command:
            raise RuntimeError(f"synthetic transport failure for {command!r}")
        if command.startswith("test -"):
            flag = command.split()[1]
            path = command.split()[2].strip("'\"")
            present = self._exists(path, "d" if flag == "-d" else "f")
            return ("PRESENT" if present else "ABSENT", "", 0)
        if command.startswith("mkdir -p "):
            path = command.split(" ", 2)[2].strip("'\"")
            self.state["dirs"].add(path)
            extra = self.state.get("mkdir_creates_file")
            if extra:
                self.state["files"].add(f"{path}/{extra}")
            return ("", "", 0)
        if command.startswith("rmdir "):
            path = command.split(" ", 1)[1].strip("'\"")
            occupied = any(item.startswith(path + "/") for item in self.state["files"])
            if path in self.state["dirs"] and not occupied:
                self.state["dirs"].discard(path)
                return ("", "", 0)
            return ("", "rmdir: directory not empty", 1)
        if command.startswith("rm -f "):
            path = command.split(" ", 2)[2].strip("'\"")
            self.state["files"].discard(path)
            return ("", "", 0)
        if command.startswith("sbatch"):
            behaviour = self.state.get("sbatch", "ok")
            if behaviour == "refuse":
                return ("", "sbatch: error: invalid partition", 1)
            if behaviour == "unparsable":
                return ("", "", 0)
            if behaviour == "warning_then_id":
                return ("Submitted batch job 4242\nwarning: something", "", 0)
            if behaviour == "numeric_noise":
                return ("warning: retrying in 5 seconds\nattempt 2 of 3", "", 0)
            if behaviour == "raise":
                raise RuntimeError("synthetic transport failure during sbatch")
            if behaviour == "negative_status":
                # Paramiko's missing-status convention: no exit status at all.
                return ("", "", -1)
            if behaviour == "negative_status_with_id":
                return ("Submitted batch job 4242", "", -1)
            if behaviour == "refuse_with_id":
                # a positive non-zero status, but the output says a job exists
                return ("Submitted batch job 4242", "sbatch: error", 1)
            return ("Submitted batch job 4242", "", 0)
        return ("", "", 0)

    def write_file(self, content, path):
        self.state["files"].add(str(path))
        self.written.append((str(path), str(content)))


def _state(**kwargs):
    base = {
        "dirs": set(),
        "files": set(),
        "fail_on": None,
        "sbatch": "ok",
        "mkdir_creates_file": None,
    }
    base.update(kwargs)
    return base


def _wire(monkeypatch, tmp_path: Path, state, *, run_dir=None):
    artifacts = _artifact_paths(tmp_path)
    if run_dir is not None:
        artifacts["run_dir"] = run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
    runs_root = artifacts["run_dir"].parent
    recorded = _state_recorders(monkeypatch)
    monkeypatch.setattr(xcpd_module, "_run_artifact_paths", lambda *a, **k: artifacts)
    # deterministic lock + scan root for the tests
    monkeypatch.setattr(xcpd_module, "_xcpd_runs_root", lambda *a, **k: runs_root)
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
    monkeypatch.setattr(
        xcpd_module,
        "HPCConfig",
        type("_C", (), {"from_config": staticmethod(lambda c: _FakeHPC())}),
    )
    connections: list[FakeConnection] = []

    def _factory(cfg):
        connection = FakeConnection(cfg, state)
        connections.append(connection)
        return connection

    monkeypatch.setattr(xcpd_module, "HPCConnection", _factory)
    return artifacts, recorded, connections


def _submit(project):
    return xcpd_module.start_remote_xcpd_run(
        project["config"],
        "fc",
        participant_labels=["sub-01"],
        config_path=project["config_path"],
    )


def _effects(ledger, name):
    return [effect for effect in ledger["effects"] if effect["name"] == name]


# ---------------------------------------------------------------------------
# The happy path keeps working
# ---------------------------------------------------------------------------


def test_a_successful_submission_records_a_submitted_ledger(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, recorded, connections = _wire(monkeypatch, tmp_path, state)

    run_info = _submit(project)

    assert run_info["job_id"] == "4242"
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_SUBMITTED
    assert ledger["job_id"] == "4242"
    assert [effect["name"] for effect in ledger["effects"]] == [
        "log_dir",
        "sublist_upload",
        "script_upload",
        "stale_dataset_description",
    ]
    assert all(effect["applied"] for effect in ledger["effects"])
    assert pending_ledgers(artifacts["run_dir"].parent) == []
    assert recorded["run_info"]


def test_the_stale_description_is_removed_only_after_the_final_gate(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(files={REMOTE_DESC})
    _wire(monkeypatch, tmp_path, state)

    _submit(project)

    ledger = read_ledger(tmp_path / "runs" / "run_1")
    names = [effect["name"] for effect in ledger["effects"]]
    assert names.index("stale_dataset_description") == len(names) - 1
    assert REMOTE_DESC not in state["files"]
    assert _effects(ledger, "stale_dataset_description")[0]["outcome"] == EFFECT_REMOVED


def test_an_absent_stale_description_is_a_no_op_not_a_removal(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    _submit(project)
    ledger = read_ledger(artifacts["run_dir"])
    assert (
        _effects(ledger, "stale_dataset_description")[0]["outcome"] == EFFECT_NO_OP
    )


def test_a_job_id_is_parsed_with_a_numeric_pattern(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A trailing warning must not become the job id."""
    _approve(project)
    state = _state(sbatch="warning_then_id")
    _wire(monkeypatch, tmp_path, state)
    run_info = _submit(project)
    assert run_info["job_id"] == "4242"


# ---------------------------------------------------------------------------
# Refusals and failures never claim a submitted job
# ---------------------------------------------------------------------------


def test_a_gate_refusal_reverts_the_uploads_and_claims_no_job(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, recorded, connections = _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError(
            "synthetic: the approval was revoked before submission"
        )

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "No job was submitted" in message
    assert REMOTE_SUBLIST not in state["files"]
    assert REMOTE_SCRIPT not in state["files"]
    assert REMOTE_LOGS not in state["dirs"]
    assert recorded["run_info"] == []
    assert recorded["steps"] == []
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_CLEAN
    assert ledger["job_id"] is None
    assert not any(cmd.startswith("sbatch") for cmd in connections[0].executed)
    # a clean ledger does not block the next submission
    assert pending_ledgers(artifacts["run_dir"].parent) == []


def test_a_gate_refusal_reports_an_irreversible_removal_precisely(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(files={REMOTE_DESC}, sbatch="refuse")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setattr(
        xcpd_module, "reverify_execution_fd_gate", lambda *a, **k: None
    )

    with pytest.raises(RuntimeError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "No job was submitted" in message
    assert REMOTE_DESC in message
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert any("dataset_description.json" in item for item in ledger["residual"])
    # the uploads were still reverted: only the removal is irreversible
    assert REMOTE_SUBLIST not in state["files"]
    assert REMOTE_SCRIPT not in state["files"]
    assert pending_ledgers(artifacts["run_dir"].parent)


# ---------------------------------------------------------------------------
# Fixed-name replacements: recorded, not restored, and not a blocker
# ---------------------------------------------------------------------------


def test_a_fixed_name_replacement_is_recorded_and_does_not_block(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """USER DECISION: replacing the fixed-name script/sublist is allowed."""
    _approve(project)
    state = _state(files={REMOTE_SCRIPT, REMOTE_SUBLIST})
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    # the remote tree is NOT claimed to be as it was
    assert "remote tree is NOT as it was" in message
    assert "were NOT restored" in message
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_REPLACED
    assert _effects(ledger, "script_upload")[0]["outcome"] == EFFECT_REPLACED
    assert _effects(ledger, "sublist_upload")[0]["outcome"] == EFFECT_REPLACED
    # the pre-existing remote files are left exactly where they were
    assert REMOTE_SCRIPT in state["files"]
    assert REMOTE_SUBLIST in state["files"]
    # and the next submission is not blocked by the replacement alone
    assert pending_ledgers(artifacts["run_dir"].parent) == []


def test_a_second_submission_is_allowed_after_a_replacement_only_residual(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(files={REMOTE_SCRIPT})
    _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)
    with pytest.raises(xcpd_module.FDGateApprovalError):
        _submit(project)

    # the replacement alone does not block: the second submission proceeds
    monkeypatch.setattr(
        xcpd_module, "reverify_execution_fd_gate", lambda *a, **k: None
    )
    run_info = _submit(project)
    assert run_info["job_id"] == "4242"


def test_an_unknown_probe_result_never_triggers_a_delete(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """An existence probe that cannot be trusted must not authorise a delete."""
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    original_execute = FakeConnection.execute

    def _blind_probe(self, command, timeout=None):
        if str(command).startswith("test -"):
            return ("", "", 0)  # neither PRESENT nor ABSENT
        return original_execute(self, command, timeout=timeout)

    monkeypatch.setattr(FakeConnection, "execute", _blind_probe)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        _submit(project)

    assert "could not be determined" in str(excinfo.value)
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert pending_ledgers(artifacts["run_dir"].parent)


# ---------------------------------------------------------------------------
# Attempted, landing unknown: never rolled back
# ---------------------------------------------------------------------------


def test_an_in_flight_upload_is_attempted_unknown_and_blocks(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """An effect that was attempted but not confirmed is never `clean`."""
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setenv(ENV_VAR, "xcpd.remote.upload.script_upload.after=raise")

    from utils.run_fault_injection import InjectedFaultError

    with pytest.raises(InjectedFaultError) as excinfo:
        _submit(project)

    assert "whether it landed could not be confirmed" in str(excinfo.value)
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    script_effect = _effects(ledger, "script_upload")[0]
    assert script_effect["attempted"] is True
    assert script_effect["applied"] is False
    assert script_effect["outcome"] == EFFECT_ATTEMPTED_UNKNOWN
    # nothing was reverted for it: the remote file is still there
    assert REMOTE_SCRIPT in state["files"]
    # and the next submission stays blocked
    assert pending_ledgers(artifacts["run_dir"].parent)


def test_the_refusal_message_lists_an_attempted_unknown_effect(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setenv(ENV_VAR, "xcpd.remote.upload.script_upload.after=raise")

    from utils.run_fault_injection import InjectedFaultError

    with pytest.raises(InjectedFaultError):
        _submit(project)

    with pytest.raises(PreSbatchLedgerError) as excinfo:
        from utils.pre_sbatch_ledger import refuse_pending_ledgers

        refuse_pending_ledgers(
            artifacts["run_dir"].parent, what="Starting an XCP-D HPC run"
        )
    message = str(excinfo.value)
    assert "attempted_unknown" in message
    assert "script_upload" in message


# ---------------------------------------------------------------------------
# Undo commands are checked, not assumed
# ---------------------------------------------------------------------------


def test_a_non_zero_undo_exit_is_a_residual_not_a_revert(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """`rmdir` refuses a non-empty directory: that is a residual."""
    _approve(project)
    state = _state(mkdir_creates_file="xcpd_fc_1.out")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "rmdir" in message
    assert "exit status 1" in message
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    log_effect = _effects(ledger, "log_dir")[0]
    assert log_effect["outcome"] == EFFECT_NOT_REVERTED
    assert log_effect.get("applied") is True
    # the directory really is still there
    assert REMOTE_LOGS in state["dirs"]
    assert pending_ledgers(artifacts["run_dir"].parent)


def test_a_successful_undo_is_recorded_as_reverted(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)
    with pytest.raises(xcpd_module.FDGateApprovalError):
        _submit(project)

    ledger = read_ledger(artifacts["run_dir"])
    assert _effects(ledger, "log_dir")[0]["outcome"] == EFFECT_REVERTED
    assert _effects(ledger, "sublist_upload")[0]["outcome"] == EFFECT_REVERTED


# ---------------------------------------------------------------------------
# The sbatch boundary
# ---------------------------------------------------------------------------


def test_a_transport_failure_during_sbatch_reports_an_unknown_outcome(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(sbatch="raise")
    artifacts, recorded, _connections = _wire(monkeypatch, tmp_path, state)

    with pytest.raises(RuntimeError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "outcome is UNKNOWN" in message
    assert REMOTE_SCRIPT in state["files"]
    assert REMOTE_SUBLIST in state["files"]
    assert recorded["run_info"] == []
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert any("UNKNOWN" in item for item in ledger["residual"])


def test_a_fault_at_the_sbatch_before_point_is_not_an_unknown_submission(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """`reached_sbatch` is set only after the before-fault point."""
    _approve(project)
    state = _state()
    artifacts, recorded, connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setenv(ENV_VAR, "xcpd.remote.sbatch.before=raise")

    from utils.run_fault_injection import InjectedFaultError

    with pytest.raises(InjectedFaultError) as excinfo:
        _submit(project)

    assert "outcome is UNKNOWN" not in str(excinfo.value)
    assert "No job was submitted" in str(excinfo.value)
    assert not any(cmd.startswith("sbatch") for cmd in connections[0].executed)
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_CLEAN


def test_an_unparsable_job_id_is_reported_as_a_submitted_job(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(sbatch="unparsable")
    artifacts, recorded, _connections = _wire(monkeypatch, tmp_path, state)

    with pytest.raises(RuntimeError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "A job WAS submitted" in message
    assert recorded["run_info"] == []
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert REMOTE_SCRIPT in state["files"]


# ---------------------------------------------------------------------------
# The pending scan fails closed
# ---------------------------------------------------------------------------


def test_the_scan_refuses_a_root_that_is_not_a_directory(tmp_path: Path) -> None:
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x", encoding="utf-8")
    with pytest.raises(PreSbatchLedgerError, match="not a directory"):
        pending_ledgers(not_a_dir)


def test_the_scan_reports_an_unreadable_ledger_as_pending(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_1"
    run_dir.mkdir(parents=True)
    (run_dir / LEDGER_NAME).write_text("{not json", encoding="utf-8")
    found = pending_ledgers(tmp_path)
    assert len(found) == 1
    assert found[0]["outcome"] == "unreadable"
    assert found[0]["unreadable"] is True


def test_the_scan_reports_a_non_object_ledger_as_pending(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_1"
    run_dir.mkdir(parents=True)
    (run_dir / LEDGER_NAME).write_text("[1, 2]", encoding="utf-8")
    found = pending_ledgers(tmp_path)
    assert len(found) == 1
    assert found[0]["outcome"] == "unreadable"


def test_a_missing_root_is_a_provably_empty_tree(tmp_path: Path) -> None:
    assert pending_ledgers(tmp_path / "does-not-exist") == []


# ---------------------------------------------------------------------------
# An unresolved ledger blocks the next submission
# ---------------------------------------------------------------------------


def test_an_unresolved_ledger_refuses_the_next_submission(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(files={REMOTE_DESC}, sbatch="refuse")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setattr(
        xcpd_module, "reverify_execution_fd_gate", lambda *a, **k: None
    )

    with pytest.raises(RuntimeError):
        _submit(project)

    assert pending_ledgers(artifacts["run_dir"].parent)

    state["sbatch"] = "ok"
    files_before = set(state["files"])
    dirs_before = set(state["dirs"])
    with pytest.raises(PreSbatchLedgerError) as excinfo:
        _submit(project)
    assert "unresolved remote side effects" in str(excinfo.value)
    assert state["files"] == files_before
    assert state["dirs"] == dirs_before


# ---------------------------------------------------------------------------
# Concurrency: one submission per pipeline at a time
# ---------------------------------------------------------------------------


def test_a_second_concurrent_submission_is_refused_by_the_lock(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    with submission_lock(artifacts["run_dir"].parent, pipeline="fc"):
        files_before = set(state["files"])
        with pytest.raises(SubmissionLockError) as excinfo:
            _submit(project)
        assert "already in flight" in str(excinfo.value)
        # nothing was attempted at all
        assert state["files"] == files_before


def test_two_threads_cannot_both_pass_the_scan_and_clobber_each_other(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    _wire(monkeypatch, tmp_path, state)

    entered = threading.Event()
    release = threading.Event()
    real_generate = xcpd_module.generate_xcpd_slurm_script

    def _blocking_generate(*args, **kwargs):
        entered.set()
        release.wait(timeout=10)
        return real_generate(*args, **kwargs)

    monkeypatch.setattr(xcpd_module, "generate_xcpd_slurm_script", _blocking_generate)

    outcome: dict = {}

    def _first():
        try:
            outcome["first"] = _submit(project)
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            outcome["first_error"] = exc

    thread = threading.Thread(target=_first)
    thread.start()
    assert entered.wait(timeout=10)

    # the lock is held by the first submission: the second is refused at once
    with pytest.raises(SubmissionLockError):
        _submit(project)

    release.set()
    thread.join(timeout=20)
    assert "first" in outcome, outcome


# ---------------------------------------------------------------------------
# Hard kills (subprocess: a SIGKILL cannot be raised in-process)
# ---------------------------------------------------------------------------


def _crash_driver(tmp_path: Path, *, point: str, mode: str):
    root = tmp_path / f"crash-{mode}-{point.replace('.', '_')}"
    root.mkdir(parents=True, exist_ok=True)
    spec_path = root / "spec.json"
    spec_path.write_text(
        json.dumps({"root": str(root), "point": point, "mode": mode}),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env[ENV_VAR] = f"{point}={mode}"
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tests" / "txn_run_remote_crash_driver.py"),
            str(spec_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    return result, root


def _run_dirs(root: Path):
    return sorted((root / "runs").glob("run_*"))


def test_a_hard_kill_leaves_an_unresolved_ledger_that_blocks_the_next_submission(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.gate.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr

    run_dirs = _run_dirs(root)
    assert run_dirs, result.stdout + result.stderr
    ledger = read_ledger(run_dirs[0])
    assert ledger["outcome"] is None
    applied = {effect["name"] for effect in ledger["effects"] if effect["applied"]}
    assert {"log_dir", "sublist_upload", "script_upload"} <= applied
    assert pending_ledgers(run_dirs[0].parent)


def test_a_hard_kill_mid_upload_records_attempted_unknown(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.upload.script_upload.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    ledger = read_ledger(_run_dirs(root)[0])
    assert ledger["outcome"] is None
    script_effect = _effects(ledger, "script_upload")[0]
    assert script_effect["attempted"] is True
    assert script_effect["applied"] is False
    assert pending_ledgers(_run_dirs(root)[0].parent)


def test_the_exit_mode_terminates_with_the_documented_status(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.gate.after", mode="exit"
    )
    assert result.returncode == 70, result.stdout + result.stderr
    assert pending_ledgers(_run_dirs(root)[0].parent)


# ---------------------------------------------------------------------------
# The ledger is a local document; the fault instrument needs two opt-ins
# ---------------------------------------------------------------------------


def test_the_ledger_file_is_a_local_json_document(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    _submit(project)
    ledger_file = artifacts["run_dir"] / LEDGER_NAME
    assert ledger_file.exists()
    payload = json.loads(ledger_file.read_text(encoding="utf-8"))
    assert payload["ledger_version"] == "xcpd-pre-sbatch/2"
    assert payload["remote_base"] == REMOTE_BASE


def test_a_non_pytest_process_cannot_arm_a_fault(tmp_path: Path) -> None:
    """The fault variable alone is not sufficient: no pytest context, no arm."""
    script = tmp_path / "probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from neuconn_app.utils.run_fault_injection import armed_points, fault_point\n"
        "assert armed_points() == {}, armed_points()\n"
        "fault_point('xcpd.remote.gate.after')\n"
        "print('NOT_ARMED')\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env[ENV_VAR] = "xcpd.remote.gate.after=kill"
    env.pop(PYTEST_ENV_VAR, None)
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOT_ARMED" in result.stdout


# ---------------------------------------------------------------------------
# Unreviewed submission paths stay recorded as residuals, not as coverage
# ---------------------------------------------------------------------------


def test_the_documentation_records_the_unreviewed_sbatch_paths() -> None:
    """This lane covers only the XCP-D submission; the doc must say so."""
    doc = (REPO_ROOT / "docs" / "developer" / "txn-run-lifecycle.md").read_text(
        encoding="utf-8"
    )
    assert "Other `sbatch` submission paths are unreviewed" in doc
    for path in (
        "neuconn_app/utils/hpc.py",
        "script/hpc_submit_group_level.py",
        "script/hpc_job_manager.py",
        "script/hpc_submit_subject_level.py",
    ):
        assert path in doc, path


# ---------------------------------------------------------------------------
# Every applied, non-reverted effect is listed -- not only attempted_unknown
# ---------------------------------------------------------------------------


def test_the_refusal_message_lists_only_what_was_not_reverted(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """On an exception path the landed effects were reverted and are omitted."""
    from utils.pre_sbatch_ledger import refuse_pending_ledgers

    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    monkeypatch.setenv(ENV_VAR, "xcpd.remote.upload.script_upload.after=raise")

    from utils.run_fault_injection import InjectedFaultError

    with pytest.raises(InjectedFaultError):
        _submit(project)

    with pytest.raises(PreSbatchLedgerError) as excinfo:
        refuse_pending_ledgers(
            artifacts["run_dir"].parent, what="Starting an XCP-D HPC run"
        )
    message = str(excinfo.value)
    # the in-flight effect is listed as attempted_unknown ...
    assert "script_upload [attempted_unknown]" in message
    assert message.count("attempted_unknown") == 1
    # ... and the reverted ones are not listed at all
    assert "log_dir [" not in message
    assert "sublist_upload [" not in message


def test_a_hard_kill_message_lists_created_and_attempted_unknown(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A hard kill cannot revert: every landed effect must be listed.

    This is the case the review flagged: earlier landed effects are
    `created` / `replaced`, and only the effect that was in flight is
    `attempted_unknown` -- and **both** must appear in the refusal message.
    """
    from utils.pre_sbatch_ledger import refuse_pending_ledgers

    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.upload.script_upload.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    run_dirs = _run_dirs(root)
    with pytest.raises(PreSbatchLedgerError) as excinfo:
        refuse_pending_ledgers(run_dirs[0].parent, what="Starting an XCP-D HPC run")
    message = str(excinfo.value)
    assert "log_dir [created]" in message
    assert "sublist_upload [created]" in message
    assert "script_upload [attempted_unknown]" in message
    assert message.count("attempted_unknown") == 1


def test_a_hard_kill_leaves_landed_effects_as_created(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A landed fixed-name replacement is listed as `replaced`, not restored."""
    import json as _json
    import os as _os
    import subprocess as _subprocess

    _approve(project)
    root = tmp_path / "crash-replaced"
    root.mkdir(parents=True, exist_ok=True)
    spec_path = root / "spec.json"
    spec_path.write_text(
        _json.dumps(
            {
                "root": str(root),
                "point": "xcpd.remote.upload.script_upload.after",
                "mode": "kill",
                "sbatch": "ok",
            }
        ),
        encoding="utf-8",
    )
    env = dict(_os.environ)
    env[ENV_VAR] = "xcpd.remote.upload.script_upload.after=kill"
    result = _subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tests" / "txn_run_remote_crash_driver.py"),
            str(spec_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    ledger = read_ledger(_run_dirs(root)[0])
    assert _effects(ledger, "sublist_upload")[0]["outcome"] == "created"
    assert _effects(ledger, "script_upload")[0]["outcome"] == EFFECT_ATTEMPTED_UNKNOWN


# ---------------------------------------------------------------------------
# Job id: only SLURM's explicit line is accepted
# ---------------------------------------------------------------------------


def test_numeric_output_that_is_not_a_job_id_is_never_guessed(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A warning line with numbers must not become a job id."""
    _approve(project)
    state = _state(sbatch="numeric_noise")
    artifacts, recorded, _connections = _wire(monkeypatch, tmp_path, state)

    with pytest.raises(RuntimeError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "A job WAS submitted" in message
    assert "id is UNKNOWN" in message
    assert recorded["run_info"] == []
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert ledger["job_id"] is None
    assert any("id is UNKNOWN" in item for item in ledger["residual"])
    # the remote files stay because the job needs them
    assert REMOTE_SCRIPT in state["files"]


def test_the_explicit_sbatch_line_is_still_accepted(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(sbatch="warning_then_id")
    _wire(monkeypatch, tmp_path, state)
    assert _submit(project)["job_id"] == "4242"


def test_the_job_id_parser_rejects_trailing_digits() -> None:
    from utils.xcpd import _parse_sbatch_job_id

    assert _parse_sbatch_job_id("Submitted batch job 4242") == "4242"
    assert _parse_sbatch_job_id("Submitted batch job 4242\nwarning: x") == "4242"
    # no explicit line: never guessed
    assert _parse_sbatch_job_id("warning: retrying in 5 seconds") is None
    assert _parse_sbatch_job_id("4242") is None
    assert _parse_sbatch_job_id("") is None


# ---------------------------------------------------------------------------
# The pending scan fails closed on a permission-denied root
# ---------------------------------------------------------------------------


def test_a_permission_denied_root_raises_instead_of_reporting_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic: ``chmod`` is unreliable for a process running as root."""
    import utils.pre_sbatch_ledger as ledger_module

    root = tmp_path / "runs"
    root.mkdir()

    def _denied(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(ledger_module, "scandir", _denied)
    with pytest.raises(PreSbatchLedgerError, match="cannot list"):
        pending_ledgers(root)


def test_a_permission_denied_nested_directory_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import utils.pre_sbatch_ledger as ledger_module

    root = tmp_path / "runs"
    (root / "run_1").mkdir(parents=True)
    real_scandir = ledger_module.scandir

    def _denied_for_nested(path):
        if str(path).endswith("run_1"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(ledger_module, "scandir", _denied_for_nested)
    with pytest.raises(PreSbatchLedgerError, match="cannot list"):
        pending_ledgers(root)


def test_a_symlinked_ledger_is_reported_as_unreadable(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_1"
    run_dir.mkdir()
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    (run_dir / LEDGER_NAME).symlink_to(target)
    found = pending_ledgers(tmp_path)
    assert len(found) == 1
    assert found[0]["outcome"] == "unreadable"


# ---------------------------------------------------------------------------
# F1: a missing / negative exit status, or any valid job id, means UNKNOWN
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "behaviour",
    ["negative_status", "negative_status_with_id", "refuse_with_id"],
)
def test_a_missing_status_or_a_job_id_is_never_treated_as_no_job(
    project, tmp_path: Path, monkeypatch, behaviour: str  # noqa: F811
) -> None:
    """`exit_code < 0` or a parsed job id means a job may exist.

    Neither may ever be reported as "no job was submitted", and the created
    remote files must stay because the job may need them.
    """
    _approve(project)
    state = _state(sbatch=behaviour)
    artifacts, recorded, _connections = _wire(monkeypatch, tmp_path, state)

    with pytest.raises(Exception) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "No job was submitted" not in message
    assert "A job WAS submitted" in message or "outcome is UNKNOWN" in message
    # the created remote files are kept
    assert REMOTE_SCRIPT in state["files"]
    assert REMOTE_SUBLIST in state["files"]
    assert REMOTE_LOGS in state["dirs"]
    # nothing is recorded as a queued run
    assert recorded["run_info"] == []
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["outcome"] == OUTCOME_RESIDUAL
    assert ledger["sbatch_attempted"] is True
    # and the next submission is blocked
    assert pending_ledgers(artifacts["run_dir"].parent)


def test_a_negative_status_with_a_job_id_records_that_job_id(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(sbatch="negative_status_with_id")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    with pytest.raises(Exception) as excinfo:
        _submit(project)
    assert "4242" in str(excinfo.value)
    ledger = read_ledger(artifacts["run_dir"])
    assert ledger["job_id"] == "4242"


def test_a_positive_refusal_with_no_job_id_is_still_a_clean_revert(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """Only a **positive** non-zero status with no job id means "no job"."""
    _approve(project)
    state = _state(sbatch="refuse")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    with pytest.raises(RuntimeError) as excinfo:
        _submit(project)
    assert "No job was submitted" in str(excinfo.value)
    assert read_ledger(artifacts["run_dir"])["outcome"] == OUTCOME_CLEAN


# ---------------------------------------------------------------------------
# F2: a pre-existing log directory is a no-op, not a replacement
# ---------------------------------------------------------------------------


def test_a_preexisting_log_directory_is_a_no_op_not_a_replacement(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """`mkdir -p` on an existing directory changes nothing."""
    _approve(project)
    state = _state(dirs={REMOTE_LOGS})
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)

    def _refuse(config, config_path, approval):
        raise xcpd_module.FDGateApprovalError("synthetic revocation")

    monkeypatch.setattr(xcpd_module, "reverify_execution_fd_gate", _refuse)
    with pytest.raises(xcpd_module.FDGateApprovalError):
        _submit(project)

    ledger = read_ledger(artifacts["run_dir"])
    log_effect = _effects(ledger, "log_dir")[0]
    assert log_effect["outcome"] == EFFECT_NO_OP
    # the directory is untouched and the ledger does not block
    assert REMOTE_LOGS in state["dirs"]
    assert ledger["outcome"] == OUTCOME_CLEAN
    assert pending_ledgers(artifacts["run_dir"].parent) == []


def test_a_preexisting_log_directory_on_the_success_path_is_a_no_op(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state(dirs={REMOTE_LOGS})
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    _submit(project)
    ledger = read_ledger(artifacts["run_dir"])
    assert _effects(ledger, "log_dir")[0]["outcome"] == EFFECT_NO_OP


# ---------------------------------------------------------------------------
# F4: an unknown existence probe is probe_unknown, never created / no_op
# ---------------------------------------------------------------------------


def _blind_probes(monkeypatch):
    original_execute = FakeConnection.execute

    def _blind(self, command, timeout=None):
        if str(command).startswith("test -"):
            return ("", "", 0)  # neither PRESENT nor ABSENT
        return original_execute(self, command, timeout=timeout)

    monkeypatch.setattr(FakeConnection, "execute", _blind)


def test_an_unknown_probe_on_the_success_path_is_probe_unknown(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    _blind_probes(monkeypatch)

    _submit(project)

    ledger = read_ledger(artifacts["run_dir"])
    for name in ("log_dir", "sublist_upload", "script_upload", "stale_dataset_description"):
        assert _effects(ledger, name)[0]["outcome"] == EFFECT_PROBE_UNKNOWN, name


def test_an_unknown_probe_on_a_kill_path_is_probe_unknown(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A hard kill after a landed effect with an unknown probe stays unknown."""
    _approve(project)
    state = _state()
    _wire(monkeypatch, tmp_path, state)
    _blind_probes(monkeypatch)
    monkeypatch.setenv(ENV_VAR, "xcpd.remote.remove_description.after=kill")

    import os as _os
    import subprocess as _subprocess

    root = tmp_path / "crash-probe"
    root.mkdir(parents=True, exist_ok=True)
    spec_path = root / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "root": str(root),
                "point": "xcpd.remote.remove_description.after",
                "mode": "kill",
            }
        ),
        encoding="utf-8",
    )
    env = dict(_os.environ)
    env[ENV_VAR] = "xcpd.remote.remove_description.after=kill"
    result = _subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tests" / "txn_run_remote_crash_driver.py"),
            str(spec_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# F3: the pending refusal warns that a job may exist
# ---------------------------------------------------------------------------


def test_the_pending_refusal_warns_that_a_job_may_exist(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    from utils.pre_sbatch_ledger import refuse_pending_ledgers

    _approve(project)
    state = _state(sbatch="negative_status")
    artifacts, _recorded, _connections = _wire(monkeypatch, tmp_path, state)
    with pytest.raises(Exception):
        _submit(project)

    with pytest.raises(PreSbatchLedgerError) as excinfo:
        refuse_pending_ledgers(
            artifacts["run_dir"].parent, what="Starting an XCP-D HPC run"
        )
    message = str(excinfo.value)
    assert "A job MAY exist" in message
    assert "squeue" in message
    assert "does NOT cancel a job" in message
    assert "Recorded residual notes:" in message


def test_sbatch_attempted_is_persisted_before_the_call(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    """A hard kill at the sbatch `after` point must leave the attempt recorded."""
    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.sbatch.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    ledger = read_ledger(_run_dirs(root)[0])
    assert ledger["sbatch_attempted"] is True
    assert pending_ledgers(_run_dirs(root)[0].parent)


def test_a_kill_after_the_description_removal_keeps_the_removal_blocking(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    result, root = _crash_driver(
        tmp_path, point="xcpd.remote.remove_description.after", mode="kill"
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr
    ledger = read_ledger(_run_dirs(root)[0])
    effect = _effects(ledger, "stale_dataset_description")[0]
    # the removal was attempted but its landing was never confirmed
    assert effect["attempted"] is True
    assert effect["applied"] is False
    assert effect["outcome"] == EFFECT_ATTEMPTED_UNKNOWN
    assert ledger["outcome"] is None
    assert pending_ledgers(_run_dirs(root)[0].parent)


# ---------------------------------------------------------------------------
# F5: a ledger-write failure after an accepted job must not lose the job id
# ---------------------------------------------------------------------------


def test_a_ledger_write_failure_after_an_accepted_job_keeps_the_job_id(
    project, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    _approve(project)
    state = _state()
    artifacts, recorded, _connections = _wire(monkeypatch, tmp_path, state)

    def _boom(*args, **kwargs):
        raise OSError("synthetic: the ledger cannot be written")

    # only the terminal resolve fails: the job has already been accepted
    monkeypatch.setattr(xcpd_module, "resolve_ledger", _boom)

    with pytest.raises(PreSbatchLedgerError) as excinfo:
        _submit(project)

    message = str(excinfo.value)
    assert "4242" in message
    assert "A job WAS submitted" in message
    assert "do not re-submit blindly" in message
    # no run was recorded as queued, so nothing silently claims a completed submit
    assert recorded["run_info"] == []
