"""Append-only, hash-chained identity-review decision ledger."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .paths import atomic_write_text, file_lock


SCHEMA_VERSION = 2


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def evidence_fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _event_hash(event: Dict[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_hash"}
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def ledger_path(project: Any) -> Path:
    return Path(project.audit_dir) / "identity_review.jsonl"


def read_ledger(project: Any) -> List[Dict[str, Any]]:
    path = ledger_path(project)
    if not path.exists():
        return []
    events = []
    with open(path, "r", encoding="utf-8") as handle:
        lines = handle.readlines()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            if index == len(lines) - 1:
                continue  # Torn final write; earlier valid events remain readable.
            raise
    return events


def _repair_torn_tail(project: Any, path: Path) -> None:
    """Quarantine and remove an invalid unterminated tail before appending."""

    if not path.exists():
        return
    raw = path.read_bytes()
    if not raw or raw.endswith(b"\n"):
        return
    last_newline = raw.rfind(b"\n")
    tail = raw[last_newline + 1:]
    try:
        json.loads(tail.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup = path.with_name(f"{path.stem}_torn_{timestamp}.jsonl")
        atomic_write_text(backup, raw.decode("utf-8", errors="replace"), mode=0o600)
        atomic_write_text(path, raw[: last_newline + 1].decode("utf-8"), mode=0o600)
        recovery = path.with_name("identity_review_recovery.jsonl")
        with open(recovery, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "action": "torn_tail_quarantined",
                "backup": str(backup),
            }) + "\n")
        os.chmod(recovery, 0o600)
    else:
        # A complete final JSON event that merely lacks its newline is valid.
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n")
    os.chmod(path, 0o600)


def append_decision(
    project: Any,
    *,
    case_id: str,
    decision: str,
    note: str,
    actor: str,
    role: str,
    evidence_sha: str,
    job_id: str = "",
    subject: str = "",
    session: str = "",
    issue_codes: Optional[List[str]] = None,
    commit_manifest: str = "",
    commit_id: str = "",
) -> Dict[str, Any]:
    """Append one decision atomically, with structured fields free of raw identifiers."""

    if decision not in ("confirmed_same", "set_aside", "escalate"):
        raise ValueError(f"Unsupported identity decision: {decision}")
    if len(note.strip()) < 10:
        raise ValueError("A review note of at least 10 characters is required.")
    path = ledger_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        _repair_torn_tail(project, path)
        events = read_ledger(project)
        previous = events[-1]["event_hash"] if events else ""
        event = {
            "event_id": uuid.uuid4().hex,
            "schema_version": SCHEMA_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "role": role,
            "case_id": case_id,
            "job_id": job_id,
            "subject": subject,
            "session": session,
            "decision": decision,
            "note": note.strip(),
            "evidence_sha": evidence_sha,
            "issue_codes": list(issue_codes or []),
            "commit_manifest": commit_manifest,
            "commit_id": commit_id,
            "prev_hash": previous,
        }
        event["event_hash"] = _event_hash(event)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)
    return event


def current_decisions(project: Any) -> Dict[str, Dict[str, Any]]:
    """Return the latest decision per case, without editing prior events."""

    result = {}
    for event in read_ledger(project):
        if event.get("case_id"):
            result[event["case_id"]] = event
    return result


def verify_ledger(project: Any) -> bool:
    previous = ""
    for event in read_ledger(project):
        if event.get("prev_hash", "") != previous:
            return False
        if event.get("event_hash") != _event_hash(event):
            return False
        previous = event["event_hash"]
    return True
