"""Session-specific accepted protocol-missing deviations with backup and audit."""

from __future__ import annotations

import csv
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .bids_mapping import Ruleset
from .ingest_validation import IngestValidationError, validate_ingest_target
from .paths import atomic_write_text, file_lock
from .projects import Project
from .protocol_checks import evaluate_bids_protocol


ALLOWED_CODE = "protocol_series_missing"
#: Roles permitted to accept a documented protocol deviation. This is an
#: RA-permitted action, so the project-scoped analyst role is accepted too.
ACCEPTANCE_ROLES = ("ra", "analyst", "admin")
ExceptionKey = Tuple[str, str, str, str]
FIELDS = (
    "participant_id",
    "session_id",
    "code",
    "sequence",
    "expected",
    "observed",
    "reason",
    "actor",
    "role",
    "updated_at",
)


class ProtocolExceptionError(RuntimeError):
    pass


def protocol_exception_path(project: Project) -> Path:
    return Path(project.bids_dir).parent / "derivatives" / "qc" / "protocol_exceptions.tsv"


def _evidence(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _key_from_row(row: Dict[str, Any]) -> ExceptionKey:
    return (
        str(row.get("participant_id", "")),
        str(row.get("session_id", "")),
        str(row.get("code", "")),
        str(row.get("sequence", "")),
    )


def protocol_exceptions(project: Project) -> Dict[ExceptionKey, Dict[str, str]]:
    """Read accepted deviations, failing closed on malformed metadata."""

    path = protocol_exception_path(project)
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
                raise ProtocolExceptionError(
                    f"Protocol exception table is missing required columns: {path}"
                )
            result = {}
            for line_number, row in enumerate(reader, start=2):
                if None in row or any(row.get(field) is None for field in FIELDS):
                    raise ProtocolExceptionError(
                        f"Malformed protocol exception row {line_number} in {path}"
                    )
                key = _key_from_row(row)
                if not all(key):
                    raise ProtocolExceptionError(
                        f"Protocol exception row {line_number} has an empty target in {path}"
                    )
                if key in result:
                    raise ProtocolExceptionError(
                        f"Duplicate protocol exception target in {path}: {key}"
                    )
                result[key] = {field: str(row.get(field, "") or "") for field in FIELDS}
            return result
    except ProtocolExceptionError:
        raise
    except (OSError, csv.Error, UnicodeError) as exc:
        raise ProtocolExceptionError(
            f"Protocol exceptions could not be read from {path}: {exc}"
        ) from exc


def _write_exceptions(
    project: Project, rows: Dict[ExceptionKey, Dict[str, str]]
) -> None:
    output = ["\t".join(FIELDS) + "\n"]
    for key in sorted(rows):
        row = rows[key]
        values = []
        for field in FIELDS:
            value = str(row.get(field, "") or "")
            values.append(value.replace("\t", " ").replace("\r", " ").replace("\n", " "))
        output.append("\t".join(values) + "\n")
    atomic_write_text(protocol_exception_path(project), "".join(output), mode=0o664)


def _audit(project: Project, record: Dict[str, Any]) -> None:
    path = Path(project.audit_dir) / "protocol_exceptions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def _current_finding(project: Project, issue: Dict[str, Any]) -> Dict[str, Any]:
    """Re-evaluate the committed session directly before accepting a finding."""

    subject = str(issue.get("subject", ""))
    session = str(issue.get("session", ""))
    try:
        validate_ingest_target(project, subject, session)
    except IngestValidationError as exc:
        raise ProtocolExceptionError(str(exc)) from exc
    if not (Path(project.bids_dir) / subject / session).is_dir():
        raise ProtocolExceptionError(
            "Acceptance currently requires a committed physical BIDS session."
        )
    result = evaluate_bids_protocol(
        project.bids_dir, subject, session, Ruleset.load(project.rules_path)
    )
    for current in result.get("issues", []):
        if (
            current.get("code") == issue.get("code")
            and str(current.get("sequence", "")) == str(issue.get("sequence", ""))
            and _evidence(current.get("expected")) == _evidence(issue.get("expected"))
            and _evidence(current.get("observed")) == _evidence(issue.get("observed"))
        ):
            return current
    raise ProtocolExceptionError(
        "The protocol finding changed after the preview. Rescan and review it again."
    )


def accept_protocol_missing(
    project: Project,
    issue: Dict[str, Any],
    reason: str,
    actor: str,
    role: str,
) -> Dict[str, Any]:
    """Accept one exact missing-sequence finding without modifying imaging data."""

    if issue.get("category") != "protocol" or issue.get("code") != ALLOWED_CODE:
        raise ProtocolExceptionError(
            "Only a protocol_series_missing finding can be accepted with this action."
        )
    if str(issue.get("project_id") or project.id) != project.id:
        raise ProtocolExceptionError("The protocol finding belongs to another project.")
    if str(issue.get("job_status", "")) not in {"committed", "completed"} and not any(
        status in {"committed", "completed"}
        for status in issue.get("related_statuses", [])
    ):
        raise ProtocolExceptionError(
            "Acceptance requires a committed/completed protocol finding."
        )
    reason = str(reason or "").strip()
    actor = str(actor or "").strip()
    role = str(role or "").strip()
    if not actor:
        raise ProtocolExceptionError("An authenticated actor is required.")
    if role not in ACCEPTANCE_ROLES:
        raise ProtocolExceptionError(
            "Protocol acceptance requires an RA, analyst or admin role."
        )
    if not reason:
        raise ProtocolExceptionError("A documented reason is required.")

    key = _key_from_row(
        {
            "participant_id": issue.get("subject", ""),
            "session_id": issue.get("session", ""),
            "code": issue.get("code"),
            "sequence": issue.get("sequence", ""),
        }
    )
    path = protocol_exception_path(project)
    with file_lock(path.with_suffix(".lock")):
        rows = protocol_exceptions(project)
        _current_finding(project, issue)
        timestamp = datetime.now(timezone.utc).isoformat()
        backup_dir = (
            Path(project.backup_dir)
            / f"protocol_exceptions_{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')}"
        )
        backup_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, backup_dir / path.name)
        rows[key] = {
            "participant_id": key[0],
            "session_id": key[1],
            "code": key[2],
            "sequence": key[3],
            "expected": _evidence(issue.get("expected")),
            "observed": _evidence(issue.get("observed")),
            "reason": reason,
            "actor": actor,
            "role": role,
            "updated_at": timestamp,
        }
        _write_exceptions(project, rows)
        record = {
            "timestamp": timestamp,
            "actor": actor,
            "role": role,
            "action": "accept_protocol_missing",
            "project_id": project.id,
            "subject": key[0],
            "session": key[1],
            "code": key[2],
            "sequence": key[3],
            "expected": _evidence(issue.get("expected")),
            "observed": _evidence(issue.get("observed")),
            "reason": reason,
            "backup": str(backup_dir),
        }
        _audit(project, record)
        return record


def apply_protocol_exceptions(
    project: Project, issues: List[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Suppress only exact accepted findings and return visible history rows."""

    exceptions = protocol_exceptions(project)
    filtered = []
    accepted_keys = set()
    for issue in issues:
        exception_key = (
            str(issue.get("subject", "")),
            str(issue.get("session", "")),
            str(issue.get("code", "")),
            str(issue.get("sequence", "")),
        )
        accepted = exceptions.get(exception_key)
        if (
            accepted
            and str(issue.get("project_id") or project.id) == project.id
            and issue.get("category") == "protocol"
            and _evidence(accepted.get("expected")) == _evidence(issue.get("expected"))
            and _evidence(accepted.get("observed")) == _evidence(issue.get("observed"))
        ):
            accepted_keys.add(exception_key)
            continue
        filtered.append(issue)

    history = []
    for key, row in sorted(exceptions.items()):
        same_finding = [
            issue
            for issue in issues
            if (
                str(issue.get("subject", "")),
                str(issue.get("session", "")),
                str(issue.get("code", "")),
                str(issue.get("sequence", "")),
            )
            == key
        ]
        state = (
            "accepted"
            if key in accepted_keys
            else "evidence_changed"
            if same_finding
            else "not_current"
        )
        history.append({**row, "state": state})
    return filtered, history
