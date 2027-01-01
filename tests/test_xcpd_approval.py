"""Focused tests for the XCP-D FD-gate approval and its persistence.

Everything lives in ``tmp_path``: no real project configuration, no real users
file, no real pipeline state and no cluster. The account layer is exercised
through a real users file written by ``utils.auth.create_user`` so the role
matrix is proven against the actual fresh-account loader.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import auth as auth_module  # noqa: E402
from utils import pipeline_state as state_module  # noqa: E402
from utils import xcpd_approval as approval  # noqa: E402
from utils.config import ConfigConflictError, load_config_document  # noqa: E402
from utils.xcpd_approval import (  # noqa: E402
    APPROVAL_KEY,
    APPROVAL_SCHEMA_VERSION,
    FD_GATE_FIELDS,
    FDGateApprovalError,
    FDGateApprovalLockedError,
    FDGateAuthorizationError,
    approve_fd_gate,
    canonical_fd_gate_payload,
    current_fd_gate_payload,
    fd_gate_config_updates,
    require_current_fd_gate,
    resolve_approver,
)

#: A sparse project document: templates are preserved, only the gate values
#: and the paths the state file needs are explicit.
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
  fc_gsr:
    fd_thresh: 0.35
    min_time: 250
  ec:
    fd_thresh: 0.5
    min_time: 300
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

#: Marker for "this test deliberately passes no displayed-document hash".
_UNSET = object()


def _write_config(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "bids").mkdir(parents=True, exist_ok=True)
    target = root / "project.yaml"
    target.write_text(SPARSE_RAW.format(root=root), encoding="utf-8")
    return target


def _auth(tmp_path: Path) -> dict:
    users = tmp_path / "auth" / "users.yaml"
    return {
        "users_file": str(users),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }


def _account(tmp_path: Path, username: str, role: str, projects=("longevity",)):
    auth = _auth(tmp_path)
    auth_module.create_user(
        auth,
        username=username,
        password="correct-horse-battery",
        role=role,
        projects=list(projects),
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


def _approve(
    tmp_path,
    config_path,
    *,
    username="ann",
    role="analyst",
    auth=None,
    values=None,
    audit=None,
    expected_sha256=_UNSET,
):
    if auth is None:
        auth = _account(tmp_path, username, role)
    if expected_sha256 is _UNSET:
        # Default: the document as it is on disk right now, which is what a page
        # would have displayed.
        expected_sha256 = load_config_document(config_path).sha256
    return approve_fd_gate(
        config_path=config_path,
        project_id="longevity",
        username=username,
        values=values or VALUES,
        expected_sha256=expected_sha256,
        auth=auth,
        audit=audit if audit is not None else _Recorder(),
    )


def _state_for(config_path: Path) -> dict:
    document = load_config_document(config_path)
    return state_module.load_pipeline_state(document.hydrated)


def _state_path(config_path: Path) -> Path:
    document = load_config_document(config_path)
    return state_module.get_pipeline_state_path(document.hydrated)


# ---------------------------------------------------------------------------
# Canonical payload
# ---------------------------------------------------------------------------


def test_canonical_payload_covers_every_execution_value():
    payload = canonical_fd_gate_payload(VALUES)
    assert set(payload) == set(FD_GATE_FIELDS)
    assert len(FD_GATE_FIELDS) == 8
    assert payload["xcpd.fc.fd_thresh"] == 0.25


def test_canonical_payload_is_a_numeric_roundtrip_not_a_float_compare():
    first = canonical_fd_gate_payload({**VALUES, "xcpd.fc.fd_thresh": 0.3})
    second = canonical_fd_gate_payload({**VALUES, "xcpd.fc.fd_thresh": "0.30"})
    third = canonical_fd_gate_payload({**VALUES, "xcpd.fc.fd_thresh": 0.1 + 0.2})
    assert first == second == third


def test_canonical_payload_rejects_missing_and_unknown_fields():
    incomplete = {k: v for k, v in VALUES.items() if k != "xcpd.ec.min_time"}
    with pytest.raises(FDGateApprovalError):
        canonical_fd_gate_payload(incomplete)
    with pytest.raises(FDGateApprovalError):
        canonical_fd_gate_payload({**VALUES, "xcpd.ec.dummy_scans": 0})


def test_current_payload_reads_the_active_configuration(tmp_path):
    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    payload = current_fd_gate_payload(document.hydrated)
    assert payload["xcpd.fc.fd_thresh"] == 0.3
    assert payload["xcpd.fc_gsr.min_time"] == 250
    assert payload["subject_exclusion.min_scan_time"] == 100


def test_current_payload_fails_closed_on_a_missing_value(tmp_path):
    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    broken = json.loads(json.dumps(document.hydrated))
    del broken["xcpd"]["ec"]["min_time"]
    with pytest.raises(FDGateApprovalError):
        current_fd_gate_payload(broken)


def test_updates_are_explicit_and_keep_second_fields_integral():
    updates = fd_gate_config_updates(VALUES)
    assert set(updates) == set(FD_GATE_FIELDS)
    assert updates["xcpd.fc.min_time"] == 200
    assert isinstance(updates["xcpd.fc.min_time"], int)
    assert updates["xcpd.fc.fd_thresh"] == 0.25


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed"),
    [("admin", True), ("analyst", True), ("ra", False)],
)
def test_only_admin_and_analyst_may_approve(tmp_path, role, allowed):
    auth = _account(tmp_path, "user1", role)
    if allowed:
        approver = resolve_approver(auth, "user1", "longevity")
        assert approver["role"] == role
    else:
        with pytest.raises(FDGateAuthorizationError):
            resolve_approver(auth, "user1", "longevity")


def test_unknown_disabled_and_nonmember_accounts_are_denied(tmp_path):
    auth = _account(tmp_path, "ann", "analyst")
    with pytest.raises(FDGateAuthorizationError):
        resolve_approver(auth, "nobody", "longevity")

    auth_module.set_disabled(auth, "ann", True)
    with pytest.raises(FDGateAuthorizationError):
        resolve_approver(auth, "ann", "longevity")

    auth_module.set_disabled(auth, "ann", False)
    auth_module.set_projects(auth, "ann", ["other-project"])
    with pytest.raises(FDGateAuthorizationError):
        resolve_approver(auth, "ann", "longevity")


def test_a_denied_account_writes_nothing(tmp_path):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    auth = _account(tmp_path, "ray", "ra")
    audit = _Recorder()
    with pytest.raises(FDGateAuthorizationError):
        _approve(tmp_path, config_path, username="ray", auth=auth, audit=audit)
    assert config_path.read_bytes() == before
    assert not _state_path(config_path).exists()
    assert audit.events == []


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


def test_approval_writes_all_eight_values_in_one_patch(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    expected_before = load_config_document(config_path).sha256
    calls = []
    real_patch = approval.patch_config

    def _spy(path, updates, expected_sha256, timeout=None, **kwargs):
        calls.append((Path(path), dict(updates), expected_sha256))
        return real_patch(path, updates, expected_sha256, timeout=timeout, **kwargs)

    monkeypatch.setattr(approval, "patch_config", _spy)
    record = _approve(tmp_path, config_path)

    assert len(calls) == 1
    written_path, updates, expected = calls[0]
    assert written_path == config_path
    assert set(updates) == set(FD_GATE_FIELDS)
    assert expected == expected_before
    assert record["payload"] == canonical_fd_gate_payload(VALUES)

    reloaded = load_config_document(config_path)
    assert current_fd_gate_payload(reloaded.hydrated) == canonical_fd_gate_payload(VALUES)
    # Nothing unrelated from the hydrated configuration reached the file.
    assert reloaded.raw["unrelated"] == {"keep": True}
    assert "paths" in reloaded.raw and "derivatives_dir" not in reloaded.raw["paths"]


def test_approval_records_lineage_and_one_state_commit(tmp_path):
    config_path = _write_config(tmp_path)
    writes = []
    real_write = state_module.atomic_write_json

    def _spy(path, payload, mode=0o664):
        writes.append(Path(path))
        return real_write(path, payload, mode=mode)

    state_module.atomic_write_json = _spy
    try:
        record = _approve(tmp_path, config_path)
    finally:
        state_module.atomic_write_json = real_write

    assert len(writes) == 1, "approval must produce exactly one state write"

    state = _state_for(config_path)
    stored = state["approvals"][APPROVAL_KEY]
    assert stored["approved"] is True
    assert stored["schema_version"] == APPROVAL_SCHEMA_VERSION
    assert stored["approval_id"] == record["approval_id"]
    assert stored["approved_by"] == "ann"
    assert stored["approved_role"] == "analyst"
    assert stored["approved_at"].endswith("+00:00")
    assert stored["payload"] == canonical_fd_gate_payload(VALUES)
    assert stored["config_path"] == str(config_path)
    assert stored["config_sha256_before"] and stored["config_sha256_after"]
    assert state["steps"]["fd_gate"]["status"] == "completed"
    log_entries = [e for e in state["log"] if e.get("event") == "fd_gate_approved"]
    assert len(log_entries) == 1
    assert log_entries[0]["approval_id"] == record["approval_id"]


def test_audit_records_intent_before_and_success_after(tmp_path):
    config_path = _write_config(tmp_path)
    payload_before = current_fd_gate_payload(load_config_document(config_path).hydrated)
    audit = _Recorder()
    record = _approve(tmp_path, config_path, audit=audit)

    assert audit.names() == [
        "xcpd_fd_gate_approval_intent",
        "xcpd_fd_gate_approval_succeeded",
    ]
    intent = audit.events[0][1]
    assert intent["username"] == "ann"
    assert intent["role"] == "analyst"
    assert intent["project"] == "longevity"
    assert intent["approval_id"] == record["approval_id"]
    assert intent["payload_before"] == payload_before
    assert intent["payload_requested"] == canonical_fd_gate_payload(VALUES)
    assert intent["config_sha256"]
    success = audit.events[1][1]
    assert success["payload"] == canonical_fd_gate_payload(VALUES)


def test_the_real_audit_sink_records_the_intent_and_the_success(tmp_path):
    config_path = _write_config(tmp_path)
    auth = _account(tmp_path, "ann", "analyst")
    approve_fd_gate(
        config_path=config_path,
        project_id="longevity",
        username="ann",
        values=VALUES,
        expected_sha256=load_config_document(config_path).sha256,
        auth=auth,
    )
    audit_path = Path(auth["users_file"]).resolve().parent.parent / "audit" / "auth.jsonl"
    events = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    names = [event["event"] for event in events]
    assert "xcpd_fd_gate_approval_intent" in names
    assert "xcpd_fd_gate_approval_succeeded" in names
    assert names.index("xcpd_fd_gate_approval_intent") < names.index(
        "xcpd_fd_gate_approval_succeeded"
    )


def test_intent_audit_failure_writes_nothing(tmp_path):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    audit = _Recorder(fail_on="xcpd_fd_gate_approval_intent")
    with pytest.raises(OSError):
        _approve(tmp_path, config_path, audit=audit)
    assert config_path.read_bytes() == before
    assert not _state_path(config_path).exists()


def test_a_configuration_failure_leaves_everything_untouched(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    audit = _Recorder()

    def _conflict(*args, **kwargs):
        raise ConfigConflictError("changed on disk")

    monkeypatch.setattr(approval, "patch_config", _conflict)
    with pytest.raises(FDGateApprovalError):
        _approve(tmp_path, config_path, audit=audit)

    assert config_path.read_bytes() == before
    assert not _state_path(config_path).exists()
    assert audit.names()[-1] == "xcpd_fd_gate_approval_failed"
    assert audit.events[-1][1]["rolled_back"] is True


def test_state_failure_rolls_the_configuration_back(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    audit = _Recorder()

    def _boom(*args, **kwargs):
        raise OSError("state disk full")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)
    with pytest.raises(OSError):
        _approve(tmp_path, config_path, audit=audit)

    assert config_path.read_bytes() == before
    assert audit.names()[-1] == "xcpd_fd_gate_approval_failed"
    assert audit.events[-1][1]["rolled_back"] is True


def test_success_audit_failure_rolls_everything_back(tmp_path):
    config_path = _write_config(tmp_path)
    before_config = config_path.read_bytes()
    audit = _Recorder(fail_on="xcpd_fd_gate_approval_succeeded")
    with pytest.raises(OSError):
        _approve(tmp_path, config_path, audit=audit)

    assert config_path.read_bytes() == before_config
    state = _state_for(config_path)
    assert not state["approvals"][APPROVAL_KEY].get("approved")


def test_rollback_failure_fails_locked_with_recovery_text(tmp_path, monkeypatch):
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
    assert ".bak" in str(excinfo.value)
    assert "approve the gate again" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Displayed-document baseline (review finding 2)
# ---------------------------------------------------------------------------


def test_approval_requires_the_displayed_document_hash(tmp_path):
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()
    audit = _Recorder()
    with pytest.raises(FDGateApprovalError) as excinfo:
        _approve(tmp_path, config_path, expected_sha256=None, audit=audit)
    assert "displayed" in str(excinfo.value)
    assert config_path.read_bytes() == before
    assert not _state_path(config_path).exists()


def test_a_change_after_display_refuses_and_never_reverts(tmp_path):
    """Review reproduction: FC-GSR changes on disk after the form was shown."""
    config_path = _write_config(tmp_path)
    displayed = load_config_document(config_path)
    displayed_payload = current_fd_gate_payload(displayed.hydrated)

    # Somebody else edits the FC+GSR thresholds while the form is on screen.
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    raw["xcpd"]["fc_gsr"]["fd_thresh"] = 0.77
    raw["xcpd"]["fc_gsr"]["min_time"] = 260
    config_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    changed_bytes = config_path.read_bytes()

    audit = _Recorder()
    with pytest.raises(FDGateApprovalError) as excinfo:
        _approve(
            tmp_path,
            config_path,
            values=displayed_payload,
            expected_sha256=displayed.sha256,
            audit=audit,
        )

    assert "changed on disk" in str(excinfo.value)
    # The concurrent edit survives untouched and nothing was approved.
    assert config_path.read_bytes() == changed_bytes
    assert not _state_path(config_path).exists()
    assert audit.names()[-1] == "xcpd_fd_gate_approval_failed"


def test_the_approved_record_records_the_displayed_baseline(tmp_path):
    config_path = _write_config(tmp_path)
    displayed_sha = load_config_document(config_path).sha256
    record = _approve(tmp_path, config_path, expected_sha256=displayed_sha)
    assert record["config_sha256_before"] == displayed_sha
    assert record["config_sha256_after"] != displayed_sha


# ---------------------------------------------------------------------------
# Rollback safety (review finding 4)
# ---------------------------------------------------------------------------


def test_rollback_never_overwrites_a_third_party_config_writer(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    audit = _Recorder()

    def _boom(*args, **kwargs):
        raise OSError("state disk full")

    monkeypatch.setattr(approval, "commit_gate_approval", _boom)

    real_restore = approval._restore_config_file

    def _third_party_then_restore(path, previous_bytes, expected_sha, **kwargs):
        # A third-party writer lands between our write and our rollback.
        path.write_text("third: party\n", encoding="utf-8")
        return real_restore(path, previous_bytes, expected_sha, **kwargs)

    monkeypatch.setattr(approval, "_restore_config_file", _third_party_then_restore)

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    assert config_path.read_text(encoding="utf-8") == "third: party\n"
    assert "configuration" in str(excinfo.value)


def test_rollback_never_overwrites_a_third_party_state_writer(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    audit = _Recorder(fail_on="xcpd_fd_gate_approval_succeeded")
    state_path = _state_path(config_path)

    real_restore = state_module.restore_pipeline_state_bytes

    def _third_party_then_restore(config, previous_bytes, expected_sha256, **kwargs):
        state_path.write_text('{"third": "party"}', encoding="utf-8")
        return real_restore(config, previous_bytes, expected_sha256, **kwargs)

    monkeypatch.setattr(
        approval, "restore_pipeline_state_bytes", _third_party_then_restore
    )

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    assert json.loads(state_path.read_text(encoding="utf-8")) == {"third": "party"}
    assert "pipeline state" in str(excinfo.value)


def test_the_state_snapshot_is_taken_inside_the_commit_lock(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    seen = {}
    real_commit = approval.commit_gate_approval

    def _spy(config, **kwargs):
        capture = kwargs.get("capture")
        result = real_commit(config, **kwargs)
        seen["capture"] = dict(capture or {})
        return result

    monkeypatch.setattr(approval, "commit_gate_approval", _spy)
    _approve(tmp_path, config_path)

    assert seen["capture"]["previous_bytes"] is None  # no state file existed
    assert seen["capture"]["written_sha256"]


# ---------------------------------------------------------------------------
# Bounded audit lock (review finding 5)
# ---------------------------------------------------------------------------


def test_the_audit_lock_is_bounded_and_never_blocks_forever(tmp_path):
    auth = _account(tmp_path, "ann", "analyst")
    audit_path = Path(auth["users_file"]).resolve().parent.parent / "audit" / "auth.jsonl"
    lock_path = audit_path.with_suffix(".lock")

    with state_module.file_lock(lock_path):
        with pytest.raises(TimeoutError):
            auth_module.audit_event(auth, "xcpd_fd_gate_approval_intent", timeout=0.2)


def test_approval_passes_a_bounded_audit_timeout(tmp_path):
    config_path = _write_config(tmp_path)
    seen = []
    audit = _Recorder()

    def _spy(auth, event, **fields):
        seen.append(fields.get("timeout"))
        audit(auth, event, **fields)

    _approve(tmp_path, config_path, audit=_spy)
    assert seen and all(timeout == approval.DEFAULT_CONFIG_TIMEOUT for timeout in seen)


# ---------------------------------------------------------------------------
# Corrupt state (review finding 6)
# ---------------------------------------------------------------------------


def test_a_corrupt_state_file_is_an_actionable_gate_error(tmp_path):
    config_path = _write_config(tmp_path)
    state_path = _state_path(config_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{not json", encoding="utf-8")

    document = load_config_document(config_path)
    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)
    assert "could not be read" in str(excinfo.value)


def test_a_non_mapping_state_file_is_an_actionable_gate_error(tmp_path):
    config_path = _write_config(tmp_path)
    state_path = _state_path(config_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text('["not", "an", "object"]', encoding="utf-8")

    document = load_config_document(config_path)
    with pytest.raises(FDGateApprovalError):
        require_current_fd_gate(document.hydrated, config_path=config_path)


def test_a_non_mapping_approval_record_is_an_actionable_gate_error(tmp_path):
    config_path = _write_config(tmp_path)
    state_path = _state_path(config_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"approvals": {"fd_gate": "yes"}}), encoding="utf-8"
    )

    document = load_config_document(config_path)
    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)
    assert "Re-approve" in str(excinfo.value)


def test_a_failure_right_after_the_state_write_never_reverts_the_config(
    tmp_path, monkeypatch
):
    """Failure injection in the post-write snapshot step of the state commit.

    The state write has already landed, so the approval must not be reported as
    reverted: the configuration keeps the approved values, the approval record
    stays in the state, and the caller gets a locked error whose recovery text
    says the two agree.
    """
    config_path = _write_config(tmp_path)
    audit = _Recorder()

    def _boom(_data):
        raise OSError("post-write digest read failed")

    monkeypatch.setattr(state_module, "sha256_bytes", _boom)

    with pytest.raises(FDGateApprovalLockedError) as excinfo:
        _approve(tmp_path, config_path, audit=audit)

    message = str(excinfo.value)
    assert "pipeline state" in message
    assert "left as written" in message

    state = _state_for(config_path)
    assert state["approvals"][APPROVAL_KEY]["approved"] is True
    assert current_fd_gate_payload(
        load_config_document(config_path).hydrated
    ) == canonical_fd_gate_payload(VALUES)

    failure = audit.events[-1][1]
    assert failure["state_left_approved"] is True
    assert failure["rolled_back"] is False


def test_the_approval_state_write_marker_is_set_before_the_digest(tmp_path, monkeypatch):
    """The 'written' marker must be visible even if the digest read fails."""
    config_path = _write_config(tmp_path)
    seen = {}

    real_commit = approval.commit_gate_approval

    def _spy(config, **kwargs):
        capture = kwargs.get("capture")
        try:
            return real_commit(config, **kwargs)
        finally:
            seen["capture"] = dict(capture or {})

    monkeypatch.setattr(approval, "commit_gate_approval", _spy)
    _approve(tmp_path, config_path)

    assert seen["capture"]["written"] is True
    assert seen["capture"]["written_sha256"]


# ---------------------------------------------------------------------------
# Wrong-shaped but parseable state (audit item m1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("section", "value"),
    [
        ("approvals", []),
        ("approvals", "approved"),
        ("steps", []),
        ("steps", {"fd_gate": None}),
        ("runs", {"xcpd_fc": "queued"}),
        ("thresholds", []),
        ("log", None),
        ("log", {}),
    ],
)
def test_a_wrong_shaped_section_is_an_actionable_error_not_an_attribute_error(
    tmp_path, section, value
):
    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    state_path = state_module.get_pipeline_state_path(document.hydrated)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({section: value}), encoding="utf-8")

    with pytest.raises(ValueError) as excinfo:
        state_module.load_pipeline_state(document.hydrated)
    message = str(excinfo.value)
    assert "wrong-shaped" in message
    assert "Repair or remove" in message

    # The gate turns the same file into an actionable approval error.
    with pytest.raises(FDGateApprovalError) as gate_exc:
        require_current_fd_gate(document.hydrated, config_path=config_path)
    assert "could not be read" in str(gate_exc.value)


def test_a_wrong_shaped_section_stops_the_page_without_a_traceback(tmp_path):
    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    state_path = state_module.get_pipeline_state_path(document.hydrated)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"approvals": []}), encoding="utf-8")

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "xcpd_page_shape_under_test",
        REPO_ROOT / "neuconn_app" / "pages_fmri" / "preprocessing" / "06_xcpd_pipeline.py",
    )
    page = importlib.util.module_from_spec(spec)
    sys.modules["xcpd_page_shape_under_test"] = page
    spec.loader.exec_module(page)

    class _SessionState(dict):
        def __getattr__(self, name):
            return self[name]

    class _StubStreamlit:
        def __init__(self):
            self.session_state = _SessionState({"config": document.hydrated})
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

    before = state_path.read_bytes()
    page.st = _StubStreamlit()

    def _forbid_refresh(*args, **kwargs):
        raise AssertionError("refresh_xcpd_run must not be called on corrupt state")

    page.refresh_xcpd_run = _forbid_refresh
    assert page.render() is None

    assert state_path.read_bytes() == before
    assert page.st.errors
    assert "could not be read" in page.st.errors[0]
    assert "Repair or remove" in page.st.errors[0]


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def test_require_current_gate_accepts_the_approved_values(tmp_path):
    config_path = _write_config(tmp_path)
    record = _approve(tmp_path, config_path)
    document = load_config_document(config_path)
    approval = require_current_fd_gate(document.hydrated, config_path=config_path)
    assert approval["approval_id"] == record["approval_id"]


def test_require_current_gate_rejects_a_legacy_approval(tmp_path):
    config_path = _write_config(tmp_path)
    document = load_config_document(config_path)
    state_path = state_module.get_pipeline_state_path(document.hydrated)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "approvals": {
                    "fd_gate": {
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
    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(document.hydrated, config_path=config_path)
    assert "Re-approve" in str(excinfo.value)


@pytest.mark.parametrize("field", list(FD_GATE_FIELDS))
def test_every_field_mismatch_invalidates_the_approval(tmp_path, field):
    config_path = _write_config(tmp_path)
    _approve(tmp_path, config_path)
    document = load_config_document(config_path)
    changed = json.loads(json.dumps(document.hydrated))
    node = changed
    parts = field.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = float(node[parts[-1]]) + 1.0

    with pytest.raises(FDGateApprovalError) as excinfo:
        require_current_fd_gate(changed, config_path=None)
    assert field in str(excinfo.value)


def test_an_unrelated_configuration_edit_does_not_invalidate(tmp_path):
    config_path = _write_config(tmp_path)
    _approve(tmp_path, config_path)
    document = load_config_document(config_path)
    raw = dict(document.raw)
    raw["unrelated"] = {"keep": False, "added": 1}
    config_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    reloaded = load_config_document(config_path)
    approval = require_current_fd_gate(reloaded.hydrated, config_path=config_path)
    assert approval["approved"] is True


def test_require_current_gate_rereads_the_active_target(tmp_path):
    config_path = _write_config(tmp_path)
    _approve(tmp_path, config_path)
    document = load_config_document(config_path)

    # A stale in-memory copy that still carries the approved values must not be
    # able to authorise a run after the file changed.
    stale = json.loads(json.dumps(document.hydrated))
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    raw["xcpd"]["ec"]["fd_thresh"] = 0.9
    config_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    with pytest.raises(FDGateApprovalError):
        require_current_fd_gate(stale, config_path=config_path)


def test_require_current_gate_ignores_a_stale_state_argument(tmp_path):
    config_path = _write_config(tmp_path)
    _approve(tmp_path, config_path)
    document = load_config_document(config_path)
    stale_state = {"approvals": {"fd_gate": {"approved": False}}}

    approval = require_current_fd_gate(
        document.hydrated, config_path=config_path, state=stale_state
    )
    assert approval["approved"] is True


def test_the_page_no_longer_writes_a_disconnected_per_user_config():
    """The hardcoded per-user target and the whole-hydrated writer are gone."""
    source = (
        REPO_ROOT / "neuconn_app" / "pages_fmri" / "preprocessing" / "06_xcpd_pipeline.py"
    ).read_text(encoding="utf-8")
    assert "neuconn_projects" not in source
    assert "save_config(" not in source
    assert "save_runtime_config" not in source
    assert "active_project_obj" in source
    assert "patch_config(" in source
