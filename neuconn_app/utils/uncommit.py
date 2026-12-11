"""Guarded, reversible uncommit of a committed ingest session."""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from .identity_history import history_path, load_identity_history
from .ingest_jobs import load_job, save_job, update_job
from .paths import atomic_write_json, file_lock, read_json
from .session_attempts import (
    SessionAttemptError,
    load_attempt_for_session,
    session_key_for_plan,
)
from .session_keys import SessionKey


class UncommitError(RuntimeError):
    pass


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
    path = Path(project.audit_dir) / "uncommit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def apply_uncommit(
    project: Any,
    plan: Dict[str, Any],
    actor: str,
    is_admin: bool,
    session_key: SessionKey | None = None,
) -> Dict[str, Any]:
    """Move BIDS to backup and return the original job to review.

    Project-authorized RAs and admins may uncommit. ``is_admin`` is retained for
    API compatibility and audit attribution; safety comes from the typed UI
    confirmation, attempt ownership checks, backups, and derivative/HPC gates.
    """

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
    backup_session.parent.mkdir(parents=True, exist_ok=True)
    archive_dicoms = (
        Path(project.archive_dir) / subject / session / job_id / "dicoms"
    )
    moved_bids = False
    restored_dicoms = False
    manifest_backup = Path(plan["backup_root"]) / "manifest.json"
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

        identity_file = history_path(project.identity_dir, subject)
        history = load_identity_history(identity_file)
        history.get("sessions", {}).pop(session, None)
        atomic_write_json(identity_file, history, mode=0o600)
        remaining_sessions = list((Path(project.bids_dir) / subject).glob("ses-*"))
        registry = Path(project.identity_dir) / f"{subject}.json"
        if not remaining_sessions and registry.exists():
            registry_backup = Path(plan["backup_root"]) / "identity_registry.json"
            shutil.copy2(registry, registry_backup)
            registry.unlink()

        qc_path = Path(project.root) / "derivatives" / "qc" / "qc_status.json"
        if qc_path.exists():
            qc = read_json(qc_path, {}) or {}
            prefix = f"{subject}_{session}"
            removed = [key for key in qc if key.startswith(prefix)]
            if removed:
                shutil.copy2(qc_path, Path(plan["backup_root"]) / "qc_status.json")
                for key in removed:
                    qc.pop(key, None)
                atomic_write_json(qc_path, qc, mode=0o600)
    except BaseException:
        if restored_dicoms and (job_dir / "dicoms").exists():
            os.rename(job_dir / "dicoms", archive_dicoms)
        if moved_bids and backup_session.exists() and not bids_session.exists():
            os.rename(backup_session, bids_session)
        if manifest_backup.exists() and not (job_dir / "manifest.json").exists():
            os.rename(manifest_backup, job_dir / "manifest.json")
        raise

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "actor": actor,
        "role": "admin" if is_admin else "ra",
        "action": "uncommit",
        "job_id": job_id,
        "subject": subject,
        "session": session,
        "backup": str(backup_session),
        "file_count": plan.get("file_count", 0),
    }
    _audit(project, record)
    return record
