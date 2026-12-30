"""Case-centric identity review state and commit gating."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .auth import can_confirm_identity, is_admin, user_role
from .identity_history import (
    compare_with_history,
    history_path,
    load_identity_history,
    series_identity_facts,
)
from .identity_ledger import (
    append_decision,
    current_decisions,
    evidence_fingerprint,
    read_ledger,
)
from .ingest_jobs import job_paths
from .ingest_summary import ACTIVE_STATUSES, COMMITTED_STATUSES, build_ingest_summary
from .paths import atomic_write_json, read_json
from .projects import Project
from .review_navigation import current_review_attempts
from .session_keys import SessionKey
from .subject_admin import _refresh_data_checks
from .t1_identity import load_identity_registry


STRONG_CONFLICT_CODES = {
    "identity_mixed_patients",
    "identity_patient_id_mismatch",
    "identity_birth_date_mismatch",
    "identity_t1_low",
    "identity_duplicate_session",
    "identity_t1_unavailable",
    "identity_stored_key_mismatch",
    "identity_dicom_key_mismatch",
    "identity_history_mismatch",
}


class IdentityCaseNavigationError(ValueError):
    """Raised when an identity link fails project/session/case ownership checks."""


def session_key_for_case(project: Project, case: Dict[str, Any]) -> SessionKey:
    """Return a case's project-scoped session key without changing its case ID."""

    project_id = str(case.get("project_id") or project.id)
    if project_id != project.id:
        raise IdentityCaseNavigationError(
            f"Identity case project {project_id} does not match active project {project.id}"
        )
    key = case.get("session_key")
    if isinstance(key, SessionKey):
        if key.project_id != project_id:
            raise IdentityCaseNavigationError("Identity case session key has the wrong project")
        return key
    return SessionKey(project_id, str(case.get("subject", "")), str(case.get("session", "")))


def cases_for_session(
    project: Project,
    cases: Iterable[Dict[str, Any]],
    key: SessionKey,
) -> List[Dict[str, Any]]:
    if key.project_id != project.id:
        raise IdentityCaseNavigationError(
            f"Identity session project {key.project_id} does not match active project {project.id}"
        )
    return [case for case in cases if session_key_for_case(project, case) == key]


def select_identity_case(
    project: Project,
    cases: Iterable[Dict[str, Any]],
    key: Optional[SessionKey] = None,
    case_id: str = "",
    job_id: str = "",
    code: str = "",
) -> Optional[Dict[str, Any]]:
    """Select an exact case within a session, or a session's representative case."""

    candidates = list(cases)
    if key is not None:
        candidates = cases_for_session(project, candidates, key)
    if case_id:
        selected = next(
            (case for case in candidates if str(case.get("case_id", "")) == str(case_id)),
            None,
        )
        if selected is None:
            raise IdentityCaseNavigationError(
                f"Identity case {case_id} was not found in the requested session"
            )
        return selected
    if job_id:
        candidates = [
            case for case in candidates if str(case.get("job_id", "")) == str(job_id)
        ]
        if not candidates:
            raise IdentityCaseNavigationError(
                f"Identity attempt {job_id} was not found in the requested session"
            )
    if code:
        code_matches = [case for case in candidates if code in (case.get("issue_codes") or [])]
        if not code_matches:
            raise IdentityCaseNavigationError(
                f"Identity issue {code} was not found in the requested case selection"
            )
        candidates = code_matches
    if key is not None or job_id or code:
        if not candidates:
            raise IdentityCaseNavigationError("No identity cases match the requested session")
        return candidates[0]
    return None


def _load_series(job_dir: Path) -> Dict[str, Any]:
    try:
        value = read_json(Path(job_dir) / "series.json")
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _entry_patient_id(job_dir: Path, entry: Dict[str, Any]) -> str:
    primary = entry.get("primary_output") or entry.get("mapping", {}).get(
        "primary_output"
    ) or {}
    series_dir = Path(job_dir) / "dicoms" / Path(
        str(primary.get("nifti", ""))
    ).parent.name
    first = next((path for path in sorted(series_dir.glob("*.dcm"))), None)
    if not first:
        return ""
    try:
        import pydicom

        ds = pydicom.dcmread(str(first), stop_before_pixels=True, force=True)
        return str(getattr(ds, "PatientID", "") or "")
    except Exception:
        return ""


def _review_identifiers(
    job_dir: Path,
    entries: Iterable[Dict[str, Any]],
    extra_names: Optional[Iterable[str]] = None,
) -> tuple[set[str], set[str]]:
    """Return all series names and PatientIDs that must stay out of notes."""

    names = {
        str(entry.get("patient_name", "") or "").strip().lower()
        for entry in entries
        if str(entry.get("patient_name", "") or "").strip()
    }
    for name in extra_names or []:
        normalized = str(name or "").strip().lower()
        if normalized:
            names.add(normalized)
    identifiers = set()
    for entry in entries:
        for value in (
            str(entry.get("patient_id", "") or ""),
            _entry_patient_id(job_dir, entry),
        ):
            value = value.strip().lower()
            if value:
                identifiers.add(value)
    return names, identifiers


def validate_review_note(
    note: str,
    job_dir: Path,
    entries: Optional[Iterable[Dict[str, Any]]] = None,
    extra_names: Optional[Iterable[str]] = None,
) -> None:
    """Reject raw participant identifiers and separated birth-date formats."""

    import re

    text = str(note or "").strip().lower()
    if not text:
        return
    if re.search(r"[a-z]*\d{5,}", text) or re.search(
        r"(?<!\d)(?:(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}"
        r"|\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2})(?!\d)",
        text,
    ):
        raise ValueError(
            "Do not enter PatientID, birth dates, or other numeric identifiers."
        )
    job_dir = Path(job_dir)
    entries = list(entries) if entries is not None else (_load_series(job_dir).get("series") or [])
    names, identifiers = _review_identifiers(job_dir, entries, extra_names)
    if any(value in text for value in names):
        raise ValueError(
            "Do not enter PatientName in the audit note; describe the evidence instead."
        )
    if any(value in text for value in identifiers):
        raise ValueError(
            "Do not enter PatientID or other participant identifiers in the audit note."
        )
    name_tokens = {
        token
        for name in names
        for token in re.split(r"[^a-z0-9]+", name)
        if len(token) >= 2
    }
    if any(
        re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text)
        for token in name_tokens
    ):
        raise ValueError(
            "Do not enter PatientName in the audit note; describe the evidence instead."
        )


def _case_reference_names(cases: Iterable[Dict[str, Any]]) -> set[str]:
    """Collect names shown anywhere in a case, including reference sessions."""

    names = set()
    for case in cases:
        for issue in case.get("issues", []):
            for value in issue.get("patient_names") or []:
                names.add(str(value))
            for values in (issue.get("reference_patient_names") or {}).values():
                for value in values:
                    names.add(str(value))
    return names


def _digits(value: Any) -> str:
    return "".join(char for char in str(value or "") if char.isdigit()).lstrip("0")


def _candidates(
    project: Project, job: Dict[str, Any], issues: List[Dict[str, Any]]
) -> tuple[List[Dict[str, Any]], str]:
    if not job.get("_job_dir"):
        return [], ""
    payload = _load_series(Path(job["_job_dir"]))
    entries = payload.get("series") or []
    codes = {issue.get("code") for issue in issues}
    candidates = []
    anchor = ""
    if "identity_mixed_patients" in codes:
        subject = str(job.get("subject", ""))
        subject_digits = _digits(subject)
        weights = {}
        for entry in entries:
            identity = str(entry.get("identity_hash") or "")
            if identity and entry.get("mapping", {}).get("action") not in ("exclude", "unsupported"):
                weights[identity] = weights.get(identity, 0) + int(entry.get("dicom_count") or 1)
        matching = set()
        if subject_digits:
            for entry in entries:
                patient_id = _entry_patient_id(Path(job["_job_dir"]), entry)
                if patient_id and _digits(patient_id) == subject_digits:
                    identity = str(entry.get("identity_hash") or "")
                    if identity:
                        matching.add(identity)
        if matching:
            anchor = "PatientID matches target subject"
        else:
            stored = load_identity_registry(
                Path(project.identity_dir) / f"{subject}.json"
            ).get(subject, "")
            if stored:
                matching = {stored} & set(weights)
                if matching:
                    anchor = "stored subject identity key"
        if len(matching) != 1:
            # Never infer the correct participant from the largest DICOM count,
            # an empty PatientID, or several identity hashes.
            return [], "No reliable subject identity anchor"
        dominant = next(iter(matching))
        for entry in entries:
            if (
                str(entry.get("identity_hash") or "") not in ("", dominant)
                and entry.get("mapping", {}).get("action") not in ("exclude", "unsupported")
            ):
                candidates.append(entry)
    return candidates, anchor


def _question(codes: set[str]) -> str:
    if "identity_mixed_patients" in codes:
        return "Which series in this upload belong to the assigned participant?"
    if "identity_duplicate_session" in codes:
        return "Is this upload a duplicate of another session?"
    if "identity_name_mismatch" in codes:
        return "Do these PatientName spellings refer to the same participant?"
    if "identity_name_not_checked" in codes:
        return "Can the participant name be verified against the study record?"
    return "Does this imaging belong to the assigned participant and session?"


def _case_status(case: Dict[str, Any], decisions: Dict[str, Dict[str, Any]]) -> str:
    decision = decisions.get(case["case_id"])
    if not decision or decision.get("evidence_sha") != case["evidence_sha"]:
        return "open"
    commit_manifest = str(decision.get("commit_manifest") or "")
    if commit_manifest:
        try:
            manifest = json.loads(Path(commit_manifest).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            return "open"
        if (
            not decision.get("commit_id")
            or manifest.get("commit_id") != decision.get("commit_id")
        ):
            return "open"
    return {
        "confirmed_same": "resolved_same",
        "set_aside": "resolved_set_aside",
        "escalate": "escalated",
    }.get(str(decision.get("decision")), "open")


def _job_evidence_sha(
    project: Project, job: Dict[str, Any], _issues: List[Dict[str, Any]]
) -> str:
    """Fingerprint current evidence, including mapping actions and check artifacts."""

    payload = _load_series(Path(str(job.get("_job_dir", "")))) if job.get("_job_dir") else {}
    series_state = []
    for entry in payload.get("series") or []:
        mapping = entry.get("mapping", {})
        series_state.append(
            {
                "series_uid": entry.get("series_uid"),
                "identity_hash": entry.get("identity_hash"),
                "patient_name_hash": entry.get("patient_name_hash"),
                "birth_date_hash": entry.get("birth_date_hash"),
                "action": mapping.get("action"),
                "target_path": mapping.get("target_path"),
            }
        )
    job_dir = Path(str(job.get("_job_dir", "")))
    history = load_identity_history(
        history_path(project.identity_dir, str(job.get("subject", "")))
    ) if job.get("subject") else {"sessions": {}}
    # Committing the target session updates its own history record. That is an
    # outcome of the reviewed commit, not new reference evidence. Exclude only
    # this target record; changes to other reference sessions still re-arm review.
    reference_history = {
        "sessions": {
            str(session): record
            for session, record in (history.get("sessions") or {}).items()
            if str(session) != str(job.get("session", ""))
        }
    }
    return evidence_fingerprint(
        {
            "subject": job.get("subject"),
            "session": job.get("session"),
            "series": series_state,
            "data_checks": read_json(job_dir / "data_checks.json", {}) if job.get("_job_dir") else {},
            "t1_identity": read_json(job_dir / "t1_identity.json", {}) if job.get("_job_dir") else {},
            "identity_comparison": read_json(job_dir / "identity_comparison.json", {}) if job.get("_job_dir") else {},
            "reference_history": reference_history,
        }
    )


def _current_identity_attempts(project: Project) -> List[Dict[str, Any]]:
    """Return active post-commit re-uploads without reviving superseded jobs."""

    from .ingest_jobs import list_jobs

    return [
        job
        for job in current_review_attempts(list_jobs(project, limit=100000))
        if job.get("status") in ACTIVE_STATUSES
    ]


def _include_current_identity_attempts(
    project: Project, summary: Dict[str, Any]
) -> Dict[str, Any]:
    """Add exact-attempt identity findings omitted by Dashboard deduplication."""

    issues = list(summary.get("issues", []))
    represented = {
        str(issue.get("job_id") or "")
        for issue in issues
        if issue.get("category") == "identity" and issue.get("job_id")
    }
    identity_context = None
    for job in _current_identity_attempts(project):
        job_id = str(job.get("job_id") or "")
        if not job_id or job_id in represented:
            continue
        if identity_context is None:
            from .ingest_jobs import list_jobs
            from .ingest_summary import _identity_name_context

            identity_context = _identity_name_context(
                project, list_jobs(project, limit=100000)
            )
        exact = build_ingest_summary(
            project,
            job_id=job_id,
            identity_only=True,
            identity_context=identity_context,
        )
        issues.extend(
            issue
            for issue in exact.get("issues", [])
            if str(issue.get("job_id") or "") == job_id
        )
        represented.add(job_id)
    return {**summary, "issues": issues}


def build_identity_cases(
    project: Project,
    job_id: str = "",
    summary: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Derive cases from identity issues and the latest ledger state."""

    if summary is None:
        summary = build_ingest_summary(project, job_id=job_id, identity_only=True)
        if not job_id:
            summary = _include_current_identity_attempts(project, summary)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for issue in summary.get("issues", []):
        if issue.get("category") != "identity":
            continue
        key = str(issue.get("job_id") or "") or (
            f"{issue.get('subject')}/{issue.get('session')}"
        )
        key = f"{key}|{issue.get('code')}"
        grouped.setdefault(key, []).append(issue)

    from .ingest_jobs import list_jobs

    job_records = {job["job_id"]: job for job in list_jobs(project, limit=100000)}
    decisions = current_decisions(project)
    cases = []
    for key, issues in grouped.items():
        job_id = str(issues[0].get("job_id") or "")
        job = dict(job_records.get(job_id, {}))
        if not job:
            job = {
                "job_id": "",
                "subject": issues[0].get("subject"),
                "session": issues[0].get("session"),
                "status": issues[0].get("job_status", "committed"),
                "_job_dir": issues[0].get("job_dir", ""),
            }
        codes = {str(issue.get("code")) for issue in issues}
        candidates, identity_anchor = _candidates(project, job, issues)
        preparation = (
            read_json(
                Path(str(job.get("_job_dir", ""))) / "commit" / "protocol_recovery_mapping.json",
                {},
            )
            if job.get("_job_dir")
            else {}
        )
        # Preserve the existing job/code case ID exactly. SessionKey is added as
        # navigation metadata only and must never rekey ledger history.
        case_id = hashlib.sha256(
            f"{project.id}|{key}".encode("utf-8")
        ).hexdigest()[:16]
        status = str(job.get("status", "committed"))
        t1_status = (
            read_json(Path(str(job.get("_job_dir", ""))) / "t1_identity.json", {}).get(
                "status", ""
            )
            if job.get("_job_dir")
            else ""
        )
        strong_conflict = bool(codes & STRONG_CONFLICT_CODES) or t1_status == "unavailable"
        case = {
            "case_id": case_id,
            "project_id": project.id,
            "session_key": SessionKey(
                project.id, str(job.get("subject", "")), str(job.get("session", ""))
            ),
            "subject": str(job.get("subject", "")),
            "session": str(job.get("session", "")),
            "job_id": job_id,
            "job_dir": str(job.get("_job_dir", "")),
            "job_status": status,
            "created_at": str(job.get("created_at", "") or ""),
            "source_kind": str(job.get("source_kind", "") or ""),
            "series_count": job.get("series_count"),
            "preparation_note": str(preparation.get("reason", "") or ""),
            "scope": "committed" if status in COMMITTED_STATUSES else "pending",
            "question": _question(codes),
            "issue_codes": sorted(codes),
            "issues": issues,
            "candidates": candidates,
            "identity_anchor": identity_anchor,
            "strong_conflict": strong_conflict,
            "evidence_sha": _job_evidence_sha(project, job, issues),
        }
        case["status"] = _case_status(case, decisions)
        case["decision"] = decisions.get(case_id, {})
        cases.append(case)

    # A set-aside can remove the original finding from the current summary.
    # Preserve that resolved case as read-only history without inventing issue
    # codes or hiding any genuinely newer finding.
    current_case_ids = {case["case_id"] for case in cases}
    current_attempt_ids = {
        str(job.get("job_id") or "")
        for job in current_review_attempts(job_records.values())
        if job.get("job_id")
    }
    for history_id, decision in decisions.items():
        if history_id in current_case_ids:
            continue
        if decision.get("decision") not in ("confirmed_same", "set_aside"):
            continue
        job_id = str(decision.get("job_id", ""))
        # Keep the append-only ledger, but do not resurrect a cancelled or
        # pre-commit-superseded upload as a resolved case in the current queue.
        # Resolved set-aside cases on current attempts remain available below.
        if job_id and job_id not in current_attempt_ids:
            continue
        job = job_records.get(job_id, {})
        subject = str(decision.get("subject") or job.get("subject", ""))
        session = str(decision.get("session") or job.get("session", ""))
        status = str(job.get("status") or "committed")
        historical = {
            "case_id": history_id,
            "project_id": project.id,
            "session_key": SessionKey(project.id, subject, session),
            "subject": subject,
            "session": session,
            "job_id": job_id,
            "job_dir": str(job.get("_job_dir", "")),
            "job_status": status,
            "created_at": str(job.get("created_at", "") or ""),
            "source_kind": str(job.get("source_kind", "") or ""),
            "series_count": job.get("series_count"),
            "preparation_note": "",
            "scope": "committed" if status in COMMITTED_STATUSES else "pending",
            "question": "Review the recorded identity decision for this session.",
            "historical": True,
            "issue_codes": list(decision.get("issue_codes") or []),
            "issues": [],
            "candidates": [],
            "identity_anchor": "",
            "strong_conflict": False,
            "evidence_sha": str(decision.get("evidence_sha", "")),
            "decision": decision,
        }
        historical["status"] = _case_status(historical, decisions)
        cases.append(historical)

    cases.sort(
        key=lambda case: (
            {"open": 0, "escalated": 1, "resolved_same": 2, "resolved_set_aside": 3}.get(case["status"], 4),
            case["scope"] != "pending",
            case["subject"],
            case["session"],
        )
    )
    return cases


def filter_unresolved_issues(
    project: Project,
    issues: Iterable[Dict[str, Any]],
    summary: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Hide issues with a current resolved case while preserving case history."""

    resolved_keys = set()
    for case in build_identity_cases(project, summary=summary):
        if case.get("historical") or not str(case.get("status", "")).startswith("resolved"):
            continue
        key = str(case.get("job_id") or "") or (
            f"{case.get('subject')}/{case.get('session')}"
        )
        for code in case.get("issue_codes") or []:
            resolved_keys.add((key, str(code)))
    return [
        issue for issue in issues
        if (
            str(issue.get("job_id") or "")
            or f"{issue.get('subject')}/{issue.get('session')}",
            str(issue.get("code") or ""),
        ) not in resolved_keys
    ]


def record_case_decision(
    project: Project,
    case: Dict[str, Any],
    decision: str,
    note: str,
    user: Dict[str, Any],
) -> Dict[str, Any]:
    """Validate current evidence before recording an authorized decision.

    Scope note: the capability and role are evaluated on the ``user`` mapping
    that the caller supplies. This utility does **not** re-resolve the account
    from the users file; freshness is the caller's responsibility. The app
    refreshes ``auth_user`` from the users file on every bootstrap through
    ``auth.require_login``, so a page-rendered decision is evaluated against a
    current record, but a direct caller must pass a freshly resolved account.
    """

    actor = str(user.get("username", "unknown"))
    # Record the account's real role. An analyst decision must never be
    # audited as "ra", and an unknown role fails closed instead of being
    # silently downgraded.
    role = user_role(user)
    if not role:
        raise ValueError("An authenticated user with a valid role is required.")
    fresh = next(
        (
            item
            for item in build_identity_cases(project, job_id=str(case.get("job_id", "")))
            if item["case_id"] == case["case_id"]
            and (not item.get("historical") or item.get("status") in ("open", "escalated"))
        ),
        None,
    )
    if fresh is None or fresh.get("evidence_sha") != case.get("evidence_sha"):
        raise ValueError("Evidence changed since this case was opened. Rescan before deciding.")
    case = fresh
    if (
        decision == "confirmed_same"
        and case.get("strong_conflict")
        and not can_confirm_identity(user)
    ):
        raise ValueError(
            "A strong identity conflict requires an administrator or an "
            "authorized identity reviewer."
        )
    if len(str(note or "").strip()) < 10:
        raise ValueError("A review note of at least 10 characters is required.")
    validate_review_note(
        note,
        Path(case["job_dir"]),
        extra_names=_case_reference_names([case]),
    )

    evidence_sha = case["evidence_sha"]
    if decision == "set_aside":
        if case.get("scope") != "pending":
            raise ValueError("Committed sessions are read-only; request an admin quarantine review.")
        candidates = case.get("candidates") or []
        if not candidates:
            raise ValueError("No specific series can be set aside for this case.")
        job_dir = Path(case["job_dir"])
        payload = _load_series(job_dir)
        candidate_uids = {str(entry.get("series_uid") or "") for entry in candidates}
        if "" in candidate_uids:
            raise ValueError("Cannot set aside a series with an empty SeriesInstanceUID.")
        matched = 0
        for entry in payload.get("series", []):
            if str(entry.get("series_uid") or "") in candidate_uids:
                mapping = entry.setdefault("mapping", {})
                mapping["action"] = "exclude"
                previous_reason = str(mapping.get("reason", "") or "").strip()
                mapping["reason"] = (
                    previous_reason + " | Identity review: " + note.strip()
                    if previous_reason
                    else note.strip()
                )
                matched += 1
        if matched != len(candidates):
            raise ValueError("The flagged series changed before the decision. Rescan the case.")
        atomic_write_json(job_paths(job_dir)["series_json"], payload, mode=0o600)
        _refresh_data_checks(project, job_dir, str(case["subject"]))
        included = [
            entry
            for entry in payload.get("series", [])
            if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
        ]
        comparison = compare_with_history(
            series_identity_facts(included),
            load_identity_history(history_path(project.identity_dir, case["subject"])),
            str(case.get("session", "")),
        )
        atomic_write_json(
            job_paths(job_dir)["identity_comparison_json"], comparison, mode=0o600
        )
        from .ingest_jobs import load_job

        current_job = load_job(job_dir)
        current_job["_job_dir"] = str(job_dir)
        evidence_sha = _job_evidence_sha(project, current_job, [])
    return append_decision(
        project,
        case_id=case["case_id"],
        decision=decision,
        note=note,
        actor=actor,
        role=role,
        evidence_sha=evidence_sha,
        job_id=str(case.get("job_id", "")),
        subject=str(case.get("subject", "")),
        session=str(case.get("session", "")),
        issue_codes=list(case.get("issue_codes") or []),
    )


def open_cases_for_job(project: Project, job_id: str) -> List[Dict[str, Any]]:
    return [
        case for case in build_identity_cases(project, job_id=job_id)
        if case.get("job_id") == job_id
        and not case.get("historical")
        and case.get("status") in ("open", "escalated")
    ]


def required_identity_cases(
    project: Project, job_id: str
) -> List[Dict[str, Any]]:
    """Return every open, escalated, or stale case that blocks this attempt."""

    from .ingest_jobs import list_jobs

    cases = build_identity_cases(project, job_id=job_id)
    job_cases = [
        case for case in cases
        if case.get("job_id") == job_id and not case.get("historical")
    ]
    unresolved = [case for case in job_cases if case.get("status") in ("open", "escalated")]
    job = next((job for job in list_jobs(project, limit=100000) if job.get("job_id") == job_id), None)
    if job is None:
        from .bids_commit import CommitError

        raise CommitError(f"Cannot resolve ingest job {job_id} for identity review.")

    latest_by_case = {}
    for event in read_ledger(project):
        if event.get("job_id") == job_id:
            latest_by_case[event.get("case_id")] = event
    current_by_case = {case["case_id"]: case for case in job_cases}
    current_sha = _job_evidence_sha(project, job, []) if latest_by_case else ""
    stale = []
    for case_id, event in latest_by_case.items():
        if case_id in current_by_case:
            continue  # Open/current cases are handled by their recomputed status.
        if event.get("decision") == "set_aside" and event.get("evidence_sha") != current_sha:
            stale.append(
                {
                    "case_id": case_id,
                    "job_id": job_id,
                    "job_dir": str(job.get("_job_dir", "")),
                    "job_status": str(job.get("status", "")),
                    "subject": job.get("subject"),
                    "session": job.get("session"),
                    "scope": "committed",
                    "question": "Review the recorded identity decision for this session.",
                    "issue_codes": list(event.get("issue_codes") or []),
                    "issues": [],
                    "historical": True,
                    "evidence_sha": current_sha,
                }
            )
    return unresolved + stale


def assert_identity_gate(
    project: Project,
    job_id: str,
    *,
    actor: str,
    is_admin: bool = False,
    override_reason: str = "",
) -> List[Dict[str, Any]]:
    """Block unresolved/stale decisions and return cases for a successful override."""

    from .ingest_jobs import list_jobs

    job = next(
        (item for item in list_jobs(project, limit=100000) if item.get("job_id") == job_id),
        None,
    )
    if job is None:
        from .bids_commit import CommitError

        raise CommitError(f"Cannot resolve ingest job {job_id} for identity review.")
    if job.get("status") != "review_ready":
        from .bids_commit import CommitError

        raise CommitError(
            f"Job {job_id} is {job.get('status')}; only review-ready ingest attempts can be committed."
        )
    required = required_identity_cases(project, job_id)
    if required and not (is_admin and len(override_reason.strip()) >= 10):
        from .bids_commit import CommitError

        raise CommitError(
            f"{len(required)} identity case(s) require review or evidence has changed "
            "since the last decision."
        )
    # Return override cases to the caller. The ledger is written only after the
    # BIDS commit succeeds, never for an attempted/failed commit.
    return required if is_admin and override_reason.strip() else []


def record_identity_overrides(
    project: Project,
    job: Dict[str, Any],
    cases: List[Dict[str, Any]],
    actor: str,
    reason: str,
    commit_manifest: Optional[Path] = None,
    commit_id: str = "",
) -> List[str]:
    """Write successful admin override decisions after the BIDS commit."""

    if not cases:
        return []
    if len(reason.strip()) < 10:
        from .bids_commit import CommitError

        raise CommitError("An identity override reason of at least 10 characters is required.")
    case = cases[0]
    validate_review_note(
        reason,
        Path(case["job_dir"]),
        extra_names=_case_reference_names(cases),
    )
    overridden = []
    manifest_reference = str(commit_manifest or "")
    for case in cases:
        append_decision(
            project,
            case_id=case["case_id"],
            decision="confirmed_same",
            note=reason.strip(),
            actor=actor,
            role="admin",
            evidence_sha=case["evidence_sha"],
            job_id=str(job.get("job_id", "")),
            subject=str(job.get("subject", "")),
            session=str(job.get("session", "")),
            issue_codes=list(case.get("issue_codes") or []),
            commit_manifest=manifest_reference,
            commit_id=commit_id,
        )
        overridden.append(case["case_id"])
    return overridden
