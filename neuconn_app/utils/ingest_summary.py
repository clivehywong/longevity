"""Build the categorized DICOM ingest exception summary.

This module is deliberately independent of Streamlit. It reads existing job
artifacts and committed BIDS metadata, and never writes to BIDS.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

from .bids_mapping import Ruleset
from .identity_history import (
    hash_patient_name,
    history_path,
    load_identity_history,
)
from .ingest_jobs import list_jobs
from .ingest_validation import session_overrides as _read_session_overrides
from .paths import atomic_write_json, read_json
from .protocol_checks import evaluate_bids_protocol, evaluate_job_protocol
from .protocol_exceptions import apply_protocol_exceptions
from .projects import Project

if TYPE_CHECKING:
    from .ingest_sessions import SessionInventoryRecord


ACTIVE_STATUSES = {"created", "queued", "extracting", "mapping", "review_ready"}
COMMITTED_STATUSES = {"committed", "completed"}
CATEGORIES = ("coverage", "identity", "protocol", "integrity")
PROTOCOL_CACHE_VERSION = "1"
NON_IMAGE_DESCRIPTIONS = ("phoenixzipreport", "aahead_scout")
IdentityNameContext = Tuple[
    Dict[Tuple[str, str], List[str]], Dict[Tuple[str, str], List[str]]
]


def _included_patient_names(payload: Dict[str, Any]) -> List[str]:
    """Return names only from series still included after mapping decisions."""

    return sorted(
        {
            str(entry.get("patient_name", "")).strip()
            for entry in payload.get("series") or []
            if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
            and str(entry.get("patient_name", "")).strip()
        }
    )


def _non_image_description(value: Any) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in NON_IMAGE_DESCRIPTIONS)


def _load(path: Path) -> Dict[str, Any]:
    try:
        value = read_json(Path(path))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _issue(
    job: Dict[str, Any],
    code: str,
    category: str,
    severity: str,
    message: str,
    *,
    sequence: str = "",
    expected: Any = None,
    observed: Any = None,
    target: str = "",
) -> Dict[str, Any]:
    return {
        "code": code,
        "category": category,
        "severity": severity,
        "project_id": str(job.get("project_id", "")),
        "subject": str(job.get("subject", "")),
        "session": str(job.get("session", "")),
        "job_id": str(job.get("job_id", "")),
        "job_status": str(job.get("status", "")),
        "job_dir": str(job.get("_job_dir", "")),
        "sequence": sequence,
        "message": message,
        "expected": expected,
        "observed": observed,
        "target": target,
    }


def _data_check_issues(job: Dict[str, Any], checks: Dict[str, Any]) -> List[Dict[str, Any]]:
    issues = []
    if int(checks.get("patient_identity_count") or 0) > 1:
        issues.append(
            _issue(
                job,
                "identity_mixed_patients",
                "identity",
                "fail",
                "The upload contains more than one DICOM patient identity. "
                "Exclude the foreign series before commit.",
            )
        )
    if checks.get("subject_id_match") is False:
        issues.append(
            _issue(
                job,
                "identity_patient_id_mismatch",
                "identity",
                "fail",
                "DICOM PatientID does not match the target subject ID.",
            )
        )
    if int(checks.get("study_uid_count") or 0) > 1:
        issues.append(
            _issue(
                job,
                "integrity_multiple_studies",
                "integrity",
                "warn",
                f"The upload contains {checks['study_uid_count']} different studies.",
            )
        )
    for gap in checks.get("instance_gaps") or []:
        if _non_image_description(gap.get("description")):
            continue
        issues.append(
            _issue(
                job,
                "integrity_instance_gap",
                "integrity",
                "warn",
                f"Series {gap.get('series_number')} ({gap.get('description', '')}) "
                f"has {gap.get('missing_instances', 0)} missing DICOM instance(s).",
                observed=gap.get("missing_numbers") or [],
            )
        )

    represented = {
        "DICOM files contain more than one patient identity. This job may mix two subjects.",
        "DICOM PatientID does not match the target subject ID.",
    }
    for message in checks.get("failures") or []:
        if str(message) not in represented:
            issues.append(
                _issue(job, "integrity_dicom_failure", "integrity", "fail", str(message))
            )
    return issues


def _identity_issues(job: Dict[str, Any], identity: Dict[str, Any]) -> List[Dict[str, Any]]:
    status = str(identity.get("status", "not_applicable"))
    if status not in ("warn", "fail", "unavailable"):
        return []
    code = str(identity.get("code") or "")
    if not code:
        reason = str(identity.get("reason", "")).lower()
        if "duplicate" in reason or "identical to" in reason:
            code = "identity_duplicate_session"
        elif "identity" in reason and "key" in reason:
            code = "identity_stored_key_mismatch"
        elif status == "warn":
            code = "identity_t1_warn"
        elif status == "unavailable":
            code = "identity_t1_unavailable"
        else:
            code = "identity_t1_low"
    severity = "warn" if status == "warn" else "fail"
    message = str(identity.get("reason") or f"T1 identity status: {status}")
    return [
        _issue(
            job,
            code,
            "identity",
            severity,
            message,
            observed=identity.get("best_score"),
        )
    ]


def _series_issues(
    job: Dict[str, Any], payload: Dict[str, Any], ruleset: Ruleset
) -> List[Dict[str, Any]]:
    issues = []
    for entry in payload.get("series") or []:
        mapping = entry.get("mapping", {})
        description = str(entry.get("description", ""))
        number = entry.get("series_number")
        if (
            entry.get("conversion_error")
            and mapping.get("action") not in ("exclude", "unsupported")
            and not _non_image_description(description)
        ):
            issues.append(
                _issue(
                    job,
                    "integrity_conversion_failed",
                    "integrity",
                    "fail",
                    f"Series {number} ({description}) could not be converted.",
                    sequence=str(mapping.get("label", "") or ""),
                )
            )
        if mapping.get("action") == "review":
            issues.append(
                _issue(
                    job,
                    "integrity_mapping_unresolved",
                    "integrity",
                    "fail",
                    f"Series {number} ({description}) still needs a mapping decision. "
                    + str(mapping.get("reason", "")),
                    sequence=str(mapping.get("label", "") or ""),
                    target=str(mapping.get("target_path", "") or ""),
                )
            )
    return issues


def _protocol_issues(
    job: Dict[str, Any], result: Dict[str, Any]
) -> List[Dict[str, Any]]:
    return [
        _issue(
            job,
            str(item.get("code", "protocol_mismatch")),
            "protocol",
            str(item.get("severity", "warn")),
            str(item.get("message", "Protocol mismatch.")),
            sequence=str(item.get("sequence", "") or ""),
            expected=item.get("expected"),
            observed=item.get("observed"),
            target=str(item.get("target", "") or ""),
        )
        for item in result.get("issues") or []
    ]


def _merge_duplicate_protocol_issues(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge the same finding reported for pending and committed copies."""

    merged: Dict[tuple, Dict[str, Any]] = {}
    order = []
    for issue in issues:
        if issue.get("category") != "protocol":
            order.append(("plain", issue))
            continue
        key = (
            issue.get("subject"),
            issue.get("session"),
            issue.get("code"),
            issue.get("sequence"),
            repr(issue.get("expected")),
            repr(issue.get("observed")),
        )
        order.append(("key", key))
        statuses = set(issue.get("related_statuses") or [issue.get("job_status")])
        if key not in merged:
            merged[key] = dict(issue)
            merged[key]["related_statuses"] = sorted(str(v) for v in statuses if v)
            continue
        current = merged[key]
        statuses.update(current.get("related_statuses") or [])
        current["related_statuses"] = sorted(str(v) for v in statuses if v)
        # Prefer the actionable pending record while retaining the detailed message.
        if current.get("job_status") in COMMITTED_STATUSES and issue.get("job_status") not in COMMITTED_STATUSES:
            related = current["related_statuses"]
            current.update(issue)
            current["related_statuses"] = related
        if "expected" in str(issue.get("message", "")).lower():
            current["message"] = issue["message"]
    result = []
    for kind, value in order:
        if kind == "plain":
            result.append(value)
        elif merged.get(value) is not None:
            result.append(merged.pop(value))
    return result


def _job_issues(
    job: Dict[str, Any],
    ruleset: Ruleset,
    project: Project,
    *,
    identity_only: bool = False,
) -> List[Dict[str, Any]]:
    status = str(job.get("status", ""))
    if status == "failed":
        return [
            _issue(
                job,
                "integrity_worker_failed",
                "integrity",
                "fail",
                "The ingest worker failed. Open the job log for details.",
            )
        ]
    if status not in ACTIVE_STATUSES and status not in COMMITTED_STATUSES:
        return []

    job_dir = Path(str(job.get("_job_dir", "")))
    issues = []
    issues.extend(_data_check_issues(job, _load(job_dir / "data_checks.json")))
    issues.extend(_identity_issues(job, _load(job_dir / "t1_identity.json")))
    comparison = _load(job_dir / "identity_comparison.json")
    for item in comparison.get("issues") or []:
        if item.get("code") == "identity_name_mismatch":
            continue  # Computed across all available sessions below.
        issues.append(
            _issue(
                job,
                str(item.get("code", "identity_history_mismatch")),
                "identity",
                str(item.get("severity", "warn")),
                str(item.get("message", "DICOM identity differs between sessions.")),
            )
        )

    payload = _load(job_dir / "series.json")
    current_names = sorted(
        {
            str(entry.get("patient_name", "")).strip()
            for entry in payload.get("series") or []
            if str(entry.get("patient_name", "")).strip()
        }
    )
    history = load_identity_history(
        history_path(project.identity_dir, str(job.get("subject", "")))
    ) if job_dir else {"sessions": {}}
    reference_names = {
        session: list(record.get("patient_name") or [])
        for session, record in (history.get("sessions") or {}).items()
        if session != job.get("session") and record.get("patient_name")
    }
    for issue in issues:
        if issue.get("category") == "identity":
            issue["patient_names"] = current_names
            issue["reference_patient_names"] = reference_names

    if not identity_only:
        issues.extend(_series_issues(job, payload, ruleset))
        if status in ACTIVE_STATUSES and payload:
            # Review actions can change after the worker finishes. Recompute from
            # the current series.json so exclusions/remaps never leave stale issues.
            issues.extend(_protocol_issues(job, evaluate_job_protocol(payload, ruleset)))
    return issues


def _select_jobs(jobs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep the latest committed job and latest live job per subject/session."""

    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for job in jobs:
        if job.get("status") == "cancelled":
            continue
        grouped.setdefault((str(job.get("subject")), str(job.get("session"))), []).append(job)
    selected = []
    for group in grouped.values():
        committed = [j for j in group if j.get("status") in COMMITTED_STATUSES]
        live = [j for j in group if j.get("status") in ACTIVE_STATUSES or j.get("status") == "failed"]
        if committed:
            selected.append(committed[0])
            if live:
                # A live job is a genuine re-upload only when it was created
                # after the committed session was finalized. Older pending or
                # failed duplicates are superseded by the committed record.
                committed_time = str(
                    committed[0].get("committed_at")
                    or committed[0].get("created_at")
                    or committed[0].get("job_id", "")
                )
                visible_live = [
                    job for job in live
                    if str(job.get("created_at") or job.get("job_id", "")) > committed_time
                ]
                if visible_live:
                    selected.append(visible_live[0])
        elif live:
            selected.append(live[0])
    return selected


def _session_overrides(project: Project) -> Dict[Tuple[str, str], Dict[str, str]]:
    """Compatibility wrapper around the shared fail-closed override reader."""

    return _read_session_overrides(project)


def _coverage_from_inventory(
    project: Project,
    records: Iterable["SessionInventoryRecord"],
) -> List[Dict[str, Any]]:
    """Project canonical session records into the legacy coverage table."""

    rows = []
    for record in records:
        if not record.expected:
            continue
        if not (
            record.registered
            or record.bids_present
            or record.attempts
            or "inbox" in record.sources
            or record.override_status
        ):
            continue
        live = record.representative_live
        committed = record.representative_committed
        failed = record.representative_failed
        if record.override_status:
            status = "not_expected"
            job_id = ""
        elif live is not None and live.status in ACTIVE_STATUSES:
            status = live.status
            job_id = live.job_id
        elif record.bids_present:
            status = "committed"
            job_id = committed.job_id if committed else ""
        elif record.missing_bids_discrepancy:
            status = "missing_bids"
            job_id = committed.job_id if committed else ""
        elif failed is not None:
            status = "failed"
            job_id = failed.job_id
        elif record.inbox_files:
            status = "inbox"
            job_id = ""
        else:
            status = "missing"
            job_id = ""
        rows.append(
            {
                "project_id": record.project_id,
                "subject": record.subject,
                "session": record.session,
                "status": status,
                "job_id": job_id,
                "inbox_files": record.inbox_files,
                "notes": record.override_notes,
            }
        )
    return rows


def _coverage(
    project: Project,
    jobs: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Compatibility wrapper deriving coverage from the canonical inventory."""

    from .ingest_sessions import list_session_inventory

    return _coverage_from_inventory(
        project, list_session_inventory(project, jobs=jobs)
    )


def _inbox_signature(session_dir: Path) -> Dict[str, Any]:
    """Cheap change signature for an append-mostly DICOM session folder."""

    series = []
    root_files = []
    for path in sorted(session_dir.iterdir()):
        try:
            if path.is_dir():
                series.append([path.name, int(path.stat().st_mtime)])
            elif path.is_file():
                root_files.append([path.name, int(path.stat().st_mtime), path.stat().st_size])
        except OSError:
            continue
    return {
        "mtime": int(session_dir.stat().st_mtime),
        "series": series,
        "root_files": root_files,
    }


def _inbox_patient_names(
    project: Project, subject: Optional[str] = None
) -> Dict[Tuple[str, str], List[str]]:
    """Read and cache PatientName from one DICOM per inbox series directory."""

    from .metadata_index import query_dicom_patient_names

    cache_path = Path(project.ingest_dir) / "patient_name_cache.json"
    cache = _load(cache_path)
    cached_sessions = cache.setdefault("sessions", {})
    changed = False
    try:
        import pydicom
    except ImportError:
        pydicom = None
    result: Dict[Tuple[str, str], List[str]] = {}
    inbox = Path(project.dicom_dir)
    if subject:
        candidate = inbox / subject
        subject_dirs = [candidate] if candidate.is_dir() else []
    else:
        subject_dirs = sorted(inbox.glob("sub-*"))
    for subject_dir in subject_dirs:
        if not subject_dir.is_dir():
            continue
        session_sources = [
            (path, path.name)
            for path in sorted(subject_dir.glob("ses-*"))
            if path.is_dir()
        ]
        if not session_sources and any(path.is_dir() for path in subject_dir.iterdir()):
            # Legacy exports may be sub-XXX/<series>/... with no session folder.
            # Keep the session empty rather than guessing ses-01 or ses-02.
            session_sources = [(subject_dir, "")]
        for session_dir, session_label in session_sources:
            try:
                indexed_names = query_dicom_patient_names(project, session_dir)
            except Exception:
                indexed_names = None
            if indexed_names is not None:
                if indexed_names:
                    result[(subject_dir.name, session_label)] = indexed_names
                continue
            key = f"{subject_dir.name}/{session_label}"
            try:
                signature = _inbox_signature(session_dir)
            except OSError:
                continue
            cached = cached_sessions.get(key) or {}
            if cached.get("signature") == signature:
                names = list(cached.get("names") or [])
                if names:
                    result[(subject_dir.name, session_label)] = names
                continue

            changed = True
            candidates = []
            series_dirs = [path for path in session_dir.iterdir() if path.is_dir()]
            if series_dirs:
                for series_dir in sorted(series_dirs):
                    first = next(
                        (path for path in sorted(series_dir.rglob("*")) if path.is_file()),
                        None,
                    )
                    if first:
                        candidates.append(first)
            else:
                candidates.extend(
                    path for path in sorted(session_dir.iterdir()) if path.is_file()
                )
            names = set()
            if pydicom is not None:
                for path in candidates:
                    try:
                        ds = pydicom.dcmread(
                            str(path), stop_before_pixels=True, force=True
                        )
                    except Exception:
                        continue
                    name = str(getattr(ds, "PatientName", "") or "").strip()
                    if name:
                        names.add(name)
            cached_sessions[key] = {
                "signature": signature,
                "names": sorted(names),
            }
            if names:
                result[(subject_dir.name, session_label)] = sorted(names)
    if changed:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(cache_path, cache, mode=0o600)
    return result


def inbox_patient_names(project: Project) -> Dict[Tuple[str, str], List[str]]:
    """Public cached PatientName lookup for authorized project pages."""

    return _inbox_patient_names(project)


def _history_patient_names(
    project: Project, subject: Optional[str] = None
) -> Dict[Tuple[str, str], List[str]]:
    result = {}
    if subject:
        candidate = Path(project.identity_dir) / f"{subject}_sessions.json"
        paths = [candidate] if candidate.exists() else []
    else:
        paths = list(Path(project.identity_dir).glob("sub-*_sessions.json"))
    for path in paths:
        history = load_identity_history(path)
        subject_id = str(history.get("subject") or path.name[: -len("_sessions.json")])
        for session, record in (history.get("sessions") or {}).items():
            names = sorted(str(name) for name in record.get("patient_name") or [] if name)
            if names:
                result[(subject_id, str(session))] = names
    return result


def _archive_signature(dicoms: Path) -> Dict[str, Any]:
    """Cheap change signature for immutable archived DICOM series."""

    series = []
    for series_dir in sorted(path for path in dicoms.glob("series-*") if path.is_dir()):
        first = next((path for path in sorted(series_dir.glob("*.dcm"))), None)
        if first:
            stat = first.stat()
            series.append(
                [series_dir.name, int(series_dir.stat().st_mtime), first.name,
                 stat.st_size, stat.st_mtime_ns]
            )
        else:
            series.append([series_dir.name, int(series_dir.stat().st_mtime)])
    return {"series": series}


def _archive_included_series(project: Project, job_id: str) -> Tuple[Optional[set[str]], Optional[set[str]]]:
    """Return included UIDs and staged series dirs for one archived job."""

    path = Path(project.job_dir(job_id)) / "series.json"
    if not path.exists():
        return None, None
    payload = _load(path)
    included = [
        entry
        for entry in payload.get("series") or []
        if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
    ]
    uids = {
        str(entry.get("series_uid") or "")
        for entry in included
        if str(entry.get("series_uid") or "")
    }
    directories = {
        Path(
            str(
                (entry.get("primary_output") or entry.get("mapping", {}).get("primary_output") or {}).get("nifti", "")
            )
        ).parent.name
        for entry in included
    }
    return uids, directories


def _archive_patient_names(
    project: Project, subject: Optional[str] = None
) -> Dict[Tuple[str, str], List[str]]:
    """Read and cache archived PatientName values using metadata signatures."""

    from .metadata_index import query_dicom_patient_names

    try:
        import pydicom
    except ImportError:
        return {}
    result = {}
    archive = Path(project.archive_dir)
    cache_path = Path(project.ingest_dir) / "archive_patient_name_cache.json"
    cache = _load(cache_path)
    cached_sessions = cache.setdefault("sessions", {})
    changed = False
    pattern = f"{subject}/ses-*/*/dicoms" if subject else "sub-*/ses-*/*/dicoms"
    for dicoms in sorted(archive.glob(pattern)):
        if not dicoms.is_dir():
            continue
        try:
            archive_subject = dicoms.parent.parent.parent.name
            session = dicoms.parent.parent.name
        except IndexError:
            continue
        job_id = dicoms.parent.name
        include_uids, include_dirs = _archive_included_series(project, job_id)
        try:
            indexed_names = query_dicom_patient_names(
                project,
                dicoms,
                include_series_uids=include_uids,
                include_series_dirs=include_dirs,
            )
        except Exception:
            indexed_names = None
        if indexed_names is not None:
            if indexed_names:
                existing = result.get((archive_subject, session), [])
                result[(archive_subject, session)] = sorted(set(existing) | set(indexed_names))
            continue
        cache_key = str(dicoms.relative_to(archive))
        signature = _archive_signature(dicoms)
        cached = cached_sessions.get(cache_key) or {}
        if cached.get("signature") == signature:
            names = list(cached.get("names") or [])
            if names:
                existing = result.get((archive_subject, session), [])
                result[(archive_subject, session)] = sorted(set(existing) | set(names))
            continue

        changed = True
        names = set()
        for series_dir in sorted(path for path in dicoms.glob("series-*") if path.is_dir()):
            if include_dirs is not None and series_dir.name not in include_dirs:
                continue
            first = next((path for path in sorted(series_dir.glob("*.dcm"))), None)
            if not first:
                continue
            try:
                ds = pydicom.dcmread(str(first), stop_before_pixels=True, force=True)
            except Exception:
                continue
            name = str(getattr(ds, "PatientName", "") or "").strip()
            if name:
                names.add(name)
        cached_sessions[cache_key] = {
            "signature": signature,
            "names": sorted(names),
        }
        if names:
            existing = result.get((archive_subject, session), [])
            result[(archive_subject, session)] = sorted(set(existing) | set(names))
    if changed:
        atomic_write_json(cache_path, cache, mode=0o600)
    return result


def archive_patient_names(project: Project) -> Dict[Tuple[str, str], List[str]]:
    """Public archived-DICOM PatientName lookup for authorized project pages."""

    return _archive_patient_names(project)


def _cross_session_name_issues(
    project: Project,
    selected_jobs: List[Dict[str, Any]],
    all_jobs: List[Dict[str, Any]],
    job_names: Dict[Tuple[str, str], List[str]],
    reference_records: Optional[Dict[Tuple[str, str], List[str]]] = None,
    subject: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Compare all available names and make unavailable checks explicit."""

    records = dict(reference_records or {})
    if reference_records is None:
        records = (
            _inbox_patient_names(project, subject=subject)
            if subject
            else _inbox_patient_names(project)
        )
        records.update(
            _archive_patient_names(project, subject=subject)
            if subject
            else _archive_patient_names(project)
        )
        records.update(
            _history_patient_names(project, subject=subject)
            if subject
            else _history_patient_names(project)
        )
        records.update(job_names)  # Current ingest metadata takes precedence.
    # Subject-only legacy inbox names are useful for display but cannot serve as
    # a cross-session reference without a known session label.
    records = {
        key: value
        for key, value in records.items()
        if key[1] and (not subject or key[0] == subject)
    }

    if subject:
        all_jobs = [
            job for job in all_jobs if str(job.get("subject") or "") == subject
        ]

    session_exists = set(records)
    session_exists.update(
        (str(job.get("subject")), str(job.get("session")))
        for job in all_jobs
        if job.get("status") != "cancelled"
    )
    if subject:
        candidate = Path(project.bids_dir) / subject
        subject_dirs = [candidate] if candidate.is_dir() else []
    else:
        subject_dirs = list(Path(project.bids_dir).glob("sub-*"))
    for subject_dir in subject_dirs:
        if subject_dir.is_dir():
            session_exists.update(
                (subject_dir.name, session_dir.name)
                for session_dir in subject_dir.glob("ses-*")
                if session_dir.is_dir()
            )

    selected_by_session = {
        (str(job.get("subject")), str(job.get("session"))): job
        for job in selected_jobs
    }
    subjects = sorted({subject for subject, _ in session_exists})
    issues = []
    for subject in subjects:
        sessions = sorted(session for sub, session in session_exists if sub == subject)
        if len(sessions) < 2:
            continue
        for index, first in enumerate(sessions):
            for second in sessions[index + 1:]:
                first_names = records.get((subject, first), [])
                second_names = records.get((subject, second), [])
                candidates = [
                    selected_by_session[(subject, session)]
                    for session in (first, second)
                    if (subject, session) in selected_by_session
                ]
                active = [
                    job for job in candidates if job.get("status") in ACTIVE_STATUSES
                ]
                target = active[0] if active else (
                    selected_by_session.get((subject, second))
                    or selected_by_session.get((subject, first))
                )
                if target is None and first_names and second_names:
                    target = {
                        "subject": subject,
                        "session": second,
                        "status": "committed",
                        "job_id": "",
                        "_job_dir": "",
                    }
                if target is None:
                    continue

                if first_names and second_names:
                    first_normalized = {hash_patient_name(name) for name in first_names}
                    second_normalized = {hash_patient_name(name) for name in second_names}
                    if first_normalized == second_normalized:
                        continue
                    issue = _issue(
                        target,
                        "identity_name_mismatch",
                        "identity",
                        "warn",
                        f"PatientName differs between {first} and {second}. "
                        "Verify both spellings against the study record.",
                    )
                    target_session = str(target.get("session"))
                    issue["patient_names"] = records.get((subject, target_session), [])
                    issue["reference_patient_names"] = {
                        session: records[(subject, session)]
                        for session in (first, second)
                        if session != target_session and records.get((subject, session))
                    }
                    issues.append(issue)
                elif active:
                    missing_session = first if not first_names else second
                    issue = _issue(
                        active[0],
                        "identity_name_not_checked",
                        "identity",
                        "warn",
                        f"PatientName cannot be compared with {missing_session}: "
                        "no readable name metadata is available for that session. "
                        "This is Not checked, not a match.",
                    )
                    issue["patient_names"] = records.get(
                        (subject, str(active[0].get("session"))), []
                    )
                    issue["reference_patient_names"] = {}
                    issues.append(issue)
    return issues


def _contains_files(path: Path) -> bool:
    path = Path(path)
    return path.exists() and any(item.is_file() for item in path.rglob("*"))


def missing_dicom_sources(project: Project) -> List[Dict[str, str]]:
    """Return committed BIDS sessions with no available source DICOMs."""

    missing = []
    jobs = list_jobs(project, limit=100000)
    for subject_dir in sorted(Path(project.bids_dir).glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if not session_dir.is_dir():
                continue
            subject = subject_dir.name
            session = session_dir.name
            inbox = Path(project.dicom_dir) / subject / session
            archive = Path(project.archive_dir) / subject / session
            has_source = _contains_files(inbox) or _contains_files(archive)
            if not has_source:
                for job in jobs:
                    if job.get("subject") != subject or job.get("session") != session:
                        continue
                    root = Path(job["_job_dir"])
                    paths = {
                        "inbox": root / "source" / "inbox",
                        "zip": root / "source" / "upload.zip",
                        "dicoms": root / "dicoms",
                    }
                    if any(_contains_files(path) for path in paths.values()):
                        has_source = True
                        break
            if not has_source:
                missing.append(
                    {
                        "Subject": subject,
                        "Session": session,
                        "Status": "BIDS present; DICOM source not found",
                    }
                )
    return missing


def _evaluate_bids_protocol_cached(
    project: Project,
    subject: str,
    session: str,
    ruleset: Ruleset,
    rules_hash: str,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Reuse protocol findings only when current file metadata and rules match."""

    from .metadata_index import (
        bids_protocol_input_signature,
        get_bids_protocol_cache,
        store_bids_protocol_cache,
    )

    try:
        if force_refresh:
            signature = bids_protocol_input_signature(
                Path(project.bids_dir), subject, session
            )
            cached = None
        else:
            signature, cached = get_bids_protocol_cache(
                project, subject, session, rules_hash
            )
    except Exception:
        signature, cached = "", None
    if cached is not None:
        return cached
    result = evaluate_bids_protocol(
        project.bids_dir, subject, session, ruleset
    )
    if signature:
        try:
            store_bids_protocol_cache(
                project, subject, session, rules_hash, signature, result
            )
        except Exception:
            # Derived-cache writes are optional; authoritative reads just ran.
            pass
    return result


def _identity_name_context(
    project: Project,
    jobs: List[Dict[str, Any]],
    subject: Optional[str] = None,
) -> Tuple[Dict[Tuple[str, str], List[str]], Dict[Tuple[str, str], List[str]]]:
    """Build shared current-job and reference-name evidence once per queue scan."""

    job_names: Dict[Tuple[str, str], List[str]] = {}
    for job in sorted(
        jobs,
        key=lambda item: str(item.get("created_at") or item.get("job_id", "")),
        reverse=True,
    ):
        if subject and str(job.get("subject") or "") != subject:
            continue
        if job.get("status") not in (COMMITTED_STATUSES | {"review_ready"}):
            continue
        payload = _load(Path(job["_job_dir"]) / "series.json")
        names = (
            _included_patient_names(payload)
            if job.get("status") in COMMITTED_STATUSES
            else sorted(
                {
                    str(entry.get("patient_name", "")).strip()
                    for entry in payload.get("series") or []
                    if str(entry.get("patient_name", "")).strip()
                }
            )
        )
        if names:
            job_names.setdefault(
                (str(job.get("subject")), str(job.get("session"))), names
            )
    reference_records = (
        _inbox_patient_names(project, subject=subject)
        if subject
        else _inbox_patient_names(project)
    )
    reference_records.update(
        _archive_patient_names(project, subject=subject)
        if subject
        else _archive_patient_names(project)
    )
    reference_records.update(
        _history_patient_names(project, subject=subject)
        if subject
        else _history_patient_names(project)
    )
    reference_records.update(job_names)
    return job_names, reference_records


def build_ingest_summary(
    project: Project,
    job_id: str = "",
    inventory: Optional[Iterable["SessionInventoryRecord"]] = None,
    refresh_protocol_cache: bool = False,
    identity_only: bool = False,
    identity_context: Optional[IdentityNameContext] = None,
) -> Dict[str, Any]:
    """Return current issues, optionally scoped to one job or identity evidence."""

    rules_bytes = Path(project.rules_path).read_bytes()
    rules_hash = hashlib.sha256(
        f"protocol-check-{PROTOCOL_CACHE_VERSION}\0".encode("utf-8")
        + rules_bytes
    ).hexdigest()
    # Hash before loading so a concurrent rules replacement cannot store results
    # from an older Ruleset under the replacement's hash.
    ruleset = Ruleset.load(project.rules_path)
    jobs = list_jobs(project, limit=100000)
    if identity_only:
        inventory = []
    elif inventory is None:
        from .ingest_sessions import list_session_inventory

        inventory = list_session_inventory(project, jobs=jobs)
    else:
        inventory = list(inventory)
    selected = [job for job in jobs if job.get("job_id") == job_id] if job_id else _select_jobs(jobs)
    issues: List[Dict[str, Any]] = []
    for job in selected:
        issues.extend(
            _job_issues(job, ruleset, project, identity_only=identity_only)
        )
        if not identity_only and job.get("status") in COMMITTED_STATUSES:
            session_dir = (
                Path(project.bids_dir)
                / str(job.get("subject"))
                / str(job.get("session"))
            )
            if session_dir.is_dir():
                issues.extend(
                    _protocol_issues(
                        job,
                        _evaluate_bids_protocol_cached(
                            project,
                            str(job.get("subject")),
                            str(job.get("session")),
                            ruleset,
                            rules_hash,
                            force_refresh=refresh_protocol_cache,
                        ),
                    )
                )

    checked_bids = {
        (str(job.get("subject")), str(job.get("session")))
        for job in selected
        if job.get("status") in COMMITTED_STATUSES
    }
    for subject_dir in (
        [] if identity_only else sorted(Path(project.bids_dir).glob("sub-*"))
    ):
        if not subject_dir.is_dir():
            continue
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if not session_dir.is_dir():
                continue
            key = (subject_dir.name, session_dir.name)
            if key in checked_bids:
                continue
            pseudo_job = {
                "subject": subject_dir.name,
                "session": session_dir.name,
                "status": "committed",
                "job_id": "",
                "_job_dir": "",
            }
            issues.extend(
                _protocol_issues(
                    pseudo_job,
                    _evaluate_bids_protocol_cached(
                        project,
                        subject_dir.name,
                        session_dir.name,
                        ruleset,
                        rules_hash,
                        force_refresh=refresh_protocol_cache,
                    ),
                )
            )

    # Include names from other pending jobs as well as committed history. This
    # supports verification before either session has been committed.
    subject_filter: Optional[str] = None
    if identity_only and job_id:
        if not selected:
            job_names, reference_records = {}, {}
        else:
            subject_filter = str(selected[0].get("subject") or "").strip() or None
            if identity_context is None:
                job_names, reference_records = _identity_name_context(
                    project, jobs, subject=subject_filter
                )
            else:
                job_names, reference_records = identity_context
    elif identity_context is None:
        job_names, reference_records = _identity_name_context(project, jobs)
    else:
        job_names, reference_records = identity_context
    if not (identity_only and job_id and not selected):
        job_names = dict(job_names)
        reference_records = dict(reference_records)
        for job in selected:
            payload = _load(Path(job["_job_dir"]) / "series.json")
            current_names = (
                _included_patient_names(payload)
                if job.get("status") in COMMITTED_STATUSES
                else sorted(
                    {
                        str(entry.get("patient_name", "")).strip()
                        for entry in payload.get("series") or []
                        if str(entry.get("patient_name", "")).strip()
                    }
                )
            )
            if current_names:
                pair = (str(job.get("subject")), str(job.get("session")))
                job_names[pair] = current_names
                reference_records[pair] = current_names
        issues.extend(
            _cross_session_name_issues(
                project,
                selected,
                jobs,
                job_names,
                reference_records=reference_records,
                subject=subject_filter,
            )
        )
    for issue in issues:
        if issue.get("category") != "identity":
            continue
        references = issue.setdefault("reference_patient_names", {})
        for (subject, session), names in reference_records.items():
            if subject == issue.get("subject") and session != issue.get("session"):
                references[session] = sorted(set(references.get(session, [])) | set(names))

    coverage = [] if identity_only else _coverage_from_inventory(project, inventory)
    for row in coverage:
        if row["status"] == "missing":
            issues.append(
                {
                    "code": "session_missing",
                    "category": "coverage",
                    "severity": "warn",
                    "subject": row["subject"],
                    "session": row["session"],
                    "job_id": "",
                    "job_status": "missing",
                    "job_dir": "",
                    "sequence": "",
                    "message": "Expected session has not been uploaded or committed.",
                    "expected": "session uploaded",
                    "observed": "not found",
                    "target": "",
                }
            )
        elif row["status"] == "inbox":
            issues.append(
                {
                    "code": "session_not_queued",
                    "category": "coverage",
                    "severity": "warn",
                    "subject": row["subject"],
                    "session": row["session"],
                    "job_id": "",
                    "job_status": "inbox",
                    "job_dir": "",
                    "sequence": "",
                    "message": (
                        f"Session is in the DICOM inbox ({row['inbox_files']} files) "
                        "but has no active ingest job."
                    ),
                    "expected": "ingest job",
                    "observed": "inbox only",
                    "target": "",
                }
            )
        elif row["status"] == "missing_bids":
            issues.append(
                {
                    "code": "committed_without_bids",
                    "category": "integrity",
                    "severity": "fail",
                    "subject": row["subject"],
                    "session": row["session"],
                    "job_id": row["job_id"],
                    "job_status": "committed",
                    "job_dir": "",
                    "sequence": "",
                    "message": (
                        "An ingest job reports this session as committed, but its "
                        "BIDS session directory is absent. Investigate the integrity "
                        "discrepancy; it is not treated as a committed session."
                    ),
                    "expected": "physical BIDS session",
                    "observed": "committed job without BIDS",
                    "target": "",
                }
            )

    if identity_only:
        issues = [issue for issue in issues if issue.get("category") == "identity"]
    for issue in issues:
        issue["project_id"] = str(issue.get("project_id") or project.id)
    issues = _merge_duplicate_protocol_issues(issues)
    if identity_only:
        protocol_exception_history = []
    else:
        issues, protocol_exception_history = apply_protocol_exceptions(project, issues)
    issues.sort(
        key=lambda item: (
            item["category"],
            item["project_id"],
            item["subject"],
            item["session"],
            item["code"],
            item.get("sequence", ""),
        )
    )
    counts = {
        category: len({
            (i["project_id"], i["subject"], i["session"])
            for i in issues
            if i["category"] == category
        })
        for category in CATEGORIES
    }
    issue_counts = {
        category: sum(1 for issue in issues if issue["category"] == category)
        for category in CATEGORIES
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "issues": issues,
        "coverage": coverage,
        "missing_dicom_sources": (
            [] if identity_only else missing_dicom_sources(project)
        ),
        "protocol_exceptions": protocol_exception_history,
        "affected_sessions": counts,
        "issue_counts": issue_counts,
        "total_affected_sessions": len(
            {(issue["subject"], issue["session"]) for issue in issues}
        ),
    }
