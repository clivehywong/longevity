"""Unit tests for the multi-file transaction journal.

Everything lives in ``tmp_path``. No real project configuration, no real users
file, no real pipeline state, no cluster and no real data.

What is proven
--------------
1. A journal records a pre-image and the digest a mutation will produce, and a
   record is replaced atomically, so it is never half-written.
2. Liveness is decided by an ``flock``, not by a PID: an abandoned record is
   stale, a held one is active, an unopenable lock fails closed, and the
   classification is deterministic.
3. Recovery holds the liveness lock for the whole recovery, so a concurrent
   recoverer is refused, appends no second audit record and recreates nothing.
4. A restore happens under the target file's own lock, re-reading and
   re-comparing inside it, so a racing writer is never overwritten.
5. Every step path, rename destination and audit path must be absolute and
   inside a declared anchor; relative paths, symlinks and escapes are refused
   at creation and at recovery, and recovery acts nowhere outside the anchors.
6. A record that already reached ``committed`` is retired, never undone, and
   a failure to retire it never rolls anything back.
7. Record fields are validated strictly: no ``bool("false")`` coercion, real
   booleans only, and digests must be 64 lowercase hex characters.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import txn_journal as journal_module  # noqa: E402
from utils.paths import atomic_write_bytes, sha256_bytes  # noqa: E402
from utils.txn_journal import (  # noqa: E402
    ACTION_ACTIVE,
    ACTION_COMMITTED,
    ACTION_GONE,
    ACTION_RECOVERY_REQUIRED,
    ACTION_UNSAFE,
    LOCK_FREE,
    LOCK_HELD,
    LOCK_UNOPENABLE,
    STATE_APPLIED,
    STATE_COMMITTED,
    STATE_INTENT,
    STATE_RECOVERY_REQUIRED,
    JournalError,
    TransactionJournal,
    journal_directory,
    journal_root,
    pending_journals,
    recover_journals,
    refuse_pending_journals,
    unresolved_outcomes,
)

KIND = "probe"


@pytest.fixture
def txn_dir(tmp_path: Path) -> Path:
    return journal_directory(tmp_path, KIND)


def _begin(txn_dir: Path, *, anchors=None, **kwargs) -> TransactionJournal:
    journal = TransactionJournal(
        txn_dir,
        kind=KIND,
        actor="ann",
        anchors=anchors if anchors is not None else [txn_dir.parent.parent],
        **kwargs,
    )
    journal.begin()
    return journal


def _abandon(journal: TransactionJournal) -> None:
    """Release the liveness lock without finishing, as a killed process would."""

    journal._release()


def _recover(txn_dir: Path, anchors=None, audit_path=None):
    return recover_journals(
        txn_dir,
        anchors=anchors if anchors is not None else [txn_dir.parent.parent],
        audit_path=audit_path,
    )


def _records(txn_dir: Path):
    if not txn_dir.exists():
        return []
    return sorted(entry.name for entry in txn_dir.iterdir() if entry.name.endswith(".json"))


# ---------------------------------------------------------------------------
# Layout and recording
# ---------------------------------------------------------------------------


def test_journal_layout_is_per_kind(tmp_path):
    assert journal_root(tmp_path) == tmp_path / "txn"
    assert journal_directory(tmp_path, KIND) == tmp_path / "txn" / KIND


def test_begin_writes_an_intent_record_and_takes_the_lock(txn_dir):
    journal = _begin(txn_dir)
    try:
        document = json.loads(journal.path.read_text(encoding="utf-8"))
        assert document["schema_version"] == 1
        assert document["state"] == STATE_INTENT
        assert document["steps"] == []
        assert document["anchors"] == [str(txn_dir.parent.parent.resolve())]
    finally:
        journal.finish("rolled_back")
    assert not journal.path.exists()


def test_record_write_captures_the_preimage_bytes_and_mode(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b'{"a": 1}')
    os.chmod(target, 0o640)
    journal = _begin(txn_dir)
    try:
        step = journal.record_write("doc", target)
        assert step.before_exists is True
        assert step.before_sha256 == sha256_bytes(b'{"a": 1}')
        assert step.before_mode == 0o640
        assert step.after_sha256 is None
    finally:
        journal.finish("rolled_back")


def test_record_write_captures_an_absent_preimage(txn_dir, tmp_path):
    target = tmp_path / "missing.json"
    journal = _begin(txn_dir)
    try:
        step = journal.record_write("doc", target)
        assert step.before_exists is False
        assert step.before_sha256 is None
        assert step.before_b64 is None
    finally:
        journal.finish("rolled_back")


def test_a_duplicate_step_name_is_refused(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"x")
    journal = _begin(txn_dir)
    try:
        journal.record_write("doc", target)
        with pytest.raises(JournalError):
            journal.record_write("doc", target)
    finally:
        journal.finish("rolled_back")


def test_marking_an_unknown_step_is_refused(txn_dir):
    journal = _begin(txn_dir)
    try:
        with pytest.raises(JournalError):
            journal.mark_applied("nope", None)
    finally:
        journal.finish("rolled_back")


def test_a_record_is_replaced_atomically(txn_dir, tmp_path, monkeypatch):
    """A record write must never leave a partially written journal on disk."""

    seen = []
    real = journal_module.atomic_write_json

    def _spy(path, payload, mode=0o664):
        seen.append(Path(path).read_bytes() if Path(path).exists() else None)
        return real(path, payload, mode=mode)

    monkeypatch.setattr(journal_module, "atomic_write_json", _spy)
    journal = _begin(txn_dir)
    try:
        journal.record_write("doc", tmp_path / "doc.json")
    finally:
        journal.finish("rolled_back")
    for snapshot in seen:
        if snapshot is not None:
            json.loads(snapshot.decode("utf-8"))


# ---------------------------------------------------------------------------
# Liveness
# ---------------------------------------------------------------------------


def test_a_held_lock_makes_the_record_active(txn_dir):
    journal = _begin(txn_dir)
    try:
        pending = pending_journals(txn_dir)
        assert len(pending) == 1
        assert pending[0].lock_state == LOCK_HELD
        assert pending[0].active is True
        outcomes = _recover(txn_dir)
        assert [outcome.action for outcome in outcomes] == [ACTION_ACTIVE]
        assert journal.path.exists(), "an active record must never be touched"
    finally:
        journal.finish("rolled_back")


def test_an_abandoned_record_is_stale(txn_dir):
    journal = _begin(txn_dir)
    _abandon(journal)
    pending = pending_journals(txn_dir)
    assert len(pending) == 1
    assert pending[0].lock_state == LOCK_FREE
    assert pending[0].active is False
    assert "stale" in pending[0].describe()


def test_an_unopenable_lock_fails_closed(txn_dir, monkeypatch):
    journal = _begin(txn_dir)
    _abandon(journal)

    def _boom(*args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(journal_module, "open", _boom, raising=False)
    pending = pending_journals(txn_dir)
    assert len(pending) == 1
    assert pending[0].lock_state == LOCK_UNOPENABLE
    assert pending[0].active is True, "an unopenable lock must never read as inactive"
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]
    assert journal.path.exists()


def test_pending_journals_never_creates_a_lock_file(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    (txn_dir / "abc.json").write_text("{}", encoding="utf-8")
    pending_journals(txn_dir)
    assert sorted(entry.name for entry in txn_dir.iterdir()) == ["abc.json"]


def test_pending_journals_covers_every_kind_under_the_shared_root(tmp_path):
    for kind in ("fd_gate_approval", "uncommit"):
        directory = journal_directory(tmp_path, kind)
        journal = TransactionJournal(
            directory, kind=kind, actor="ann", anchors=[tmp_path]
        )
        journal.begin()
        _abandon(journal)
    pending = pending_journals(journal_root(tmp_path))
    assert {entry.kind for entry in pending} == {"fd_gate_approval", "uncommit"}
    described = " ".join(
        f"{entry.describe()} — {entry.remedy()}" for entry in pending
    )
    assert "approve the FD gate again" in described
    assert "preview the uncommit again" in described
    # A message about one kind must never instruct the other kind's remedy.
    approval_entry = next(e for e in pending if e.kind == "fd_gate_approval")
    assert "preview the uncommit" not in approval_entry.remedy()
    uncommit_entry = next(e for e in pending if e.kind == "uncommit")
    assert "approve the FD gate" not in uncommit_entry.remedy()


def test_refuse_pending_journals_names_the_transaction(txn_dir):
    journal = _begin(txn_dir)
    _abandon(journal)
    with pytest.raises(JournalError) as excinfo:
        refuse_pending_journals(txn_dir, what="A probe")
    assert "did not finish" in str(excinfo.value)
    assert str(txn_dir) in str(excinfo.value)


def test_no_journal_means_no_refusal(txn_dir):
    refuse_pending_journals(txn_dir, what="A probe")


def test_retiring_a_record_also_drops_its_lock_file(txn_dir):
    journal = _begin(txn_dir)
    journal.finish("rolled_back")
    assert not journal.path.exists()
    assert not journal.lock_path.exists()


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def test_recovery_restores_a_write_that_landed(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert target.read_bytes() == b"before"
    assert _records(txn_dir) == []


def test_recovery_restores_a_write_whose_post_state_was_never_observed(
    txn_dir, tmp_path
):
    """A crash right after the write must still be recoverable."""

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_preimage(
        "doc", target, b"before", planned_after_sha256=sha256_bytes(b"after")
    )
    atomic_write_bytes(target, b"after", mode=0o600)
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert target.read_bytes() == b"before"


def test_recovery_removes_a_file_the_transaction_created(txn_dir, tmp_path):
    target = tmp_path / "new.json"
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"created", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"created"))
    _abandon(journal)

    _recover(txn_dir)
    assert not target.exists()


def test_recovery_restores_a_file_the_transaction_removed(txn_dir, tmp_path):
    target = tmp_path / "gone.json"
    target.write_bytes(b"kept")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    target.unlink()
    journal.mark_applied("doc", None, after_exists=False)
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert target.read_bytes() == b"kept"


def test_recovery_never_overwrites_a_third_party_change(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    target.write_bytes(b"third party")

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_RECOVERY_REQUIRED]
    assert target.read_bytes() == b"third party"
    assert journal.path.exists(), "an unresolved record must keep blocking"
    document = json.loads(journal.path.read_text(encoding="utf-8"))
    assert document["state"] == STATE_RECOVERY_REQUIRED
    assert unresolved_outcomes(outcomes)


def test_recovery_never_overwrites_an_unknown_post_state(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"something else", mode=0o600)
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_RECOVERY_REQUIRED]
    assert target.read_bytes() == b"something else"


def test_recovery_restores_a_rename(txn_dir, tmp_path):
    src = tmp_path / "src"
    dest = tmp_path / "dest"
    src.mkdir()
    journal = _begin(txn_dir)
    journal.record_rename("move", src, dest)
    os.rename(src, dest)
    journal.mark_applied("move", None)
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert src.exists() and not dest.exists()


def test_recovery_leaves_an_ambiguous_rename_alone(txn_dir, tmp_path):
    src = tmp_path / "src"
    dest = tmp_path / "dest"
    src.mkdir()
    journal = _begin(txn_dir)
    journal.record_rename("move", src, dest)
    os.rename(src, dest)
    journal.mark_applied("move", None)
    _abandon(journal)
    src.mkdir()

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_RECOVERY_REQUIRED]
    assert src.exists() and dest.exists()


def test_recovery_is_idempotent(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    first = _recover(txn_dir)
    second = _recover(txn_dir)
    assert [outcome.action for outcome in first] == ["rolled_back"]
    assert second == []
    assert target.read_bytes() == b"before"


def test_a_committed_record_is_retired_and_never_undone(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    journal.mark_committed()
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_COMMITTED]
    assert target.read_bytes() == b"after"
    assert _records(txn_dir) == []


def test_steps_are_undone_in_reverse_order(txn_dir, tmp_path):
    first = tmp_path / "one.json"
    second = tmp_path / "two.json"
    first.write_bytes(b"one-before")
    second.write_bytes(b"two-before")
    journal = _begin(txn_dir)
    journal.record_write("one", first)
    journal.record_write("two", second)
    atomic_write_bytes(first, b"one-after", mode=0o600)
    atomic_write_bytes(second, b"two-after", mode=0o600)
    journal.mark_applied("one", sha256_bytes(b"one-after"))
    journal.mark_applied("two", sha256_bytes(b"two-after"))
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [entry["name"] for entry in outcomes[0].step_results] == ["two", "one"]
    assert first.read_bytes() == b"one-before"
    assert second.read_bytes() == b"two-before"


def test_an_unreadable_record_is_reported_and_left_alone(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "broken.json"
    record.write_text("{not json", encoding="utf-8")

    pending = pending_journals(txn_dir)
    assert len(pending) == 1
    assert pending[0].problem is not None

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]
    assert record.exists(), "an unreadable record must never be deleted"
    assert unresolved_outcomes(outcomes)


def test_a_record_with_a_foreign_schema_version_is_refused(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "old.json"
    record.write_text(json.dumps({"schema_version": 99, "txn_id": "x"}), encoding="utf-8")
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]
    assert record.exists()


def test_recovery_appends_a_truthful_audit_record(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    journal = _begin(
        txn_dir,
        detail={
            "audit_path": str(audit),
            "recovery_audit_event": "probe_recovered",
            "project_id": "longevity",
            "approval_id": "abc123",
            "job_id": "job-1",
            "subject": "sub-902",
            "session": "ses-01",
        },
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    _recover(txn_dir, audit_path=str(audit))
    record = json.loads(audit.read_text(encoding="utf-8").strip())
    # Schema: the event, a timestamp and the provenance that survives the
    # record's deletion.
    assert record["event"] == "probe_recovered"
    assert record["timestamp"].endswith("+00:00")
    assert record["recovered_at"].endswith("+00:00")
    assert record["action"] == "rolled_back"
    assert record["project_id"] == "longevity"
    assert record["approval_id"] == "abc123"
    assert record["job_id"] == "job-1"
    assert record["subject"] == "sub-902"
    assert record["session"] == "ses-01"
    assert record["txn_id"]
    assert record["actor"] == "ann"
    assert record["steps"]
    # The record itself is gone, so the audit line is the only lineage left.
    assert _records(txn_dir) == []


def test_the_recovery_audit_record_omits_absent_provenance(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    journal = _begin(
        txn_dir,
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    _recover(txn_dir, audit_path=str(audit))
    record = json.loads(audit.read_text(encoding="utf-8").strip())
    assert "project_id" not in record
    assert "approval_id" not in record
    assert record["timestamp"]


def test_recovery_never_appends_to_a_path_that_is_not_its_own_audit_log(
    txn_dir, tmp_path
):
    """A hostile record must not redirect the recovery append at the config."""

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    config = tmp_path / "project.yaml"
    config.write_text("a: 1\n", encoding="utf-8")
    real_audit = tmp_path / "real-audit.jsonl"

    # An intent record with no steps whose audit_path is the configuration file.
    _hostile_record(
        txn_dir,
        [],
        anchors=[str(tmp_path)],
    )
    record = txn_dir / "hostile.json"
    document = json.loads(record.read_text(encoding="utf-8"))
    document["detail"] = {
        "audit_path": str(config),
        "recovery_audit_event": "probe_recovered",
    }
    record.write_text(json.dumps(document), encoding="utf-8")

    outcomes = _recover(txn_dir, anchors=[tmp_path], audit_path=str(real_audit))
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert any(
        "not this recoverer's own audit log" in problem
        for problem in outcomes[0].problems
    )
    assert config.read_text(encoding="utf-8") == "a: 1\n", (
        "the configuration file must never receive a recovery audit record"
    )
    assert not real_audit.exists()


def test_recovery_never_appends_to_one_of_its_own_step_targets(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(
        txn_dir,
        detail={
            "audit_path": str(target),
            "recovery_audit_event": "probe_recovered",
        },
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir, audit_path=str(target))
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert any(
        "own targets" in problem for problem in outcomes[0].problems
    )
    assert target.read_bytes() == b"before"


def test_a_truncated_audit_tail_is_reported_and_never_rewritten(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    audit.write_text('{"event": "x"}\n{"event": "trunc', encoding="utf-8")
    before = audit.read_bytes()
    journal = _begin(txn_dir, detail={"audit_path": str(audit)})
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert any("partial line" in problem for problem in outcomes[0].problems)
    assert audit.read_bytes().startswith(before)


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_a_second_recoverer_is_refused_and_appends_no_second_audit(txn_dir, tmp_path):
    """The liveness lock is held for the whole recovery, not just the probe."""

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    journal = _begin(
        txn_dir,
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    gate = threading.Event()
    release = threading.Event()
    real_undo = journal_module._undo_write

    def _blocking_undo(step, anchors, timeout, prior_states=()):
        gate.set()
        release.wait(timeout=10)
        return real_undo(step, anchors, timeout, prior_states)

    journal_module._undo_write = _blocking_undo
    results = {}

    def _first():
        results["first"] = _recover(txn_dir, audit_path=str(audit))

    try:
        worker = threading.Thread(target=_first)
        worker.start()
        assert gate.wait(timeout=10)
        # A second recoverer arrives while the first holds the lock.
        results["second"] = _recover(txn_dir, audit_path=str(audit))
        release.set()
        worker.join(timeout=20)
    finally:
        journal_module._undo_write = real_undo

    assert [outcome.action for outcome in results["first"]] == ["rolled_back"]
    assert [outcome.action for outcome in results["second"]] == [ACTION_ACTIVE]
    assert target.read_bytes() == b"before"
    assert _records(txn_dir) == [], "a retired record must not be recreated"
    assert len(audit.read_text(encoding="utf-8").strip().splitlines()) == 1


def test_a_writer_during_recovery_is_never_overwritten(txn_dir, tmp_path):
    """A cooperating writer that lands inside the target lock wins."""

    from utils.paths import file_lock

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    real_undo = journal_module._undo_write
    seen = {}

    def _writer_then_undo(step, anchors, timeout, prior_states=()):
        # Simulate a cooperating writer that changes the file and then releases
        # before the recoverer re-reads inside the target's own lock.
        with file_lock(target.with_name(target.name + ".lock"), timeout_seconds=timeout):
            atomic_write_bytes(target, b"cooperating writer", mode=0o600)
        seen["called"] = True
        return real_undo(step, anchors, timeout, prior_states)

    journal_module._undo_write = _writer_then_undo
    try:
        outcomes = _recover(txn_dir)
    finally:
        journal_module._undo_write = real_undo

    assert seen["called"]
    assert [outcome.action for outcome in outcomes] == [ACTION_RECOVERY_REQUIRED]
    assert target.read_bytes() == b"cooperating writer"


def test_a_recoverer_that_finds_the_record_gone_does_not_recreate_it(txn_dir, tmp_path):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "gone.json"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "txn_id": "abc",
                "kind": KIND,
                "actor": "ann",
                "state": STATE_INTENT,
                "anchors": [str(txn_dir.parent.parent.resolve())],
                "detail": {},
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    real_recover = journal_module._recover_one

    def _delete_then_recover(path, anchors, audit_path, timeout):
        path.unlink()
        return real_recover(path, anchors, audit_path, timeout)

    journal_module._recover_one = _delete_then_recover
    try:
        outcomes = _recover(txn_dir)
    finally:
        journal_module._recover_one = real_recover

    assert [outcome.action for outcome in outcomes] == [ACTION_GONE]
    assert _records(txn_dir) == []


def test_a_recoverer_that_locks_after_retirement_leaves_no_orphan_lock(txn_dir):
    """The retirement gap must not leave a freshly created lock file behind."""

    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "retired.json"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "txn_id": "retired",
                "kind": KIND,
                "actor": "ann",
                "state": STATE_INTENT,
                "anchors": [str(txn_dir.parent.parent.resolve())],
                "detail": {},
                "steps": [],
            }
        ),
        encoding="utf-8",
    )

    real_record_paths = journal_module._record_paths

    def _retire_then_list(directory):
        # Another recoverer retires the record **and** its lock file between
        # this recoverer's listing and its own lock acquisition.
        paths = real_record_paths(directory)
        for path in paths:
            path.unlink()
            try:
                path.with_name(path.name + ".lock").unlink()
            except FileNotFoundError:
                pass
        return paths

    journal_module._record_paths = _retire_then_list
    try:
        outcomes = _recover(txn_dir)
    finally:
        journal_module._record_paths = real_record_paths

    assert [outcome.action for outcome in outcomes] == [ACTION_GONE]
    assert sorted(entry.name for entry in txn_dir.iterdir()) == [], (
        "a recoverer that took the lock after retirement must not leave an "
        "orphan lock file behind"
    )


def test_a_record_anchor_the_recoverer_was_not_given_is_not_a_refusal(txn_dir, tmp_path):
    """The audit directory may legitimately sit outside the recoverer's roots."""

    steps_dir = tmp_path / "steps"
    steps_dir.mkdir()
    target = steps_dir / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "elsewhere" / "audit.jsonl"
    journal = _begin(
        txn_dir,
        anchors=[tmp_path],
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    # The record declares the audit directory as an anchor; this recoverer was
    # given only the steps directory. That is not a reason to refuse the steps,
    # and no audit line is written outside the recoverer's own anchors.
    outcomes = _recover(txn_dir, anchors=[steps_dir])
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert target.read_bytes() == b"before"
    assert not audit.exists()
    assert any("audit" in problem for problem in outcomes[0].problems)


def test_a_step_outside_the_recoverers_anchors_is_refused(txn_dir, tmp_path):
    """The recoverer's own anchors still bound every target it may touch."""

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir, anchors=[tmp_path])
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir, anchors=[tmp_path / "unrelated"])
    assert [outcome.action for outcome in outcomes] == [ACTION_UNSAFE]
    assert target.read_bytes() == b"after", "nothing outside the anchors may be touched"
    assert journal.path.exists()


# ---------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------


def test_a_relative_step_path_is_refused(txn_dir, tmp_path):
    journal = _begin(txn_dir)
    try:
        with pytest.raises(JournalError) as excinfo:
            journal.record_write("doc", "relative/doc.json")
        assert "absolute" in str(excinfo.value)
    finally:
        journal.finish("rolled_back")


def test_a_step_path_outside_every_anchor_is_refused(txn_dir, tmp_path):
    outside = tmp_path.parent / "outside.json"
    journal = _begin(txn_dir)
    try:
        with pytest.raises(JournalError) as excinfo:
            journal.record_write("doc", outside)
        assert "escapes every declared anchor" in str(excinfo.value)
    finally:
        journal.finish("rolled_back")


def test_a_symlinked_step_path_is_refused(txn_dir, tmp_path):
    real = tmp_path / "real.json"
    real.write_bytes(b"x")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    journal = _begin(txn_dir)
    try:
        with pytest.raises(JournalError) as excinfo:
            journal.record_write("doc", link)
        assert "symbolic link" in str(excinfo.value)
    finally:
        journal.finish("rolled_back")


def test_a_rename_destination_outside_the_anchor_is_refused(txn_dir, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    journal = _begin(txn_dir)
    try:
        with pytest.raises(JournalError):
            journal.record_rename("move", src, tmp_path.parent / "elsewhere")
    finally:
        journal.finish("rolled_back")


def test_an_audit_path_outside_the_anchor_is_refused(txn_dir, tmp_path):
    with pytest.raises(JournalError) as excinfo:
        TransactionJournal(
            txn_dir,
            kind=KIND,
            actor="ann",
            anchors=[tmp_path],
            detail={"audit_path": str(tmp_path.parent / "audit.jsonl")},
        )
    assert "escapes every declared anchor" in str(excinfo.value)


def test_recovery_refuses_a_record_whose_anchor_is_outside_the_recoverers(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir, anchors=[tmp_path])
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir, anchors=[tmp_path / "unrelated"])
    assert [outcome.action for outcome in outcomes] == [ACTION_UNSAFE]
    assert target.read_bytes() == b"after", "nothing outside the anchors may be touched"
    assert journal.path.exists()


def test_a_second_recoverer_appends_no_duplicate_audit_and_leaves_no_orphan_lock(
    txn_dir, tmp_path
):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    journal = _begin(
        txn_dir,
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    results = {}
    barrier = threading.Barrier(2)

    def _recover_once(name):
        barrier.wait(timeout=10)
        results[name] = _recover(txn_dir, audit_path=str(audit))

    workers = [
        threading.Thread(target=_recover_once, args=("a",)),
        threading.Thread(target=_recover_once, args=("b",)),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    actions = sorted(
        outcome.action for outcomes in results.values() for outcome in outcomes
    )
    assert actions in (
        ["active", "rolled_back"],
        ["rolled_back"],
        ["gone", "rolled_back"],
    ), actions
    assert target.read_bytes() == b"before"
    assert sorted(entry.name for entry in txn_dir.iterdir()) == [], (
        "no record and no orphan lock file may remain"
    )
    lines = [
        line
        for line in audit.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 1, "exactly one recovery audit record"


def _hostile_record(txn_dir: Path, steps, *, anchors=None) -> Path:
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "hostile.json"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "txn_id": "hostile",
                "kind": KIND,
                "actor": "mallory",
                "state": STATE_APPLIED,
                "anchors": anchors or [str(txn_dir.parent.parent.resolve())],
                "detail": {},
                "steps": steps,
            }
        ),
        encoding="utf-8",
    )
    return record


def test_a_hostile_delete_step_outside_the_anchor_touches_nothing(txn_dir, tmp_path):
    victim = tmp_path.parent / "victim.json"
    victim.write_bytes(b"precious")
    _hostile_record(
        txn_dir,
        [
            {
                "name": "delete",
                "kind": "write",
                "path": str(victim),
                "before_exists": False,
                "before_sha256": None,
                "before_b64": None,
                "before_mode": None,
                "after_sha256": sha256_bytes(b"precious"),
                "after_exists": True,
                "applied": True,
                "lock_path": None,
            }
        ],
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_UNSAFE]
    assert victim.read_bytes() == b"precious"


def test_a_hostile_relative_delete_step_is_refused(txn_dir, tmp_path):
    _hostile_record(
        txn_dir,
        [
            {
                "name": "delete",
                "kind": "write",
                "path": "../../etc/passwd",
                "before_exists": False,
                "before_sha256": None,
                "before_b64": None,
                "before_mode": None,
                "after_sha256": sha256_bytes(b"x"),
                "after_exists": True,
                "applied": True,
                "lock_path": None,
            }
        ],
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_UNSAFE]


def test_a_hostile_rename_outside_the_anchor_is_refused(txn_dir, tmp_path):
    outside_src = tmp_path.parent / "outside-src"
    outside_src.mkdir(exist_ok=True)
    inside_dest = tmp_path / "inside"
    _hostile_record(
        txn_dir,
        [
            {
                "name": "move",
                "kind": "rename",
                "path": str(outside_src),
                "dest": str(inside_dest),
                "before_exists": True,
                "before_sha256": None,
                "before_b64": None,
                "before_mode": None,
                "after_sha256": None,
                "after_exists": None,
                "applied": True,
                "lock_path": None,
            }
        ],
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == [ACTION_UNSAFE]
    assert outside_src.exists() and not inside_dest.exists()


def test_a_hostile_audit_path_outside_the_anchor_is_refused(txn_dir, tmp_path):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    journal = _begin(txn_dir)
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    document = json.loads(journal.path.read_text(encoding="utf-8"))
    document["detail"] = {
        "audit_path": str(tmp_path.parent / "elsewhere.jsonl"),
        "recovery_audit_event": "probe_recovered",
    }
    journal.path.write_text(json.dumps(document), encoding="utf-8")

    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["rolled_back"]
    assert any("audit" in problem for problem in outcomes[0].problems)
    assert not (tmp_path.parent / "elsewhere.jsonl").exists()


# ---------------------------------------------------------------------------
# Strict record validation
# ---------------------------------------------------------------------------


def _record_with_step(txn_dir: Path, step_overrides: dict) -> Path:
    step = {
        "name": "doc",
        "kind": "write",
        "path": str(txn_dir.parent / "doc.json"),
        "before_exists": True,
        "before_sha256": sha256_bytes(b"before"),
        "before_b64": "YmVmb3Jl",
        "before_mode": 0o600,
        "after_sha256": None,
        "after_exists": None,
        "applied": True,
        "lock_path": None,
    }
    step.update(step_overrides)
    return _hostile_record(txn_dir, [step])


@pytest.mark.parametrize(
    "field,value",
    [
        ("before_exists", "false"),
        ("before_exists", 1),
        ("after_exists", "false"),
        ("applied", "true"),
        ("applied", 0),
    ],
)
def test_a_non_boolean_flag_is_refused_not_coerced(txn_dir, field, value):
    _record_with_step(txn_dir, {field: value})
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]
    assert any("boolean" in problem for problem in outcomes[0].problems)


@pytest.mark.parametrize(
    "value", ["", "abc", "Z" * 64, "0" * 63, "0" * 65, 1, True]
)
def test_a_malformed_digest_is_refused(txn_dir, value):
    _record_with_step(txn_dir, {"before_sha256": value})
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_a_boolean_schema_version_is_refused(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "boolversion.json"
    record.write_text(
        json.dumps({"schema_version": True, "txn_id": "x", "kind": KIND}),
        encoding="utf-8",
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_an_unknown_state_is_refused(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "badstate.json"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "txn_id": "x",
                "kind": KIND,
                "actor": "ann",
                "state": "almost_done",
                "anchors": [str(txn_dir.parent.parent.resolve())],
                "detail": {},
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_a_transaction_id_that_is_not_a_token_is_refused(txn_dir):
    txn_dir.mkdir(parents=True, exist_ok=True)
    record = txn_dir / "badid.json"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "txn_id": "../../etc/passwd",
                "kind": KIND,
                "actor": "ann",
                "state": STATE_INTENT,
                "anchors": [str(txn_dir.parent.parent.resolve())],
                "detail": {},
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_a_boolean_permission_mode_is_refused(txn_dir):
    _record_with_step(txn_dir, {"before_mode": True})
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_a_write_step_carrying_a_destination_is_refused(txn_dir):
    _record_with_step(txn_dir, {"dest": str(txn_dir.parent / "x")})
    outcomes = _recover(txn_dir)
    assert [outcome.action for outcome in outcomes] == ["unreadable"]


def test_a_repeated_audit_path_problem_is_reported_once(txn_dir, tmp_path):
    """One recovery outcome must not repeat the same problem line."""

    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    journal = _begin(
        txn_dir,
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    # The recoverer has no audit log of its own, so both the tail check and the
    # append reject the record's path. The outcome must say so once.
    outcomes = _recover(txn_dir, audit_path=None)
    problems = outcomes[0].problems
    assert len(problems) == len(set(problems)), problems
    assert any("audit log" in problem for problem in problems)


def test_a_recoverer_with_its_own_audit_log_reports_the_tail_problem_once(
    txn_dir, tmp_path
):
    target = tmp_path / "doc.json"
    target.write_bytes(b"before")
    audit = tmp_path / "audit.jsonl"
    audit.write_text('{"event": "x"}\n{"event": "trunc', encoding="utf-8")
    journal = _begin(
        txn_dir,
        detail={"audit_path": str(audit), "recovery_audit_event": "probe_recovered"},
    )
    journal.record_write("doc", target)
    atomic_write_bytes(target, b"after", mode=0o600)
    journal.mark_applied("doc", sha256_bytes(b"after"))
    _abandon(journal)

    outcomes = _recover(txn_dir, audit_path=str(audit))
    problems = outcomes[0].problems
    assert len(problems) == len(set(problems)), problems
    assert sum(1 for problem in problems if "partial line" in problem) == 1
