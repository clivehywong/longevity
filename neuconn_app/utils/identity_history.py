"""Per-session DICOM identity history for authorized study staff.

Normalized hashes drive comparisons. PatientName is retained separately so
project-authorized RAs can verify the participant against study records. Raw
PatientID and birth dates are not stored here.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List

from .paths import atomic_write_json, read_json


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def hash_patient_name(value: Any) -> str:
    normalized = re.sub(r"[^A-Z0-9]+", " ", str(value or "").upper()).strip()
    return _hash(normalized)


def hash_birth_date(value: Any) -> str:
    normalized = re.sub(r"\D", "", str(value or ""))
    return _hash(normalized)


def series_identity_facts(series: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Return distinct identity values; only PatientName is intentionally readable."""

    return {
        key: sorted(
            {
                str(item.get(key, ""))
                for item in series
                if item.get(key)
            }
        )
        for key in (
            "identity_hash",
            "patient_name_hash",
            "birth_date_hash",
            "identity_hash_version",
            "patient_name",
        )
    }


def history_path(identity_dir: Path, subject: str) -> Path:
    return Path(identity_dir) / f"{subject}_sessions.json"


def load_identity_history(path: Path) -> Dict[str, Any]:
    try:
        data = read_json(Path(path))
    except Exception:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return {"version": 1, "sessions": {}}
    return data


def compare_with_history(
    facts: Dict[str, List[str]],
    history: Dict[str, Any],
    target_session: str,
) -> Dict[str, Any]:
    """Compare a new session with other sessions of the same subject."""

    references = [
        (session, record)
        for session, record in sorted((history.get("sessions") or {}).items())
        if session != target_session and isinstance(record, dict)
    ]
    if not references:
        return {"status": "not_checked", "issues": [], "reference_sessions": []}

    issues: List[Dict[str, Any]] = []
    compared = []
    for reference_session, reference in references:
        current_identity = facts.get("identity_hash") or []
        previous_identity = reference.get("identity_hash") or []
        current_version = facts.get("identity_hash_version") or []
        previous_version = reference.get("identity_hash_version") or []
        comparable_identity = (
            current_identity
            and previous_identity
            and current_version == ["2"]
            and previous_version == ["2"]
        )
        if comparable_identity:
            compared.append(reference_session)
            if set(current_identity) != set(previous_identity):
                issues.append(
                    {
                        "code": "identity_dicom_key_mismatch",
                        "category": "identity",
                        "severity": "warn",
                        "message": (
                            f"DICOM PatientID/birth-date identity differs from "
                            f"{reference_session}."
                        ),
                        "reference_session": reference_session,
                    }
                )

        current_names = facts.get("patient_name_hash") or []
        previous_names = reference.get("patient_name_hash") or []
        if current_names and previous_names:
            if reference_session not in compared:
                compared.append(reference_session)
        if current_names and previous_names and set(current_names) != set(previous_names):
            issues.append(
                {
                    "code": "identity_name_mismatch",
                    "category": "identity",
                    "severity": "warn",
                    "message": f"PatientName spelling differs from {reference_session}.",
                    "reference_session": reference_session,
                }
            )

        current_birth = facts.get("birth_date_hash") or []
        previous_birth = reference.get("birth_date_hash") or []
        if current_birth and previous_birth:
            if reference_session not in compared:
                compared.append(reference_session)
        if current_birth and previous_birth and set(current_birth) != set(previous_birth):
            issues.append(
                {
                    "code": "identity_birth_date_mismatch",
                    "category": "identity",
                    "severity": "fail",
                    "message": f"PatientBirthDate differs from {reference_session}.",
                    "reference_session": reference_session,
                }
            )

    status = "not_checked"
    if compared:
        status = "fail" if any(i["severity"] == "fail" for i in issues) else (
            "warn" if issues else "pass"
        )
    return {
        "status": status,
        "issues": issues,
        "reference_sessions": compared,
    }


def record_committed_identity(
    path: Path,
    subject: str,
    session: str,
    facts: Dict[str, List[str]],
) -> None:
    """Add or replace one committed session in the subject's history."""

    history = load_identity_history(Path(path))
    history["subject"] = subject
    history.setdefault("sessions", {})[session] = {
        key: sorted(str(v) for v in values if v)
        for key, values in facts.items()
    }
    atomic_write_json(Path(path), history, mode=0o600)
