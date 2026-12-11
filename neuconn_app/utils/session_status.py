"""Guarded not-expected/withdrawn session overrides with backup and audit."""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

from .ingest_validation import (
    IngestValidationError,
    session_overrides as _read_session_overrides,
    validate_ingest_target,
)
from .paths import atomic_write_text, file_lock
from .projects import Project


ALLOWED_STATUSES = {"not_expected", "withdrawn", "not_applicable"}
Pair = Tuple[str, str]


class SessionStatusError(RuntimeError):
    pass


def status_path(project: Project) -> Path:
    return Path(project.bids_dir).parent / "derivatives" / "qc" / "session_status.tsv"


def session_overrides(project: Project) -> Dict[Pair, Dict[str, str]]:
    try:
        rows = _read_session_overrides(project)
    except IngestValidationError as exc:
        raise SessionStatusError(str(exc)) from exc
    return {
        pair: {
            "status": str(row.get("status", "")).strip().lower(),
            "notes": str(row.get("notes", "") or ""),
        }
        for pair, row in rows.items()
    }


def _write_overrides(project: Project, rows: Dict[Pair, Dict[str, str]]) -> None:
    output = ["participant_id\tsession_id\tstatus\tnotes\n"]
    for (subject, session), row in sorted(rows.items()):
        status = row["status"]
        notes = row["notes"].replace("\t", " ").replace("\r", " ").replace("\n", " ")
        output.append(f"{subject}\t{session}\t{status}\t{notes}\n")
    atomic_write_text(status_path(project), "".join(output), mode=0o664)


def _audit(project: Project, record: Dict[str, Any]) -> None:
    path = Path(project.audit_dir) / "session_status.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def set_session_override(
    project: Project,
    subject: str,
    session: str,
    status: str,
    notes: str,
    actor: str,
    is_admin: bool,
) -> Dict[str, Any]:
    """Mark a session not expected/withdrawn, with backup and audit."""

    if not is_admin:
        raise SessionStatusError("Administrator access is required to change session expectations.")
    if status not in ALLOWED_STATUSES:
        raise SessionStatusError(f"Unsupported session status: {status}")
    validate_ingest_target(project, subject, session)
    notes = str(notes or "").strip()
    if not notes:
        raise SessionStatusError("A reason is required for a not-expected/withdrawn override.")
    path = status_path(project)
    with file_lock(path.with_suffix(".lock")):
        overrides = session_overrides(project)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = Path(project.backup_dir) / f"session_status_{timestamp}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, backup_dir / "session_status.tsv")
        overrides[(subject, session)] = {"status": status, "notes": notes}
        _write_overrides(project, overrides)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "action": "mark_not_expected",
            "subject": subject,
            "session": session,
            "status": status,
            "notes": notes,
            "backup": str(backup_dir),
        }
        _audit(project, record)
        return record


def clear_session_override(
    project: Project,
    subject: str,
    session: str,
    actor: str,
    is_admin: bool,
) -> Dict[str, Any]:
    """Restore an expected session, with backup and audit."""

    if not is_admin:
        raise SessionStatusError("Administrator access is required to restore session expectations.")
    validate_ingest_target(project, subject, session)
    path = status_path(project)
    with file_lock(path.with_suffix(".lock")):
        overrides = session_overrides(project)
        if (subject, session) not in overrides:
            raise SessionStatusError(f"{subject}/{session} is not marked not expected.")
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = Path(project.backup_dir) / f"session_status_{timestamp}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, backup_dir / "session_status.tsv")
        overrides.pop((subject, session), None)
        _write_overrides(project, overrides)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "action": "restore_expected",
            "subject": subject,
            "session": session,
            "backup": str(backup_dir),
        }
        _audit(project, record)
        return record
