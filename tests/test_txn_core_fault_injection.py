"""Fault-injection matrix for the multi-file mutations in TXN-CORE stage 1.

Every covered boundary is exercised **before** and **after** the primitive, in a
subprocess that is killed with ``os._exit`` so no in-process rollback can run —
which is what a real crash looks like to the write-ahead journal. The driver is
``tests/txn_crash_driver.py``; it is not collected by pytest.

Also covered here, in-process:

* a no-op approval (approving values that are already on disk) succeeding and
  staying audited, including a revocation and a re-approval of the same values;
* third-party writers that change a journalled file between the mutation and
  recovery, for the configuration, the pipeline state and a renamed path;
* a rollback that fails, which must leave a precise locked state rather than a
  false approval;
* a committed retirement that fails, which must never roll anything back and
  must never append a failed-approval audit record;
* two recoverers racing on one stale journal;
* the revocation races between the execution gate's entry check and the launch,
  for the local process and for ``sbatch``;
* cross-kind journals, which must never instruct an operator to redo an
  operation of another kind.

Everything is synthetic and lives in ``tmp_path``: no real project, no real
users file, no real pipeline state, no cluster, no job, no real data.

No claim of global atomicity is made anywhere in this file, and none is tested.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

DRIVER = REPO_ROOT / "tests" / "txn_crash_driver.py"
CRASH_EXIT = 70

APPROVAL_POINTS = [
    "approval.audit_intent",
    "approval.journal_begin",
    "approval.record_before_config",
    "approval.config_write",
    "approval.state_write",
    "approval.audit_success",
    "approval.journal_finish",
]

UNCOMMIT_POINTS = [
    "uncommit.audit_intent",
    "uncommit.journal_begin",
    "uncommit.record_before_bids",
    "uncommit.rename_bids",
    "uncommit.rename_manifest",
    "uncommit.rename_dicoms",
    "uncommit.write_job",
    "uncommit.write_job_status",
    "uncommit.write_identity_history",
    "uncommit.unlink_registry",
    "uncommit.write_qc_status",
    "uncommit.audit_success",
    "uncommit.journal_finish",
]

TIMINGS = ["before", "after"]

#: The values the synthetic configuration starts with.
ORIGINAL_VALUES = {
    "xcpd.fc.fd_thresh": 0.3,
    "xcpd.fc.min_time": 240.0,
    "xcpd.fc_gsr.fd_thresh": 0.35,
    "xcpd.fc_gsr.min_time": 250.0,
    "xcpd.ec.fd_thresh": 0.5,
    "xcpd.ec.min_time": 300.0,
    "subject_exclusion.mean_fd_threshold": 0.4,
    "subject_exclusion.min_scan_time": 100.0,
}

#: The values the synthetic approval writes.
APPROVED_VALUES = {
    "xcpd.fc.fd_thresh": 0.25,
    "xcpd.fc.min_time": 200.0,
    "xcpd.fc_gsr.fd_thresh": 0.35,
    "xcpd.fc_gsr.min_time": 250.0,
    "xcpd.ec.fd_thresh": 0.5,
    "xcpd.ec.min_time": 300.0,
    "subject_exclusion.mean_fd_threshold": 0.45,
    "subject_exclusion.min_scan_time": 200.0,
}


# ---------------------------------------------------------------------------
# Driver plumbing
# ---------------------------------------------------------------------------


def _run_driver(tmp_path: Path, mode: str, point: str, when: str, nth: int = 1):
    root = tmp_path / "run"
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {"mode": mode, "root": str(root), "point": point, "when": when, "nth": nth}
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [sys.executable, str(DRIVER), str(spec)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    return completed, root


def _assert_crashed(completed, point: str, when: str) -> None:
    assert completed.returncode == CRASH_EXIT, (
        f"{point}/{when} did not crash (exit {completed.returncode}). "
        f"stdout={completed.stdout!r} stderr={completed.stderr[-2000:]!r}"
    )


def _audit_events(audit_path: Path):
    if not audit_path.exists():
        return []
    return [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _records(directory: Path):
    if not directory.exists():
        return []
    return sorted(
        entry.name for entry in directory.iterdir() if entry.name.endswith(".json")
    )


def _approval_template(root: Path) -> str:
    from tests import txn_crash_driver

    return txn_crash_driver.APPROVAL_CONFIG_TEMPLATE.format(root=root)


def _synthetic_auth(root: Path):
    from utils import auth as auth_module

    auth = {
        "users_file": str(root / "auth" / "users.yaml"),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }
    auth_module.create_user(
        auth,
        username="ann",
        password="correct-horse-battery",
        role="analyst",
        projects=["longevity"],
    )
    return auth


# ---------------------------------------------------------------------------
# FD-gate approval
# ---------------------------------------------------------------------------


def _approval_paths(root: Path):
    project = root / "project"
    return {
        "project": project,
        "config": project / "project.yaml",
        "state": project / ".neuconn" / "xcpd_pipeline_state.json",
        "journal": project / ".neuconn" / "txn" / "fd_gate_approval",
        "journal_root": project / ".neuconn" / "txn",
        "audit": root / "audit" / "auth.jsonl",
        "auth_root": root / "auth",
    }


def _recover_approval(paths):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.txn_journal import recover_journals

    document = load_config_document(paths["config"])
    anchors = approval.approval_anchors(
        document.hydrated,
        paths["config"],
        {"users_file": str(paths["auth_root"] / "users.yaml")},
    )
    outcomes = recover_journals(
        approval.approval_journal_directory(document.hydrated),
        anchors=anchors,
        audit_path=str(paths["audit"]),
    )
    return approval, document, outcomes


def _gate_refuses(paths) -> str:
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    document = load_config_document(paths["config"])
    try:
        approval.require_current_fd_gate(document.hydrated, config_path=paths["config"])
    except approval.FDGateApprovalError as exc:
        return str(exc)
    return ""


def _config_payload(paths):
    from utils.config import load_config_document
    from utils.xcpd_approval import current_fd_gate_payload

    return current_fd_gate_payload(load_config_document(paths["config"]).hydrated)


def _stored_approval(paths):
    if not paths["state"].exists():
        return None
    document = json.loads(paths["state"].read_text(encoding="utf-8"))
    approvals = document.get("approvals")
    if not isinstance(approvals, dict):
        return None
    return approvals.get("fd_gate")


@pytest.mark.parametrize("point", APPROVAL_POINTS)
@pytest.mark.parametrize("when", TIMINGS)
def test_approval_crash_at_every_boundary(tmp_path, point, when):
    """A crash at any approval boundary recovers or reports a precise state."""

    completed, root = _run_driver(tmp_path, "approval", point, when)
    _assert_crashed(completed, point, when)
    paths = _approval_paths(root)

    # The gate must refuse *before* recovery: an interrupted approval can never
    # authorise a run while its journal is still present.
    if _records(paths["journal"]):
        message = _gate_refuses(paths)
        assert "did not finish" in message, message

    approval, document, outcomes = _recover_approval(paths)

    if point == "approval.journal_finish":
        # The transaction had already completed and been audit-logged; recovery
        # retires the record and must not undo it.
        assert [outcome.action for outcome in outcomes] in ([], ["committed"])
        assert _config_payload(paths) == APPROVED_VALUES
        stored = _stored_approval(paths)
        assert stored is not None and stored["approved"] is True
        assert _gate_refuses(paths) == ""
        return

    # Every other boundary leaves an incomplete transaction that must be fully
    # rolled back, with no approval and no false success.
    assert all(outcome.resolved for outcome in outcomes), [
        outcome.describe() for outcome in outcomes
    ]
    assert _config_payload(paths) == ORIGINAL_VALUES, (
        "the configuration must be back as it was"
    )
    assert _stored_approval(paths) is None
    assert _gate_refuses(paths) != "", "an interrupted approval must not authorise"
    assert _records(paths["journal"]) == [], "a resolved journal must be retired"

    events = [record["event"] for record in _audit_events(paths["audit"])]
    if point != "approval.audit_intent" or when == "after":
        assert "xcpd_fd_gate_approval_intent" in events
    if "xcpd_fd_gate_approval_succeeded" in events:
        assert "xcpd_fd_gate_approval_recovered" in events


def test_approval_crash_before_the_journal_writes_nothing(tmp_path):
    completed, root = _run_driver(tmp_path, "approval", "approval.audit_intent", "before")
    _assert_crashed(completed, "approval.audit_intent", "before")
    paths = _approval_paths(root)
    assert not paths["journal"].exists()
    assert _config_payload(paths) == ORIGINAL_VALUES
    assert not paths["state"].exists()
    assert _gate_refuses(paths) != ""


def test_approval_lineage_survives_a_crash_after_the_audit(tmp_path):
    completed, root = _run_driver(tmp_path, "approval", "approval.journal_finish", "before")
    _assert_crashed(completed, "approval.journal_finish", "before")
    paths = _approval_paths(root)
    _recover_approval(paths)
    stored = _stored_approval(paths)
    assert stored["approval_id"]
    assert stored["approved_by"] == "ann"
    assert stored["approved_role"] == "analyst"
    assert stored["schema_version"] == 1
    assert stored["config_sha256_before"] and stored["config_sha256_after"]
    assert _gate_refuses(paths) == ""


def test_a_record_persisted_before_the_mutation_leaves_nothing_to_undo(tmp_path):
    """A crash between the record persist and the guarded mutation is clean."""

    completed, root = _run_driver(
        tmp_path, "approval", "approval.record_before_config", "after"
    )
    _assert_crashed(completed, "approval.record_before_config", "after")
    paths = _approval_paths(root)
    assert _records(paths["journal"]), "the record must have been persisted"

    _approval, _document, outcomes = _recover_approval(paths)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert all(
        entry["result"] == "already_clean" for entry in outcomes[0].step_results
    )
    assert _config_payload(paths) == ORIGINAL_VALUES
    assert _records(paths["journal"]) == []


# ---------------------------------------------------------------------------
# No-op approval
# ---------------------------------------------------------------------------


def _approve(config, auth, *, values=APPROVED_VALUES, audit=None):
    from utils.config import load_config_document
    from utils.xcpd_approval import approve_fd_gate

    return approve_fd_gate(
        config_path=config,
        project_id="longevity",
        username="ann",
        values=values,
        expected_sha256=load_config_document(config).sha256,
        auth=auth,
        audit=audit if audit is not None else (lambda *a, **k: None),
    )


def test_approving_already_current_values_succeeds_and_stays_audited(tmp_path):
    """A no-op patch still has a journalled step, so the approval completes."""

    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append(event)

    first = _approve(config, auth, audit=_audit)
    before_bytes = config.read_bytes()
    second = _approve(config, auth, audit=_audit)

    assert second["approval_id"] != first["approval_id"]
    assert config.read_bytes() == before_bytes, "a no-op must not rewrite the file"
    assert events.count("xcpd_fd_gate_approval_intent") == 2
    assert events.count("xcpd_fd_gate_approval_succeeded") == 2
    assert "xcpd_fd_gate_approval_failed" not in events
    # The second approval is the one the gate now honours.
    assert (
        approval.require_current_fd_gate(
            load_config_document(config).hydrated, config_path=config
        )["approval_id"]
        == second["approval_id"]
    )
    assert _records(
        approval.approval_journal_directory(load_config_document(config).hydrated)
    ) == []


def test_revoking_then_reapproving_the_same_values_succeeds(tmp_path):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    _approve(config, auth)
    state_path = approval.get_pipeline_state_path(
        load_config_document(config).hydrated
    )
    document = json.loads(state_path.read_text(encoding="utf-8"))
    document["approvals"]["fd_gate"]["approved"] = False
    state_path.write_text(json.dumps(document), encoding="utf-8")
    assert _gate_refuses({"config": config, "state": state_path}) != ""

    # Re-approving the values that are already on disk is a no-op write and
    # must still succeed and be audit-logged.
    record = _approve(config, auth)
    assert record["approved"] is True
    assert (
        approval.require_current_fd_gate(
            load_config_document(config).hydrated, config_path=config
        )["approval_id"]
        == record["approval_id"]
    )


# ---------------------------------------------------------------------------
# Third-party writers during approval recovery
# ---------------------------------------------------------------------------


def _approval_with_stale_journal(tmp_path):
    """Leave a stale journal whose configuration step landed, then abandon it."""

    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.paths import atomic_write_text, sha256_bytes
    from utils.txn_journal import TransactionJournal

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    document = load_config_document(config)
    anchors = approval.approval_anchors(document.hydrated, config, auth)
    journal = TransactionJournal(
        approval.approval_journal_directory(document.hydrated),
        kind="fd_gate_approval",
        actor="ann",
        anchors=anchors,
    )
    journal.begin()
    journal.record_write("config", config)
    payload = config.read_text(encoding="utf-8").replace(
        "fd_thresh: 0.3", "fd_thresh: 0.25"
    )
    atomic_write_text(config, payload, mode=0o600)
    journal.mark_applied("config", sha256_bytes(config.read_bytes()))
    journal._release()
    return config, document, journal, auth, anchors


def test_a_third_party_configuration_change_blocks_recovery(tmp_path):
    from utils import xcpd_approval as approval
    from utils.txn_journal import recover_journals

    config, document, journal, _auth, anchors = _approval_with_stale_journal(tmp_path)
    config.write_text("third: party\n", encoding="utf-8")

    outcomes = recover_journals(
        approval.approval_journal_directory(document.hydrated), anchors=anchors
    )
    assert [outcome.action for outcome in outcomes] == ["recovery_required"]
    assert config.read_text(encoding="utf-8") == "third: party\n"
    assert journal.path.exists()

    with pytest.raises(approval.FDGateApprovalError) as excinfo:
        approval.recover_approval_journals(document.hydrated, anchors)
    assert "could not be rolled back" in str(excinfo.value)
    with pytest.raises(approval.FDGateApprovalError):
        approval.require_current_fd_gate(document.hydrated, config_path=config)


def test_a_stale_journal_recovers_when_nothing_intervened(tmp_path):
    from utils import xcpd_approval as approval
    from utils.txn_journal import recover_journals

    config, document, journal, _auth, anchors = _approval_with_stale_journal(tmp_path)
    before = config.read_text(encoding="utf-8")
    assert "fd_thresh: 0.25" in before

    outcomes = recover_journals(
        approval.approval_journal_directory(document.hydrated), anchors=anchors
    )
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert config.read_text(encoding="utf-8") != before
    assert "fd_thresh: 0.3" in config.read_text(encoding="utf-8")
    assert _records(journal.path.parent) == []
    approval.recover_approval_journals(document.hydrated, anchors)


def test_a_new_approval_refuses_while_a_journal_is_unresolved(tmp_path):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    config, document, _journal, auth, anchors = _approval_with_stale_journal(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "fd_thresh: 0.25", "fd_thresh: 0.99"
        ),
        encoding="utf-8",
    )

    with pytest.raises(approval.FDGateApprovalError) as excinfo:
        approval.approve_fd_gate(
            config_path=config,
            project_id="longevity",
            username="ann",
            values=APPROVED_VALUES,
            expected_sha256=load_config_document(config).sha256,
            auth=auth,
            audit=lambda *a, **k: None,
        )
    assert "could not be rolled back" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Run start after a crash, with the audit directory outside the project
# ---------------------------------------------------------------------------


def _app_auth_paths(root: Path):
    project = root / "project"
    return {
        "project": project,
        "config": project / "project.yaml",
        "state": project / ".neuconn" / "xcpd_pipeline_state.json",
        "journal": project / ".neuconn" / "txn" / "fd_gate_approval",
        "registry": root / "projects.yaml",
        # The users file and the audit log are siblings of the project, so the
        # audit directory is outside both the project root and the BIDS parent.
        "auth_root": root / "auth",
        "audit": root / "audit" / "auth.jsonl",
    }


@pytest.mark.parametrize("point", ["approval.config_write", "approval.state_write"])
def test_a_crash_then_a_run_start_recovers_with_an_audit_dir_outside_the_project(
    tmp_path, monkeypatch, point
):
    """A run start must recover the stale journal and then apply normal rules.

    The approval recorded the audit log's directory as an anchor. The execution
    gate resolves the same anchors through the shared helper, so an audit
    directory outside the project root and outside the BIDS parent does not make
    recovery refuse.
    """

    from utils import xcpd as xcpd_module
    from utils.config import load_config_document

    completed, root = _run_driver(tmp_path, "approval_app_auth", point, "after")
    _assert_crashed(completed, point, "after")
    paths = _app_auth_paths(root)
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(paths["registry"]))

    # The audit directory really is outside the project root and the BIDS parent.
    assert not str(paths["audit"]).startswith(str(paths["project"]))
    assert paths["audit"].exists(), "the intent audit was written outside the project"
    assert _records(paths["journal"]), "a stale journal must be present"

    document = load_config_document(paths["config"])
    started = []
    monkeypatch.setattr(
        xcpd_module.subprocess, "Popen", lambda *a, **k: started.append(a)
    )

    # Run start: recovery rolls the interrupted approval back, then the ordinary
    # gate rules apply — no approval, so the run is refused.
    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        xcpd_module.require_execution_fd_gate(document.hydrated, paths["config"])
    assert "not approved" in str(excinfo.value)
    assert started == []

    assert _records(paths["journal"]) == []
    assert _config_payload(paths) == ORIGINAL_VALUES
    assert _stored_approval(paths) is None
    # No false success: the audit holds the intent and a truthful recovery record.
    events = [record["event"] for record in _audit_events(paths["audit"])]
    assert "xcpd_fd_gate_approval_intent" in events
    assert "xcpd_fd_gate_approval_succeeded" not in events
    assert "xcpd_fd_gate_approval_recovered" in events


def test_a_committed_crash_then_a_run_start_still_authorises(tmp_path, monkeypatch):
    """A crash after the success audit must leave a usable approval."""

    from utils import xcpd as xcpd_module
    from utils.config import load_config_document

    completed, root = _run_driver(
        tmp_path, "approval_app_auth", "approval.journal_finish", "before"
    )
    _assert_crashed(completed, "approval.journal_finish", "before")
    paths = _app_auth_paths(root)
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(paths["registry"]))

    document = load_config_document(paths["config"])
    approval = xcpd_module.require_execution_fd_gate(document.hydrated, paths["config"])
    assert approval["approval_id"]
    assert approval["approved_by"] == "ann"
    assert _records(paths["journal"]) == []
    assert _config_payload(paths) == APPROVED_VALUES


def test_the_default_layout_control_behaves_the_same(tmp_path):
    """Control: an audit directory inside the project recovers identically."""

    from utils import xcpd as xcpd_module
    from utils.config import load_config_document

    completed, root = _run_driver(tmp_path, "approval", "approval.config_write", "after")
    _assert_crashed(completed, "approval.config_write", "after")
    paths = _approval_paths(root)
    assert str(paths["audit"]).startswith(str(root))

    document = load_config_document(paths["config"])
    with pytest.raises(xcpd_module.FDGateApprovalError):
        xcpd_module.require_execution_fd_gate(document.hydrated, paths["config"])
    assert _records(paths["journal"]) == []
    assert _config_payload(paths) == ORIGINAL_VALUES


def test_two_recoverers_on_one_approval_journal(tmp_path):
    """The second recoverer is refused and appends no second audit record."""
    from utils import txn_journal as journal_module
    from utils.txn_journal import recover_journals

    config, document, journal, _auth, anchors = _approval_with_stale_journal(tmp_path)
    audit = tmp_path / "run" / "audit" / "auth.jsonl"
    document_json = json.loads(journal.path.read_text(encoding="utf-8"))
    document_json["detail"] = {
        "audit_path": str(audit),
        "recovery_audit_event": "xcpd_fd_gate_approval_recovered",
    }
    journal.path.write_text(json.dumps(document_json), encoding="utf-8")

    gate = threading.Event()
    release = threading.Event()
    real_undo = journal_module._undo_write

    def _blocking_undo(step, step_anchors, timeout, prior_states=()):
        gate.set()
        release.wait(timeout=10)
        return real_undo(step, step_anchors, timeout, prior_states)

    results = {}

    def _first():
        results["first"] = recover_journals(
            journal.path.parent, anchors=anchors, audit_path=str(audit)
        )

    journal_module._undo_write = _blocking_undo
    try:
        worker = threading.Thread(target=_first)
        worker.start()
        assert gate.wait(timeout=10)
        results["second"] = recover_journals(
            journal.path.parent, anchors=anchors, audit_path=str(audit)
        )
        release.set()
        worker.join(timeout=20)
    finally:
        journal_module._undo_write = real_undo

    assert [outcome.action for outcome in results["first"]] == ["rolled_back"]
    assert [outcome.action for outcome in results["second"]] == ["active"]
    assert _records(journal.path.parent) == []
    recovered = [
        record
        for record in _audit_events(audit)
        if record.get("event") == "xcpd_fd_gate_approval_recovered"
    ]
    assert len(recovered) == 1, "exactly one recovery audit record"


def test_a_failed_rollback_leaves_a_locked_state_and_a_kept_journal(tmp_path, monkeypatch):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    def _boom(*args, **kwargs):
        raise OSError("synthetic state failure")

    def _no_restore(*args, **kwargs):
        raise approval.FDGateApprovalError("changed again")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)
    monkeypatch.setattr(approval, "_restore_config_file", _no_restore)

    with pytest.raises(approval.FDGateApprovalLockedError) as excinfo:
        approval.approve_fd_gate(
            config_path=config,
            project_id="longevity",
            username="ann",
            values=APPROVED_VALUES,
            expected_sha256=load_config_document(config).sha256,
            auth=auth,
            audit=lambda *a, **k: None,
        )
    message = str(excinfo.value)
    assert "journal was kept" in message
    assert ".bak" in message
    assert "approve the gate again" in message

    document = load_config_document(config)
    journal_dir = approval.approval_journal_directory(document.hydrated)
    assert _records(journal_dir)
    with pytest.raises(approval.FDGateApprovalError) as gate:
        approval.require_current_fd_gate(document.hydrated, config_path=config)
    assert "did not finish" in str(gate.value)


# ---------------------------------------------------------------------------
# A state write that raises before the replacement
# ---------------------------------------------------------------------------


def test_a_state_write_raising_before_the_replacement_claims_no_third_party_writer(
    tmp_path, monkeypatch
):
    """A state write that never replaced must not be reported as a conflict.

    ``before_write`` records a planned digest *before* the replacement, so the
    digest alone is not evidence that anything landed. With an existing state
    file and a writer that raises before ``os.replace``, the approval must roll
    the configuration back, leave the previously stored approval alone, and
    report the actual state — never a third-party writer claim.
    """

    from utils import pipeline_state as state_module
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append((event, fields))

    # An existing state file, from a first, fully audited approval.
    first = _approve(config, auth, audit=lambda *a, **k: None)
    document = load_config_document(config)
    state_path = approval.get_pipeline_state_path(document.hydrated)
    before_state = state_path.read_bytes()
    events.clear()

    def _raise_before_replace(path, payload, mode=0o664):
        # Raise before the replacement: nothing lands on disk.
        raise OSError("synthetic state write failure before replace")

    monkeypatch.setattr(state_module, "atomic_write_json", _raise_before_replace)

    with pytest.raises(OSError) as excinfo:
        _approve(config, auth, audit=_audit)

    # Truthful audit: a failure, not a success, and no locked/third-party claim.
    names = [event for event, _ in events]
    assert "xcpd_fd_gate_approval_succeeded" not in names
    assert "xcpd_fd_gate_approval_failed" in names
    failure = dict(events[names.index("xcpd_fd_gate_approval_failed")][1])
    assert failure["state_rollback_failed"] is False
    assert failure["approval_record_on_disk"] is False
    assert failure["rolled_back"] is True
    assert not isinstance(excinfo.value, approval.FDGateApprovalLockedError), (
        "a write that never landed must not be reported as a third-party conflict"
    )

    # The existing state file is untouched and still holds the audited approval.
    assert state_path.read_bytes() == before_state
    stored = json.loads(state_path.read_text(encoding="utf-8"))["approvals"]["fd_gate"]
    assert stored["approval_id"] == first["approval_id"]

    # The configuration was rolled back and no journal was left behind.
    from utils.xcpd_approval import current_fd_gate_payload

    reloaded = load_config_document(config)
    assert current_fd_gate_payload(reloaded.hydrated) == APPROVED_VALUES
    journal_dir = approval.approval_journal_directory(reloaded.hydrated)
    assert _records(journal_dir) == []


def test_a_state_write_raising_before_the_replacement_on_a_no_op_keeps_the_state(
    tmp_path, monkeypatch
):
    """The same fault with an unchanged configuration still leaves no false claim."""

    from utils import pipeline_state as state_module
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append((event, fields))

    first = _approve(config, auth, audit=lambda *a, **k: None)
    document = load_config_document(config)
    state_path = approval.get_pipeline_state_path(document.hydrated)
    before_state = state_path.read_bytes()
    events.clear()

    def _raise_before_replace(path, payload, mode=0o664):
        raise OSError("synthetic state write failure before replace")

    monkeypatch.setattr(state_module, "atomic_write_json", _raise_before_replace)

    with pytest.raises(OSError):
        _approve(config, auth, audit=_audit)

    names = [event for event, _ in events]
    assert "xcpd_fd_gate_approval_succeeded" not in names
    assert "xcpd_fd_gate_approval_failed" in names
    assert state_path.read_bytes() == before_state
    stored = json.loads(state_path.read_text(encoding="utf-8"))["approvals"]["fd_gate"]
    assert stored["approval_id"] == first["approval_id"]

    reloaded = load_config_document(config)
    journal_dir = approval.approval_journal_directory(reloaded.hydrated)
    assert _records(journal_dir) == []


# ---------------------------------------------------------------------------
# Warning visibility
# ---------------------------------------------------------------------------


def test_run_start_logs_and_records_recovery_warnings(tmp_path, caplog, monkeypatch):
    """A journal that resolves with a partial-audit-tail problem must be visible."""

    import logging

    from utils import xcpd as xcpd_module
    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.txn_journal import TransactionJournal

    completed, root = _run_driver(tmp_path, "approval_app_auth_build", "", "after")
    assert completed.returncode == 0, completed.stderr[-2000:]
    paths = _app_auth_paths(root)
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(paths["registry"]))

    project = paths["project"]
    config = paths["config"]
    # The app-auth fixture already created the approver account.
    _approve(config, auth=None)

    document = load_config_document(config)
    audit_path = paths["audit"]
    journal = TransactionJournal(
        approval.approval_journal_directory(document.hydrated),
        kind="fd_gate_approval",
        actor="ann",
        anchors=approval.approval_recovery_anchors(document.hydrated, config),
        detail={
            "audit_path": str(audit_path),
            "recovery_audit_event": "xcpd_fd_gate_approval_recovered",
        },
    )
    journal.begin()
    journal._release()

    # A truncated trailing audit line is a problem on a journal that still
    # resolves, so it must surface rather than be swallowed.
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as handle:
        handle.write('{"event": "truncated')

    with caplog.at_level(logging.WARNING, logger="utils.xcpd"):
        approval_record = xcpd_module.require_execution_fd_gate(
            document.hydrated, config
        )

    warnings = approval_record.get("recovery_warnings")
    assert warnings, "the partial audit tail must surface as a warning"
    assert any("partial line" in warning for warning in warnings)
    assert any(
        "journal recovery warning" in record.message for record in caplog.records
    ), [record.message for record in caplog.records]

    # The same warnings reach the run lineage, so they are observable in the run
    # manifest and the pipeline state, not only in a log line.
    lineage = xcpd_module._approval_lineage(approval_record)
    assert lineage["fd_gate_recovery_warnings"] == list(warnings)
    assert lineage["fd_gate_approval_id"]


def test_a_clean_run_start_records_no_recovery_warnings(gate_project):
    from utils import xcpd as xcpd_module

    approval_record = xcpd_module.require_execution_fd_gate(
        gate_project["config"], gate_project["config_path"]
    )
    assert "recovery_warnings" not in approval_record
    lineage = xcpd_module._approval_lineage(approval_record)
    assert "fd_gate_recovery_warnings" not in lineage


def test_plan_uncommit_logs_its_recovery_warnings(tmp_path, caplog, monkeypatch):
    import logging

    import utils.uncommit as uncommit_module

    completed, root = _run_driver(tmp_path, "uncommit_build", "", "after")
    assert completed.returncode == 0, completed.stderr[-2000:]
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)

    real_recover = uncommit_module._recover_journals

    def _recover_with_warnings(proj):
        real_recover(proj)
        return ["probe transaction — a recovery audit record could not be appended"]

    monkeypatch.setattr(uncommit_module, "_recover_journals", _recover_with_warnings)

    with caplog.at_level(logging.WARNING, logger="utils.uncommit"):
        plan = uncommit_module.plan_uncommit(project, _job_dirs(project).name)

    assert plan["recovery_warnings"] == [
        "probe transaction — a recovery audit record could not be appended"
    ]
    assert any(
        "journal recovery warning" in record.message for record in caplog.records
    ), [record.message for record in caplog.records]


# ---------------------------------------------------------------------------
# A raising after_write hook (F1)
# ---------------------------------------------------------------------------


def _raise_after_write(monkeypatch, state_module):
    """Make the state commit's after_write hook raise after the write landed."""

    real_update = state_module.update_pipeline_state

    def _update(config, mutate, **kwargs):
        after_write = kwargs.get("after_write")

        def _boom(state_path):
            if after_write is not None:
                after_write(state_path)
            raise OSError("synthetic after_write failure")

        kwargs["after_write"] = _boom
        return real_update(config, mutate, **kwargs)

    monkeypatch.setattr(state_module, "update_pipeline_state", _update)


def test_a_raising_after_write_never_leaves_an_unaudited_usable_approval(
    tmp_path, monkeypatch
):
    """A hook that raises after the write landed must not hide the write.

    Approving values that are already on disk makes the configuration write a
    no-op, so before this fix the state commit could land, ``after_write`` could
    raise, the approval would roll nothing back and retire its journal — leaving
    this attempt's approval in the state with no success audit.
    """

    from utils import pipeline_state as state_module
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append(event)

    # First approval so the values are already current: the second approval's
    # configuration write is a no-op and only the state commit can land.
    first = _approve(config, auth, audit=_audit)
    events.clear()

    _raise_after_write(monkeypatch, state_module)

    with pytest.raises(OSError):
        _approve(config, auth, audit=_audit)

    document = load_config_document(config)
    state_path = approval.get_pipeline_state_path(document.hydrated)
    journal_dir = approval.approval_journal_directory(document.hydrated)

    # No false success: this attempt's success audit was never written.
    assert "xcpd_fd_gate_approval_succeeded" not in events
    assert "xcpd_fd_gate_approval_failed" in events

    # The state was rolled back to the previously approved record, so the only
    # approval left is the one that *was* audited.
    stored = json.loads(state_path.read_text(encoding="utf-8"))["approvals"]["fd_gate"]
    assert stored["approval_id"] == first["approval_id"]

    # And the interrupted transaction left no journal behind.
    assert _records(journal_dir) == []


def test_a_raising_after_write_on_a_changed_configuration_rolls_back_truthfully(
    tmp_path, monkeypatch
):
    """The same fault with a real configuration change must roll both back."""

    from utils import pipeline_state as state_module
    from utils import xcpd_approval as approval
    from utils.config import load_config_document

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append(event)

    _raise_after_write(monkeypatch, state_module)

    with pytest.raises(OSError):
        _approve(config, auth, audit=_audit)

    document = load_config_document(config)
    state_path = approval.get_pipeline_state_path(document.hydrated)
    journal_dir = approval.approval_journal_directory(document.hydrated)

    from utils.xcpd_approval import current_fd_gate_payload

    assert current_fd_gate_payload(document.hydrated) == ORIGINAL_VALUES
    assert _stored_approval({"state": state_path}) is None
    assert "xcpd_fd_gate_approval_succeeded" not in events
    assert "xcpd_fd_gate_approval_failed" in events
    assert _gate_refuses({"config": config, "state": state_path}) != ""
    assert _records(journal_dir) == []


def test_a_kept_uncommit_journal_auto_resolves_without_a_false_conflict(tmp_path):
    """A kept journal must resolve cleanly after an exact-bytes rollback.

    Re-serialising an in-memory job snapshot would mutate ``updated_at`` and
    leave a kept journal reporting a conflict that never happened.
    """

    import utils.uncommit as uncommit_module
    from utils.ingest_jobs import load_job
    from utils.txn_journal import recover_journals
    from utils.uncommit import (
        UncommitError,
        apply_uncommit,
        plan_uncommit,
        uncommit_anchors,
        uncommit_journal_directory,
    )

    completed, root = _run_driver(tmp_path, "uncommit_build", "", "after")
    assert completed.returncode == 0, completed.stderr[-2000:]
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)
    job_dir = _job_dirs(project)

    before_job = (job_dir / "job.json").read_bytes()
    before_identity = paths["identity"].read_bytes()

    real_os = uncommit_module.os
    real_update_job = uncommit_module.update_job
    bids_session = paths["bids_session"]

    class _Os:
        def __getattr__(self, name):
            return getattr(real_os, name)

        def rename(self, src, dst):
            # Only the rollback's restore of the BIDS session fails, so the
            # journal is kept while every other step was undone exactly.
            if Path(dst) == bids_session:
                raise OSError("synthetic rollback rename failure")
            return real_os.rename(src, dst)

    def _boom(*args, **kwargs):
        raise OSError("synthetic failure after the job record was rewritten")

    uncommit_module.os = _Os()
    uncommit_module.update_job = _boom
    try:
        with pytest.raises(UncommitError):
            apply_uncommit(project, plan_uncommit(project, job_dir.name), "admin1")
    finally:
        uncommit_module.os = real_os
        uncommit_module.update_job = real_update_job

    # The job record and the identity history were restored byte-for-byte.
    assert (job_dir / "job.json").read_bytes() == before_job
    assert paths["identity"].read_bytes() == before_identity
    assert load_job(job_dir)["status"] == "committed"
    assert _records(paths["journal"]), "the journal must have been kept"

    # Recovery resolves every step: no false conflict from a re-serialisation.
    outcomes = recover_journals(
        uncommit_journal_directory(project),
        anchors=uncommit_anchors(project),
        audit_path=str(paths["audit"]),
    )
    assert all(outcome.resolved for outcome in outcomes), [
        outcome.describe() for outcome in outcomes
    ]
    assert all(
        entry["result"] in ("already_clean", "restored")
        for outcome in outcomes
        for entry in outcome.step_results
    ), [outcome.step_results for outcome in outcomes]
    assert _records(paths["journal"]) == []


def test_a_failed_retirement_never_rolls_a_committed_approval_back(
    tmp_path, monkeypatch
):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.txn_journal import STATE_COMMITTED, TransactionJournal

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    events = []

    def _audit(_auth, event, **fields):
        events.append(event)

    real_finish = TransactionJournal.finish

    def _failing_finish(self, state):
        if state == STATE_COMMITTED:
            raise OSError("synthetic retirement failure")
        return real_finish(self, state)

    monkeypatch.setattr(TransactionJournal, "finish", _failing_finish)

    record = _approve(config, auth, audit=_audit)

    # The approval succeeded: nothing was rolled back and no failure was logged.
    assert record["approved"] is True
    assert "xcpd_fd_gate_approval_succeeded" in events
    assert "xcpd_fd_gate_approval_failed" not in events
    assert "xcpd_fd_gate_approval_retirement_warning" in events

    document = load_config_document(config)
    from utils.xcpd_approval import current_fd_gate_payload

    assert current_fd_gate_payload(document.hydrated) == APPROVED_VALUES
    journal_dir = approval.approval_journal_directory(document.hydrated)
    assert _records(journal_dir), "the record is left for recovery to retire"

    monkeypatch.setattr(TransactionJournal, "finish", real_finish)
    anchors = approval.approval_anchors(document.hydrated, config, auth)
    outcomes = approval.recover_approval_journals(document.hydrated, anchors)
    assert _records(journal_dir) == []
    assert (
        approval.require_current_fd_gate(
            load_config_document(config).hydrated, config_path=config
        )["approval_id"]
        == record["approval_id"]
    )


# ---------------------------------------------------------------------------
# Cross-kind journals
# ---------------------------------------------------------------------------


def test_an_uncommit_journal_never_instructs_an_fd_reapproval(tmp_path):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.txn_journal import TransactionJournal, journal_directory

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)
    _approve(config, auth)

    document = load_config_document(config)
    shared_root = approval.approval_journal_root(document.hydrated)
    uncommit_dir = journal_directory(shared_root.parent, "uncommit")
    journal = TransactionJournal(
        uncommit_dir, kind="uncommit", actor="ann", anchors=[project]
    )
    journal.begin()
    journal._release()

    with pytest.raises(approval.FDGateApprovalError) as excinfo:
        approval.require_current_fd_gate(document.hydrated, config_path=config)
    message = str(excinfo.value)
    assert "uncommit" in message
    assert "preview the uncommit again" in message
    assert "approve the gate again" not in message


def test_an_approval_recoverer_never_rolls_back_an_uncommit_journal(tmp_path):
    from utils import xcpd_approval as approval
    from utils.config import load_config_document
    from utils.txn_journal import TransactionJournal, journal_directory

    root = tmp_path / "run"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)
    _approve(config, auth)

    document = load_config_document(config)
    shared_root = approval.approval_journal_root(document.hydrated)
    uncommit_dir = journal_directory(shared_root.parent, "uncommit")
    journal = TransactionJournal(
        uncommit_dir, kind="uncommit", actor="ann", anchors=[project]
    )
    journal.begin()
    journal._release()

    anchors = approval.approval_anchors(document.hydrated, config, auth)
    approval.recover_approval_journals(document.hydrated, anchors)
    # The uncommit record belongs to another kind and must be untouched.
    assert journal.path.exists()


# ---------------------------------------------------------------------------
# Uncommit
# ---------------------------------------------------------------------------


def _uncommit_paths(root: Path):
    project = root / "project"
    return {
        "root": project,
        "bids_session": project / "bids" / "sub-902" / "ses-01",
        "journal": project / ".neuconn" / "txn" / "uncommit",
        "audit": project / ".neuconn" / "audit" / "uncommit.jsonl",
        "registry_path": root / "projects.yaml",
        "qc": project / "derivatives" / "qc" / "qc_status.json",
        "identity": project / ".neuconn" / "identity" / "sub-902_sessions.json",
        "registry": project / ".neuconn" / "identity" / "sub-902.json",
    }


def _uncommit_project(paths):
    from utils.projects import get_project

    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(paths["registry_path"])
    return get_project("longevity")


def _job_dirs(project):
    jobs = sorted((Path(project.ingest_dir) / "jobs").iterdir())
    return jobs[0] if jobs else None


@pytest.mark.parametrize("point", UNCOMMIT_POINTS)
@pytest.mark.parametrize("when", TIMINGS)
def test_uncommit_crash_at_every_boundary(tmp_path, point, when):
    """A crash at any uncommit boundary recovers or reports a precise state."""

    from utils.ingest_jobs import load_job
    from utils.txn_journal import recover_journals
    from utils.uncommit import uncommit_anchors, uncommit_journal_directory

    completed, root = _run_driver(tmp_path, "uncommit", point, when)
    _assert_crashed(completed, point, when)
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)
    job_dir = _job_dirs(project)

    outcomes = recover_journals(
        uncommit_journal_directory(project),
        anchors=uncommit_anchors(project),
        audit_path=str(paths["audit"]),
    )

    if point == "uncommit.journal_finish":
        assert [outcome.action for outcome in outcomes] in ([], ["committed"])
        assert not paths["bids_session"].exists()
        assert load_job(job_dir)["status"] == "review_ready"
        return

    assert all(outcome.resolved for outcome in outcomes), [
        outcome.describe() for outcome in outcomes
    ]
    assert paths["bids_session"].is_dir(), "the BIDS session must be back"
    assert load_job(job_dir)["status"] == "committed"
    assert (job_dir / "manifest.json").exists()
    assert _records(paths["journal"]) == [], "a resolved journal must be retired"

    events = [record.get("action") for record in _audit_events(paths["audit"])]
    if point != "uncommit.audit_intent" or when == "after":
        assert "uncommit_intent" in events
    if "uncommit" in events:
        assert "uncommit_recovered" in [
            record.get("event") for record in _audit_events(paths["audit"])
        ]


def test_uncommit_refuses_while_a_journal_is_unresolved(tmp_path):
    from utils.txn_journal import recover_journals
    from utils.uncommit import (
        UncommitError,
        plan_uncommit,
        uncommit_anchors,
        uncommit_journal_directory,
    )

    completed, root = _run_driver(tmp_path, "uncommit", "uncommit.rename_bids", "after")
    _assert_crashed(completed, "uncommit.rename_bids", "after")
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)

    paths["bids_session"].mkdir(parents=True, exist_ok=True)
    (paths["bids_session"] / "third-party.txt").write_text("x", encoding="utf-8")

    outcomes = recover_journals(
        uncommit_journal_directory(project),
        anchors=uncommit_anchors(project),
        audit_path=str(paths["audit"]),
    )
    assert [outcome.action for outcome in outcomes] == ["recovery_required"]

    with pytest.raises(UncommitError) as excinfo:
        plan_uncommit(project, _job_dirs(project).name)
    assert "could not be rolled back" in str(excinfo.value)
    assert (paths["bids_session"] / "third-party.txt").exists()


def test_a_stale_uncommit_journal_recovers_when_nothing_intervened(tmp_path):
    from utils.ingest_jobs import load_job
    from utils.txn_journal import recover_journals
    from utils.uncommit import plan_uncommit, uncommit_anchors, uncommit_journal_directory

    completed, root = _run_driver(tmp_path, "uncommit", "uncommit.write_job", "after")
    _assert_crashed(completed, "uncommit.write_job", "after")
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)

    outcomes = recover_journals(
        uncommit_journal_directory(project),
        anchors=uncommit_anchors(project),
        audit_path=str(paths["audit"]),
    )
    assert all(outcome.resolved for outcome in outcomes)
    assert paths["bids_session"].is_dir()
    plan = plan_uncommit(project, _job_dirs(project).name)
    assert plan["can_apply"]
    assert load_job(_job_dirs(project))["status"] == "committed"


def test_a_failed_uncommit_retirement_never_rolls_the_session_back(
    tmp_path, monkeypatch
):
    from utils.txn_journal import STATE_COMMITTED, TransactionJournal
    from utils.uncommit import apply_uncommit, plan_uncommit

    completed, root = _run_driver(tmp_path, "uncommit_build", "", "after")
    assert completed.returncode == 0, completed.stderr[-2000:]
    paths = _uncommit_paths(root)
    project = _uncommit_project(paths)

    real_finish = TransactionJournal.finish

    def _failing_finish(self, state):
        if state == STATE_COMMITTED:
            raise OSError("synthetic retirement failure")
        return real_finish(self, state)

    monkeypatch.setattr(TransactionJournal, "finish", _failing_finish)
    record = apply_uncommit(project, plan_uncommit(project, _job_dirs(project).name), "admin1")

    assert not paths["bids_session"].exists(), "a committed uncommit must not be undone"
    events = [row.get("action") for row in _audit_events(paths["audit"])]
    assert "uncommit" in events
    assert "uncommit_failed" not in events
    assert "uncommit_rollback_failed" not in events
    assert "uncommit_retirement_warning" in events
    assert _records(paths["journal"]), "the record is left for recovery to retire"

    monkeypatch.setattr(TransactionJournal, "finish", real_finish)
    from utils.uncommit import uncommit_anchors, uncommit_journal_directory
    from utils.txn_journal import recover_journals

    recover_journals(
        uncommit_journal_directory(project), anchors=uncommit_anchors(project)
    )
    assert _records(paths["journal"]) == []
    assert record["action"] == "uncommit"


# ---------------------------------------------------------------------------
# Revocation races at the execution gate
# ---------------------------------------------------------------------------


@pytest.fixture
def gate_project(tmp_path):
    from utils import pipeline_state as state_module
    from utils.config import load_config_document

    root = tmp_path / "gate"
    project = root / "project"
    (project / "bids").mkdir(parents=True, exist_ok=True)
    config = project / "project.yaml"
    config.write_text(_approval_template(project), encoding="utf-8")
    auth = _synthetic_auth(root)

    record = _approve(config, auth)
    return {
        "config_path": config,
        "config": load_config_document(config).hydrated,
        "state_path": state_module.get_pipeline_state_path(
            load_config_document(config).hydrated
        ),
        "record": record,
        "auth": auth,
    }


def _revoke(gate_project):
    document = json.loads(gate_project["state_path"].read_text(encoding="utf-8"))
    document["approvals"]["fd_gate"]["approved"] = False
    gate_project["state_path"].write_text(json.dumps(document), encoding="utf-8")


def _stub_launch(monkeypatch, xcpd_module):
    started = []
    monkeypatch.setattr(
        xcpd_module.subprocess,
        "Popen",
        lambda *a, **k: started.append(a) or pytest.fail("no process may start"),
    )
    monkeypatch.setattr(xcpd_module, "build_xcpd_command", lambda *a, **k: ["true"])
    return started


def test_a_revocation_between_the_entry_check_and_the_launch_is_refused(
    gate_project, monkeypatch
):
    from utils import xcpd as xcpd_module

    started = _stub_launch(monkeypatch, xcpd_module)

    def _preflight_then_revoke(*args, **kwargs):
        _revoke(gate_project)
        return {"fmriprep_dir": "synthetic", "work_dir": "synthetic"}

    monkeypatch.setattr(xcpd_module, "run_xcpd_preflight", _preflight_then_revoke)

    with pytest.raises(xcpd_module.FDGateApprovalError):
        xcpd_module.start_xcpd_run(
            gate_project["config"], "fc", config_path=gate_project["config_path"]
        )
    assert started == []


def test_a_configuration_edit_between_the_entry_check_and_the_launch_is_refused(
    gate_project, monkeypatch
):
    from utils import xcpd as xcpd_module

    started = _stub_launch(monkeypatch, xcpd_module)

    def _preflight_then_edit(*args, **kwargs):
        text = gate_project["config_path"].read_text(encoding="utf-8")
        gate_project["config_path"].write_text(
            text.replace("fd_thresh: 0.25", "fd_thresh: 0.99"), encoding="utf-8"
        )
        return {"fmriprep_dir": "synthetic", "work_dir": "synthetic"}

    monkeypatch.setattr(xcpd_module, "run_xcpd_preflight", _preflight_then_edit)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            gate_project["config"], "fc", config_path=gate_project["config_path"]
        )
    assert "xcpd.fc.fd_thresh" in str(excinfo.value)
    assert started == []


def test_a_reapproval_with_a_different_id_between_check_and_launch_is_refused(
    gate_project, monkeypatch
):
    from utils import xcpd as xcpd_module

    started = _stub_launch(monkeypatch, xcpd_module)

    def _preflight_then_reapprove(*args, **kwargs):
        document = json.loads(gate_project["state_path"].read_text(encoding="utf-8"))
        document["approvals"]["fd_gate"]["approval_id"] = "0" * 32
        gate_project["state_path"].write_text(json.dumps(document), encoding="utf-8")
        return {"fmriprep_dir": "synthetic", "work_dir": "synthetic"}

    monkeypatch.setattr(xcpd_module, "run_xcpd_preflight", _preflight_then_reapprove)

    with pytest.raises(xcpd_module.FDGateApprovalError) as excinfo:
        xcpd_module.start_xcpd_run(
            gate_project["config"], "fc", config_path=gate_project["config_path"]
        )
    assert "changed after this run was prepared" in str(excinfo.value)
    assert started == []


def test_a_revocation_before_sbatch_is_refused_and_nothing_is_submitted(
    gate_project, monkeypatch
):
    """The re-verification happens immediately before sbatch, not at entry."""

    from utils import xcpd as xcpd_module

    executed = []

    class _FakeConnection:
        def __init__(self, cfg):
            pass

        def connect(self):
            return None

        def disconnect(self):
            return None

        def execute(self, command, timeout=None):
            executed.append(command)
            if command.startswith("sbatch"):
                pytest.fail("sbatch must not be executed after a revocation")
            return "", "", 0

        def write_file(self, content, path):
            # The revocation lands after the connection is established and the
            # script is uploaded, but before the submission.
            _revoke(gate_project)

    monkeypatch.setattr(xcpd_module, "HPCConnection", _FakeConnection)
    monkeypatch.setattr(
        xcpd_module, "HPCConfig", type("C", (), {"from_config": staticmethod(lambda c: type("X", (), {"remote_base": "/remote", "remote_work": "/remote/work", "remote_xcpd_fc": "", "remote_xcpd_fc_gsr": "", "remote_xcpd_ec": ""})())})
    )
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": "synthetic", "work_dir": "synthetic"},
    )
    monkeypatch.setattr(
        xcpd_module,
        "normalize_xcpd_atlas_selection",
        lambda value: list(value or []),
    )
    monkeypatch.setattr(
        xcpd_module, "_sync_remote_xcpd_atlas_dataset", lambda *a, **k: "/remote"
    )
    monkeypatch.setattr(
        xcpd_module, "generate_xcpd_slurm_script", lambda *a, **k: "#!/bin/bash\n"
    )
    monkeypatch.setattr(xcpd_module, "set_run_info", lambda *a, **k: None)
    monkeypatch.setattr(xcpd_module, "set_step_status", lambda *a, **k: None)
    monkeypatch.setattr(xcpd_module, "append_pipeline_log", lambda *a, **k: None)
    monkeypatch.setattr(
        xcpd_module,
        "_run_artifact_paths",
        lambda config, pipeline: {
            "run_dir": gate_project["config_path"].parent / "runs",
            "log_file": gate_project["config_path"].parent / "runs" / "log.txt",
            "command_file": gate_project["config_path"].parent / "runs" / "cmd.txt",
            "manifest_file": gate_project["config_path"].parent / "runs" / "m.json",
        },
    )
    (gate_project["config_path"].parent / "runs").mkdir(exist_ok=True)

    with pytest.raises(xcpd_module.FDGateApprovalError):
        xcpd_module.start_remote_xcpd_run(
            gate_project["config"], "fc", config_path=gate_project["config_path"]
        )
    assert not any(command.startswith("sbatch") for command in executed)


def test_the_entry_check_still_refuses_before_any_side_effect(gate_project):
    """The pre-existing guarantee is unchanged: a refused entry creates nothing."""

    from utils import xcpd as xcpd_module

    _revoke(gate_project)
    with pytest.raises(xcpd_module.FDGateApprovalError):
        xcpd_module.start_xcpd_run(
            gate_project["config"], "fc", config_path=gate_project["config_path"]
        )
    assert not (Path(gate_project["config_path"]).parent / "derivatives").exists()


def test_a_successful_run_records_the_approval_lineage(gate_project, tmp_path, monkeypatch):
    from utils import xcpd as xcpd_module

    run_dir = tmp_path / "runs" / "run_1"
    run_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        xcpd_module,
        "_run_artifact_paths",
        lambda config, pipeline: {
            "run_dir": run_dir,
            "log_file": run_dir / "log.txt",
            "command_file": run_dir / "cmd.txt",
            "manifest_file": run_dir / "manifest.json",
        },
    )
    monkeypatch.setattr(
        xcpd_module,
        "run_xcpd_preflight",
        lambda *a, **k: {"fmriprep_dir": str(tmp_path), "work_dir": str(tmp_path)},
    )
    monkeypatch.setattr(xcpd_module, "build_xcpd_command", lambda *a, **k: ["true"])
    monkeypatch.setattr(xcpd_module, "set_run_info", lambda *a, **k: None)
    monkeypatch.setattr(xcpd_module, "set_step_status", lambda *a, **k: None)
    monkeypatch.setattr(xcpd_module, "append_pipeline_log", lambda *a, **k: None)

    class _Process:
        pid = 4242

    monkeypatch.setattr(xcpd_module.subprocess, "Popen", lambda *a, **k: _Process())

    run_info = xcpd_module.start_xcpd_run(
        gate_project["config"], "fc", config_path=gate_project["config_path"]
    )
    assert run_info["fd_gate_approval_id"] == gate_project["record"]["approval_id"]
    assert run_info["fd_gate_payload_digest"]
    assert run_info["fd_gate_approved_by"] == "ann"
