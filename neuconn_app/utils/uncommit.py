"""Guarded, reversible uncommit of a committed ingest session.

**Journal.** An uncommit spans eight mutations across several files plus two
audit appends. Each individual write or rename is atomic, but the sequence is
not, so :func:`apply_uncommit` keeps a write-ahead journal under
``<project root>/.neuconn/txn/`` (:mod:`utils.txn_journal`). Every step records
its pre-image and the digest it will produce, so a process killed between two of
them leaves a detectable, deterministically recoverable record instead of a
silently half-moved session. :func:`plan_uncommit` and :func:`apply_uncommit`
recover a stale journal first and refuse while one is unresolved.

This is still **best effort, not crash-atomic**: the journal makes an
interruption visible and recoverable, it does not prevent it. Recovery always
rolls back, never forward-completes, and never overwrites or deletes a file
whose content it cannot prove this transaction produced.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .auth import (
    DEFAULT_AUDIT_LOCK_TIMEOUT,
    can_access_project,
    current_account,
)
from .identity_history import history_path, load_identity_history
from .ingest_jobs import load_job, save_job, update_job
from .paths import (
    atomic_write_bytes,
    atomic_write_json,
    file_lock,
    json_payload_bytes,
    read_json,
    sha256_bytes,
)
from .projects import auth_settings
from .session_attempts import (
    SessionAttemptError,
    load_attempt_for_session,
    session_key_for_plan,
)
from .session_keys import SessionKey
from .txn_journal import (
    STATE_COMMITTED,
    STATE_RECOVERY_REQUIRED,
    STATE_ROLLED_BACK,
    TransactionJournal,
    journal_directory,
    journal_root,
    pending_journals,
    recover_journals,
)

#: Kind recorded in the uncommit journal.
JOURNAL_KIND = "uncommit"

#: Preview-time warnings about journals that resolved with problems. The plan
#: carries the same warnings, so logging is a second channel rather than the
#: only one.
logger = logging.getLogger(__name__)


def uncommit_journal_root(project: Any) -> Path:
    """Return the shared journal root that holds every kind for *project*."""

    return journal_root(Path(project.root) / ".neuconn")


def uncommit_journal_directory(project: Any) -> Path:
    """Return the journal directory that guards uncommits for *project*.

    It is a new sibling of the audit and backup directories, in its own per-kind
    subdirectory, so an uncommit recoverer never touches another kind's records.
    No existing path or schema changes.
    """

    return journal_directory(Path(project.root) / ".neuconn", JOURNAL_KIND)


def uncommit_anchors(project: Any) -> List[Path]:
    """Return the absolute roots an uncommit transaction may touch.

    Every file and directory this module renames, rewrites or removes lives
    under the project root, so that is the declared anchor. Anything outside it
    is refused by the journal at creation and again during recovery.
    """

    return [Path(project.root)]


def _refuse_pending_journals(project: Any) -> None:
    """Refuse while any journal exists under the shared root.

    Each entry is described with its own kind and its own next step, so a
    message about an interrupted approval never instructs an operator to redo
    an uncommit, and vice versa.
    """

    root = uncommit_journal_root(project)
    pending = pending_journals(root)
    if not pending:
        return
    described = "; ".join(f"{entry.describe()} — {entry.remedy()}" for entry in pending)
    raise UncommitError(
        "Uncommit is refused because an earlier multi-file mutation did not "
        f"finish: {described}. Nothing was changed. Journal directory: {root}."
    )


def _recover_journals(project: Any) -> List[str]:
    """Recover stale uncommit journals, or refuse while one stays unresolved.

    Returns the warnings raised by journals that resolved anyway, so the caller
    can make them visible instead of swallowing them.
    """

    directory = uncommit_journal_directory(project)
    outcomes = recover_journals(
        directory,
        anchors=uncommit_anchors(project),
        audit_path=str(Path(project.audit_dir) / "uncommit.jsonl"),
    )
    unresolved = [outcome for outcome in outcomes if not outcome.resolved]
    if unresolved:
        described = "; ".join(
            f"{outcome.describe()} — {outcome.remedy()}" for outcome in unresolved
        )
        raise UncommitError(
            "An earlier uncommit did not finish and could not be rolled back "
            f"automatically: {described}. Nothing was changed. Journal directory: "
            f"{directory}. Inspect the named paths, resolve the journal record, and "
            "preview the uncommit again."
        )
    warnings: List[str] = []
    for outcome in outcomes:
        for problem in outcome.problems:
            # The outcome's own description already lists its problems, so the
            # warning repeats just the transaction identity and the one problem.
            warnings.append(
                f"{outcome.kind or 'unknown'} transaction "
                f"{outcome.txn_id or 'unknown'}: {problem}"
            )
    return warnings


def _audit_recovery_warnings(project: Any, account: Optional[Dict[str, Any]], warnings: List[str]) -> None:
    """Make recovery warnings visible in the audit trail; never fatal."""

    if not warnings:
        return
    for warning in warnings:
        try:
            _audit(
                project,
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "actor": (account or {}).get("username"),
                    "role": (account or {}).get("role"),
                    "action": "uncommit_recovery_warning",
                    "warning": warning,
                },
            )
        except Exception:
            # Best effort: a warning that cannot be recorded must not stop an
            # uncommit that is otherwise clean.
            pass


class UncommitError(RuntimeError):
    pass


#: Bounded wait for the append-only audit lock, in seconds. Same value and
#: same failure mode as :data:`auth.DEFAULT_AUDIT_LOCK_TIMEOUT`: a stuck writer
#: makes the audit write raise ``TimeoutError`` instead of blocking a request
#: indefinitely. Read at call time so a caller or test can shorten it.
AUDIT_LOCK_TIMEOUT_SECONDS = DEFAULT_AUDIT_LOCK_TIMEOUT


def _derivative_references(project: Any, subject: str, session: str) -> List[str]:
    root = Path(project.root) / "derivatives"
    if not root.exists():
        return []
    token = f"{subject}_{session}"
    matches = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        parts = set(path.parts)
        if token in path.name or (subject in parts and session in parts):
            matches.append(str(path))
            if len(matches) >= 100:
                break
    return matches


def _has_hpc_workflow_reference(project: Any, subject: str, session: str) -> bool:
    workflow = Path(project.bids_dir).parent / ".neuconn" / "hpc_workflow_state.json"
    if not workflow.exists():
        return False
    text = workflow.read_text(encoding="utf-8", errors="replace")
    return subject in text and session in text


def plan_uncommit(
    project: Any, job_id: str, session_key: SessionKey | None = None
) -> Dict[str, Any]:
    """Build a read-only plan; no domain file is changed.

    Previewing an uncommit is an explicit operator action, so a **stale**
    journal left by an interrupted earlier uncommit is recovered here first —
    deterministically and always by rolling back. An unresolved journal refuses,
    so a half-moved session can never be built on. Nothing else is written.
    """

    recovery_warnings = _recover_journals(project)
    _refuse_pending_journals(project)
    for warning in recovery_warnings:
        # Visible at preview time: logging is enough, the plan also carries them.
        logger.warning("Uncommit preview: journal recovery warning: %s", warning)

    if session_key is not None:
        try:
            job_dir, job = load_attempt_for_session(
                project, session_key, job_id, expected_statuses={"committed"}
            )
        except SessionAttemptError as exc:
            raise UncommitError(str(exc)) from exc
    else:
        job_dir = project.job_dir(job_id)
        try:
            job = load_job(job_dir)
        except Exception as exc:
            raise UncommitError(f"Cannot load ingest job {job_id}.") from exc
    if job.get("status") != "committed":
        raise UncommitError(f"Job {job_id} is {job.get('status')}, not committed.")
    subject = str(job["subject"])
    session = str(job["session"])
    bids_session = Path(project.bids_dir) / subject / session
    if not bids_session.is_dir():
        raise UncommitError(f"Committed BIDS session is missing: {bids_session}")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup_root = Path(project.backup_dir) / f"{timestamp}-uncommit-{job_id}"
    derivatives = _derivative_references(project, subject, session)
    workflow_block = _has_hpc_workflow_reference(project, subject, session)
    return {
        "job_id": job_id,
        "job_dir": str(job_dir),
        "project_id": project.id,
        "session_key": session_key or SessionKey(project.id, subject, session),
        "subject": subject,
        "session": session,
        "bids_session": str(bids_session),
        "backup_root": str(backup_root),
        "backup_session": str(backup_root / subject / session),
        "file_count": sum(1 for path in bids_session.rglob("*") if path.is_file()),
        "derivatives": derivatives,
        "workflow_block": workflow_block,
        "can_apply": not derivatives and not workflow_block,
        # Warnings from a journal that still resolved are surfaced on the plan
        # rather than swallowed.
        "recovery_warnings": list(recovery_warnings),
    }


def _sha256_or_none(path: Path) -> Optional[str]:
    """Return the digest of *path*, or ``None`` when it does not exist."""

    try:
        return sha256_bytes(Path(path).read_bytes())
    except FileNotFoundError:
        return None


def _finish_journal(journal: Optional[TransactionJournal], state: str) -> None:
    """Finish *journal* without ever masking the caller's own outcome."""

    if journal is None:
        return
    try:
        journal.finish(state)
    except Exception:  # noqa: BLE001 - the original outcome is what matters
        pass


def _retire_committed_journal(
    project: Any, journal: Optional[TransactionJournal], account: Dict[str, Any]
) -> Optional[str]:
    """Retire a committed record without ever undoing a completed uncommit.

    Once :meth:`TransactionJournal.mark_committed` has persisted, the uncommit
    is complete and audit-logged. Failing to delete the record must therefore
    never move the session back and never append a failed-uncommit audit
    record: the record is left for recovery, which recognises the ``committed``
    state and retires it.

    Returns a non-fatal warning, or ``None`` when the record was retired.
    """

    if journal is None:
        return None
    try:
        journal.finish(STATE_COMMITTED)
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        return (
            f"the uncommit completed and was audit-logged, but its journal "
            f"record could not be retired ({exc!r}); recovery retires it"
        )
    return None


def _audit(project: Any, record: Dict[str, Any]) -> None:
    """Append one audit record under a bounded lock.

    A stuck or very slow writer raises ``TimeoutError`` instead of blocking the
    caller forever, matching :func:`auth.audit_event`. Callers decide what a
    failed write means: the intent write is fatal before any mutation, and the
    success write rolls the transaction back.
    """

    path = Path(project.audit_dir) / "uncommit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(
        path.with_suffix(".lock"), timeout_seconds=AUDIT_LOCK_TIMEOUT_SECONDS
    ):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def _resolve_actor(
    project: Any,
    actor: str,
    is_admin: Optional[bool],
    role: Optional[str],
) -> Dict[str, Any]:
    """Resolve the acting account freshly and reject spoofed attribution.

    ``is_admin`` and ``role`` stay in the signature for API compatibility, but
    they are assertions to verify, never a source of authority: a value that
    disagrees with the current account record is rejected.

    The users file is always read through this module's ``auth_settings`` so a
    caller cannot substitute an authority of its own.
    """

    account = current_account(auth_settings(), actor)
    if account is None:
        raise UncommitError(
            "Uncommit requires a current, active account with a valid role."
        )
    if not can_access_project(account, project.id):
        raise UncommitError(
            f"Account {account['username']} is not assigned to project {project.id}."
        )
    if is_admin is not None and bool(is_admin) != (account["role"] == "admin"):
        raise UncommitError(
            "The supplied administrator flag does not match the current account."
        )
    if role is not None and str(role).strip() and str(role).strip() != account["role"]:
        raise UncommitError("The supplied role does not match the current account.")
    return account


def apply_uncommit(
    project: Any,
    plan: Dict[str, Any],
    actor: str,
    is_admin: Optional[bool] = None,
    session_key: SessionKey | None = None,
    role: Optional[str] = None,
) -> Dict[str, Any]:
    """Move BIDS to backup and return the original job to review.

    Authorization is resolved from the users file on every call: the actor must
    be a current, active account with a valid role, and a non-admin account
    must be assigned to this project. There is no unauthenticated fallback and
    no role fallback — the audit role always comes from the current account.

    ``is_admin`` and ``role`` are accepted for API compatibility and are
    verified against the resolved account; a mismatching value is rejected
    rather than trusted. Safety still comes from the typed UI confirmation,
    attempt ownership checks, backups, and derivative/HPC gates.

    A separate ``uncommit_intent`` audit record is written before the first
    domain mutation; if that write fails nothing is changed. The final
    ``action='uncommit'`` success record is written inside the same transaction,
    so a failed success record rolls the mutation back instead of leaving a
    committed action with no audit trail.

    Rollback is best effort, not crash-atomic: a process kill between the moves
    can still leave a partially moved session, and a rollback that itself fails
    is reported through ``uncommit_rollback_failed`` with the original error.
    The write-ahead journal described in the module docstring is what makes such
    a kill detectable and recoverable; a rollback that cannot complete leaves
    the journal in ``recovery_required``, so further uncommits are refused until
    it is resolved.
    """

    account = _resolve_actor(project, actor, is_admin, role)

    recovery_warnings = _recover_journals(project)
    _refuse_pending_journals(project)
    _audit_recovery_warnings(project, account, recovery_warnings)

    if not plan.get("can_apply"):
        raise UncommitError(
            "Uncommit is blocked because derivatives or an active HPC workflow reference this session."
        )
    job_id = str(plan["job_id"])
    job_dir = Path(plan["job_dir"])
    expected_key = session_key or plan.get("session_key") or session_key_for_plan(
        project, plan
    )
    if expected_key != session_key_for_plan(project, plan):
        raise UncommitError("The requested SessionKey does not match the uncommit plan")
    try:
        load_attempt_for_session(
            project, expected_key, job_id, expected_statuses={"committed"}
        )
    except SessionAttemptError as exc:
        raise UncommitError(str(exc)) from exc
    job = load_job(job_dir)
    if job.get("status") != "committed":
        raise UncommitError("The job state changed after the preview. Preview again.")
    subject = str(plan["subject"])
    session = str(plan["session"])
    if _derivative_references(project, subject, session):
        raise UncommitError("Derivatives appeared after the preview; uncommit is blocked.")
    if _has_hpc_workflow_reference(project, subject, session):
        raise UncommitError(
            "An active HPC workflow appeared after the preview; uncommit is blocked."
        )
    bids_session = Path(plan["bids_session"])
    backup_session = Path(plan["backup_session"])
    if backup_session.exists():
        raise UncommitError("The backup destination already exists; preview again.")

    intent = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "actor": account["username"],
        "role": account["role"],
        "action": "uncommit_intent",
        "job_id": job_id,
        "subject": subject,
        "session": session,
        "backup": str(backup_session),
        "file_count": plan.get("file_count", 0),
    }
    try:
        _audit(project, intent)
    except Exception as exc:
        raise UncommitError(
            "Uncommit was not started because the audit intent could not be recorded."
        ) from exc

    backup_session.parent.mkdir(parents=True, exist_ok=True)
    archive_dicoms = (
        Path(project.archive_dir) / subject / session / job_id / "dicoms"
    )
    moved_bids = False
    restored_dicoms = False
    manifest_backup = Path(plan["backup_root"]) / "manifest.json"

    # Pre-mutation snapshots. They are only used to undo this transaction; a
    # rollback that cannot restore one of them is reported, never hidden. The
    # registry is restored with its original bytes *and* its original mode.
    # The exact pre-image bytes are read here so the in-process rollback and the
    # journal's recovery agree on what "restored" means.
    identity_file = history_path(project.identity_dir, subject)
    registry = Path(project.identity_dir) / f"{subject}.json"
    qc_path = Path(project.root) / "derivatives" / "qc" / "qc_status.json"
    job_record_path = job_dir / "job.json"
    job_record_before = job_record_path.read_bytes() if job_record_path.exists() else None
    identity_before = identity_file.read_bytes() if identity_file.exists() else None
    qc_before = qc_path.read_bytes() if qc_path.exists() else None
    registry_snapshot: Optional[bytes] = None
    registry_mode: Optional[int] = None
    if registry.exists():
        registry_snapshot = registry.read_bytes()
        registry_mode = stat.S_IMODE(registry.stat().st_mode)

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "actor": account["username"],
        "role": account["role"],
        "action": "uncommit",
        "job_id": job_id,
        "subject": subject,
        "session": session,
        "backup": str(backup_session),
        "file_count": plan.get("file_count", 0),
    }

    # Write-ahead journal: every mutation below is recorded with the pre-image
    # needed to undo it, so a process killed between two of them leaves a
    # detectable, deterministically recoverable record instead of a silently
    # half-moved session. It is not a distributed transaction.
    journal_dir = uncommit_journal_directory(project)
    journal = TransactionJournal(
        journal_dir,
        kind=JOURNAL_KIND,
        actor=account["username"],
        anchors=uncommit_anchors(project),
        detail={
            "project_id": project.id,
            "job_id": job_id,
            "subject": subject,
            "session": session,
            "audit_path": str(Path(project.audit_dir) / "uncommit.jsonl"),
            "recovery_audit_event": "uncommit_recovered",
        },
    )
    journal_state = STATE_ROLLED_BACK
    # ``update_job`` / ``save_job`` guard the job record with ``<job dir>/job.lock``,
    # so recovery must restore it under that same lock rather than a derived one.
    job_lock_path = job_dir / "job.lock"

    def _restore_bytes(
        target: Path, data: Optional[bytes], *, lock: Optional[Path] = None, what: str
    ) -> None:
        """Put the exact pre-image bytes back, under the target's own lock.

        Restoring the recorded bytes — rather than re-serialising an in-memory
        snapshot — is what lets a journal that had to be kept resolve cleanly:
        recovery compares against exactly what this transaction saw, so it never
        reports a false conflict caused by a re-serialised ``updated_at``.
        """

        if data is None:
            if target.exists():
                target.unlink()
            return
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o600
        if lock is None:
            atomic_write_bytes(target, data, mode=mode)
            return
        with file_lock(lock, timeout_seconds=AUDIT_LOCK_TIMEOUT_SECONDS):
            mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o600
            atomic_write_bytes(target, data, mode=mode)

    def _rollback() -> List[str]:
        """Undo this transaction; return the failures instead of raising."""

        errors: List[str] = []
        if restored_dicoms and (job_dir / "dicoms").exists():
            try:
                os.rename(job_dir / "dicoms", archive_dicoms)
            except BaseException as exc:  # noqa: BLE001 - reported, not hidden
                errors.append(f"restore dicoms: {exc!r}")
        if moved_bids and backup_session.exists() and not bids_session.exists():
            try:
                os.rename(backup_session, bids_session)
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"restore bids session: {exc!r}")
        if manifest_backup.exists() and not (job_dir / "manifest.json").exists():
            try:
                os.rename(manifest_backup, job_dir / "manifest.json")
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"restore manifest: {exc!r}")
        if not moved_bids:
            return errors
        try:
            _restore_bytes(
                job_record_path,
                job_record_before,
                lock=job_lock_path,
                what="job record",
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"restore job record: {exc!r}")
        try:
            _restore_bytes(identity_file, identity_before, what="identity history")
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"restore identity history: {exc!r}")
        if registry_snapshot is not None and not registry.exists():
            try:
                atomic_write_bytes(registry, registry_snapshot, mode=registry_mode)
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"restore identity registry: {exc!r}")
        if qc_before is not None or qc_path.exists():
            try:
                _restore_bytes(qc_path, qc_before, what="qc status")
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"restore qc status: {exc!r}")
        return errors

    def _failure_record(exc: BaseException, rollback_errors: List[str]) -> Dict[str, Any]:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": account["username"],
            "role": account["role"],
            "action": (
                "uncommit_rollback_failed" if rollback_errors else "uncommit_failed"
            ),
            "job_id": job_id,
            "subject": subject,
            "session": session,
            "backup": str(backup_session),
            "error": repr(exc),
            "rollback_errors": rollback_errors,
        }

    try:
        journal.begin()
        journal.record_rename("bids_session", bids_session, backup_session)
        os.rename(bids_session, backup_session)
        moved_bids = True
        journal.mark_applied("bids_session", None)

        manifest_path = job_dir / "manifest.json"
        if manifest_path.exists():
            journal.record_rename("manifest", manifest_path, manifest_backup)
            os.rename(manifest_path, manifest_backup)
            journal.mark_applied("manifest", None)
        if archive_dicoms.exists() and not (job_dir / "dicoms").exists():
            journal.record_rename("dicoms", archive_dicoms, job_dir / "dicoms")
            os.rename(archive_dicoms, job_dir / "dicoms")
            restored_dicoms = True
            journal.mark_applied("dicoms", None)

        planned: Dict[str, Optional[str]] = {}

        def _plan(name: str):
            def hook(path, data) -> None:
                digest = sha256_bytes(data)
                planned[name] = digest
                journal.plan_after(name, digest)

            return hook

        journal.record_preimage(
            "job_record", job_record_path, job_record_before, lock_path=job_lock_path
        )
        job = load_job(job_dir)
        job.pop("committed_at", None)
        save_job(job_dir, job, before_write=_plan("job_record"))
        job_written = job_record_path.read_bytes()
        journal.record_preimage(
            "job_status", job_record_path, job_written, lock_path=job_lock_path
        )
        update_job(
            job_dir,
            before_write=_plan("job_status"),
            status="review_ready",
            error="",
        )
        journal.mark_applied("job_record", planned.get("job_record"))
        journal.mark_applied("job_status", planned.get("job_status"))

        journal.record_preimage("identity_history", identity_file, identity_before)
        history = load_identity_history(identity_file)
        history.get("sessions", {}).pop(session, None)
        journal.plan_after(
            "identity_history", sha256_bytes(json_payload_bytes(history))
        )
        atomic_write_json(identity_file, history, mode=0o600)
        journal.mark_applied(
            "identity_history",
            _sha256_or_none(identity_file),
        )
        remaining_sessions = list((Path(project.bids_dir) / subject).glob("ses-*"))
        if not remaining_sessions and registry.exists():
            journal.record_preimage("identity_registry", registry, registry_snapshot)
            # The post-state is "absent", and that is known before the unlink.
            journal.plan_after("identity_registry", None, after_exists=False)
            registry_backup = Path(plan["backup_root"]) / "identity_registry.json"
            shutil.copy2(registry, registry_backup)
            registry.unlink()
            journal.mark_applied("identity_registry", None, after_exists=False)

        if qc_path.exists():
            journal.record_preimage("qc_status", qc_path, qc_before)
            qc = read_json(qc_path, {}) or {}
            prefix = f"{subject}_{session}"
            removed = [key for key in qc if key.startswith(prefix)]
            if removed:
                shutil.copy2(qc_path, Path(plan["backup_root"]) / "qc_status.json")
                for key in removed:
                    qc.pop(key, None)
                journal.plan_after(
                    "qc_status", sha256_bytes(json_payload_bytes(qc))
                )
                atomic_write_json(qc_path, qc, mode=0o600)
            else:
                journal.plan_after("qc_status", sha256_bytes(json_payload_bytes(qc)))
            journal.mark_applied("qc_status", _sha256_or_none(qc_path))

        # The success record is part of the transaction: an unaudited mutation
        # is rolled back rather than left behind as a silent action.
        _audit(project, record)
        journal_state = STATE_COMMITTED
        # Persisting the committed marker is the last thing that can fail: once
        # it has landed the uncommit is complete and must never be rolled back.
        journal.mark_committed()
    except BaseException as exc:
        rollback_errors = _rollback()
        try:
            _audit(project, _failure_record(exc, rollback_errors))
        except Exception:
            pass
        if rollback_errors:
            # The in-process rollback could not finish, so the journal is kept:
            # the next uncommit is refused until the interrupted one is
            # resolved, instead of building on a half-moved session.
            journal_state = STATE_RECOVERY_REQUIRED
            _finish_journal(journal, journal_state)
            raise UncommitError(
                "Uncommit failed and the rollback did not complete. Files may be "
                f"partially moved; inspect {backup_session} and the job directory "
                f"before retrying. Rollback errors: {'; '.join(rollback_errors)}. "
                f"An interrupted-uncommit journal was kept at {journal_dir}, so "
                "further uncommits are refused until it is resolved."
            ) from exc
        _finish_journal(journal, journal_state)
        raise

    # The uncommit is committed and audit-logged. Retiring the journal record is
    # a cleanup step: a failure here must never roll the session back, and must
    # never append a failed-uncommit audit record. The record is left for
    # recovery, which recognises the committed state and retires it.
    retirement_problem = _retire_committed_journal(project, journal, account)
    if retirement_problem is not None:
        try:
            _audit(
                project,
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "actor": account["username"],
                    "role": account["role"],
                    "action": "uncommit_retirement_warning",
                    "job_id": job_id,
                    "subject": subject,
                    "session": session,
                    "warning": retirement_problem,
                },
            )
        except Exception:
            # Best effort: the uncommit succeeded and must not be reported as a
            # failure because a warning could not be recorded.
            pass
    return record
