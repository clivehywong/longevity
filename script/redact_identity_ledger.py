"""Documented identity-ledger redaction and strong-conflict remediation."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.identity_ledger import (
    _event_hash,
    append_decision,
    read_ledger,
    verify_ledger,
)
from utils.paths import atomic_write_text


def _backup_ledger(project: Any, path: Path) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"{path.stem}_before_remediation_{timestamp}.jsonl")
    shutil.copy2(path, backup)
    backup.chmod(0o600)
    return backup


def _write_rechain(project: Any, path: Path, events: list[dict]) -> None:
    previous = ""
    output = []
    for event in events:
        event["prev_hash"] = previous
        event["event_hash"] = _event_hash(event)
        previous = event["event_hash"]
        output.append(json.dumps(event, ensure_ascii=False, sort_keys=True))
    atomic_write_text(path, "\n".join(output) + "\n", mode=0o600)
    if not verify_ledger(project):
        raise RuntimeError("Ledger re-chain verification failed")


def redact_case_note(project: Any, case_id: str) -> dict:
    """Redact one case note with a private backup and documented re-chain."""

    path = project.audit_dir / "identity_review.jsonl"
    events = read_ledger(project)
    target = next((event for event in reversed(events) if event.get("case_id") == case_id), None)
    if target is None:
        raise ValueError(f"Identity case not found: {case_id}")
    backup = _backup_ledger(project, path)
    target["note"] = "[REDACTED: participant identifier removed]"
    _write_rechain(project, path, events)
    return append_decision(
        project,
        case_id=case_id,
        decision=str(target.get("decision") or "escalate"),
        note="Participant identifier redacted from this ledger; original preserved in a private backup.",
        actor="system-remediation",
        role=str(target.get("role", "admin")),
        evidence_sha=str(target.get("evidence_sha", "")),
        job_id=str(target.get("job_id", "")),
        subject=str(target.get("subject", "")),
        session=str(target.get("session", "")),
        issue_codes=list(target.get("issue_codes") or []),
        commit_manifest=str(target.get("commit_manifest", "")),
        commit_id=str(target.get("commit_id", "")),
    )


def escalate_for_admin_review(project: Any, case_id: str) -> dict:
    """Reopen a strong-conflict case for documented administrator review."""

    events = read_ledger(project)
    target = next((event for event in reversed(events) if event.get("case_id") == case_id), None)
    if target is None:
        raise ValueError(f"Identity case not found: {case_id}")
    return append_decision(
        project,
        case_id=case_id,
        decision="escalate",
        note="Strong identity conflict requires administrator re-review before commit.",
        actor="system-remediation",
        role="admin",
        evidence_sha=str(target.get("evidence_sha", "")),
        job_id=str(target.get("job_id", "")),
        subject=str(target.get("subject", "")),
        session=str(target.get("session", "")),
        issue_codes=list(target.get("issue_codes") or []),
        commit_manifest=str(target.get("commit_manifest", "")),
        commit_id=str(target.get("commit_id", "")),
    )


def main() -> int:
    import argparse
    from utils.projects import get_project

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--redact-case", default="")
    parser.add_argument("--escalate-case", default="")
    args = parser.parse_args()
    if bool(args.redact_case) == bool(args.escalate_case):
        parser.error("choose exactly one of --redact-case or --escalate-case")
    project = get_project(args.project)
    if args.redact_case:
        redact_case_note(project, args.redact_case)
    else:
        escalate_for_admin_review(project, args.escalate_case)
    print("Identity ledger remediation completed without printing participant identifiers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
