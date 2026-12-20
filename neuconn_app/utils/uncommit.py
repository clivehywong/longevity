"""Guarded, reversible uncommit of a committed ingest session."""

from __future__ import annotations

import copy
import json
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
from .paths import atomic_write_bytes, atomic_write_json, file_lock, read_json
from .projects import auth_settings
from .session_attempts import (
    SessionAttemptError,
    load_attempt_for_session,
    session_key_for_plan,
)
from .session_keys import SessionKey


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
    """Build a read-only plan; no files are changed."""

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
    }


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
    """

    account = _resolve_actor(project, actor, is_admin, role)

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
    identity_file = history_path(project.identity_dir, subject)
    registry = Path(project.identity_dir) / f"{subject}.json"
    qc_path = Path(project.root) / "derivatives" / "qc" / "qc_status.json"
    job_snapshot = dict(job)
    history_snapshot = copy.deepcopy(load_identity_history(identity_file))
    registry_snapshot: Optional[bytes] = None
    registry_mode: Optional[int] = None
    if registry.exists():
        registry_snapshot = registry.read_bytes()
        registry_mode = stat.S_IMODE(registry.stat().st_mode)
    qc_snapshot = (
        copy.deepcopy(read_json(qc_path, {}) or {}) if qc_path.exists() else None
    )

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
            save_job(job_dir, dict(job_snapshot))
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"restore job record: {exc!r}")
        try:
            atomic_write_json(identity_file, history_snapshot, mode=0o600)
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"restore identity history: {exc!r}")
        if registry_snapshot is not None and not registry.exists():
            try:
                atomic_write_bytes(registry, registry_snapshot, mode=registry_mode)
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"restore identity registry: {exc!r}")
        if qc_snapshot is not None:
            try:
                atomic_write_json(qc_path, qc_snapshot, mode=0o600)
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
        os.rename(bids_session, backup_session)
        moved_bids = True
        manifest_path = job_dir / "manifest.json"
        if manifest_path.exists():
            os.rename(manifest_path, manifest_backup)
        if archive_dicoms.exists() and not (job_dir / "dicoms").exists():
            os.rename(archive_dicoms, job_dir / "dicoms")
            restored_dicoms = True

        job = load_job(job_dir)
        job.pop("committed_at", None)
        save_job(job_dir, job)
        update_job(job_dir, status="review_ready", error="")

        history = load_identity_history(identity_file)
        history.get("sessions", {}).pop(session, None)
        atomic_write_json(identity_file, history, mode=0o600)
        remaining_sessions = list((Path(project.bids_dir) / subject).glob("ses-*"))
        if not remaining_sessions and registry.exists():
            registry_backup = Path(plan["backup_root"]) / "identity_registry.json"
            shutil.copy2(registry, registry_backup)
            registry.unlink()

        if qc_path.exists():
            qc = read_json(qc_path, {}) or {}
            prefix = f"{subject}_{session}"
            removed = [key for key in qc if key.startswith(prefix)]
            if removed:
                shutil.copy2(qc_path, Path(plan["backup_root"]) / "qc_status.json")
                for key in removed:
                    qc.pop(key, None)
                atomic_write_json(qc_path, qc, mode=0o600)

        # The success record is part of the transaction: an unaudited mutation
        # is rolled back rather than left behind as a silent action.
        _audit(project, record)
    except BaseException as exc:
        rollback_errors = _rollback()
        try:
            _audit(project, _failure_record(exc, rollback_errors))
        except Exception:
            pass
        if rollback_errors:
            raise UncommitError(
                "Uncommit failed and the rollback did not complete. Files may be "
                f"partially moved; inspect {backup_session} and the job directory "
                f"before retrying. Rollback errors: {'; '.join(rollback_errors)}"
            ) from exc
        raise
    return record
