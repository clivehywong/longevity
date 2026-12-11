"""Compatibility helpers for pair-first review navigation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

import streamlit as st

from .ingest_sessions import SessionInventoryRecord
from .ingest_summary import ACTIVE_STATUSES, COMMITTED_STATUSES, _select_jobs
from .session_keys import Pair, SessionKey

# Plans and confirmations are specific to one attempt and must not leak to another.
_ATTEMPT_STATE_PREFIXES = (
    "swap_plan_",
    "migration_plan_",
    "reassign_",
    "swap_confirm_",
    "apply_swap_",
    "migrate_to_",
    "migrate_confirm_",
    "apply_migration_",
    "warn_ack_",
    "data_override_",
    "identity_override_",
    "identity_override_reason_",
)


class ReviewNavigationError(ValueError):
    """Raised when a review link fails project/session/attempt ownership checks."""


def attempt_context_label(job: Dict[str, Any]) -> str:
    """Return human-readable attempt metadata for selectors and review queues."""

    parts = [str(job.get("job_status") or job.get("status") or "unknown")]
    created = str(job.get("created_at", "") or "")
    if created:
        try:
            timestamp = datetime.fromisoformat(created)
            if timestamp.tzinfo is not None:
                created_label = timestamp.astimezone(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M UTC"
                )
            else:
                created_label = created[:16].replace("T", " ")
        except ValueError:
            created_label = created[:16].replace("T", " ")
        parts.append(created_label)
    source = str(job.get("source_kind") or "").strip()
    if source:
        parts.append(source)
    series_count = job.get("series_count")
    if series_count is not None:
        try:
            parts.append(f"{int(series_count)} series")
        except (TypeError, ValueError):
            pass
    return " · ".join(parts)


def pair_for_job(job: Dict[str, Any]) -> Pair:
    return (str(job.get("subject", "")), str(job.get("session", "")))


def key_for_job(project: Any, job: Dict[str, Any]) -> SessionKey:
    """Project a job to a key, allowing legacy jobs only in their own store."""

    project_id = str(getattr(project, "id", project))
    return SessionKey(
        str(job.get("project_id") or project_id),
        str(job.get("subject", "")),
        str(job.get("session", "")),
    )


def job_matches_key(job: Dict[str, Any], key: SessionKey) -> bool:
    try:
        return key_for_job(key.project_id, job) == key
    except (TypeError, ValueError):
        return False


def normalize_session_key(project: Any, value: Any) -> Optional[SessionKey]:
    """Normalize current or legacy selection state within the active project."""

    if value in (None, ""):
        return None
    project_id = str(getattr(project, "id", project))
    try:
        key = value if isinstance(value, SessionKey) else SessionKey.from_pair(
            project_id, value
        )
    except (TypeError, ValueError) as exc:
        raise ReviewNavigationError("Invalid stored review session key") from exc
    if key.project_id != project_id:
        raise ReviewNavigationError(
            f"Stored review session belongs to {key.project_id}, not {project_id}"
        )
    return key


def newer_active_attempts(
    jobs: Iterable[Dict[str, Any]], current: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Return active sibling attempts newer than the selected job."""

    created = str(current.get("created_at") or current.get("job_id", ""))
    pair = pair_for_job(current)
    return [
        job
        for job in jobs
        if pair_for_job(job) == pair
        and job.get("status") in ACTIVE_STATUSES
        and str(job.get("created_at") or job.get("job_id", "")) > created
    ]


def current_review_attempts(jobs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep committed history plus every genuine active post-commit attempt."""

    job_list = list(jobs)
    committed_times: Dict[Pair, str] = {}
    for job in job_list:
        if job.get("status") not in COMMITTED_STATUSES:
            continue
        pair = pair_for_job(job)
        timestamp = str(
            job.get("committed_at") or job.get("created_at") or job.get("job_id", "")
        )
        committed_times[pair] = max(committed_times.get(pair, ""), timestamp)
    selected = _select_jobs(job_list)
    represented = {str(job.get("job_id", "")) for job in selected}
    for job in job_list:
        if job.get("status") not in ACTIVE_STATUSES:
            continue
        created = str(job.get("created_at") or job.get("job_id", ""))
        committed_at = committed_times.get(pair_for_job(job))
        if committed_at and created <= committed_at:
            continue
        job_id = str(job.get("job_id", ""))
        if job_id not in represented:
            selected.append(job)
            represented.add(job_id)
    return selected


def current_attempts_for_key(
    jobs: Iterable[Dict[str, Any]], key: SessionKey
) -> List[Dict[str, Any]]:
    """Filter a precomputed current-attempt list without collapsing it again."""

    return [job for job in jobs if job_matches_key(job, key)]


def attempts_for_key(
    jobs: Iterable[Dict[str, Any]], key: SessionKey
) -> list[Dict[str, Any]]:
    """Return representative attempts only when project and pair both match."""

    return _select_jobs([job for job in jobs if job_matches_key(job, key)])


def select_attempt_for_key(
    jobs: Iterable[Dict[str, Any]],
    key: SessionKey,
    preferred_job_id: str = "",
) -> Optional[Dict[str, Any]]:
    attempts = [job for job in jobs if job_matches_key(job, key)]
    if preferred_job_id:
        return next(
            (
                job for job in attempts
                if str(job.get("job_id", "")) == str(preferred_job_id)
            ),
            None,
        )
    return attempts[0] if attempts else None


def resolve_review_link(
    project: Any,
    jobs: Iterable[Dict[str, Any]],
    requested_key: Optional[SessionKey] = None,
    job_id: str = "",
) -> tuple[Optional[SessionKey], str]:
    """Resolve a session-first link with optional exact attempt, fail closed."""

    project_id = str(getattr(project, "id", project))
    if requested_key is not None and requested_key.project_id != project_id:
        raise ReviewNavigationError(
            f"Review session project {requested_key.project_id} does not match "
            f"the active project {project_id}"
        )
    if not job_id:
        return requested_key, ""
    job_list = list(jobs)
    job = next(
        (item for item in job_list if str(item.get("job_id", "")) == str(job_id)),
        None,
    )
    if job is None:
        raise ReviewNavigationError(
            f"Ingest job {job_id} was not found or is not visible in {project_id}"
        )
    resolved_key = key_for_job(project_id, job)
    if resolved_key.project_id != project_id:
        raise ReviewNavigationError(
            f"Attempt {job_id} belongs to project {resolved_key.project_id}, "
            f"not {project_id}"
        )
    if requested_key is not None and resolved_key != requested_key:
        raise ReviewNavigationError(
            f"Attempt {job_id} does not belong to {requested_key}"
        )
    return resolved_key, str(job_id)


def review_queue_keys(
    records: Iterable[SessionInventoryRecord],
) -> Dict[str, List[SessionKey]]:
    """Project canonical session records into pair-first review queues.

    Committed means physical BIDS presence, never merely a committed job status.
    A committed-without-BIDS record remains visible under All as an integrity
    discrepancy but is not counted or presented as a committed session.
    """

    queues: Dict[str, List[SessionKey]] = {
        "Needs review": [],
        "Failed": [],
        "Committed": [],
        "All": [],
    }
    for record in records:
        key = record.key
        live = record.representative_live
        if live is not None and live.status == "review_ready":
            queues["Needs review"].append(key)
        if record.representative_failed is not None:
            queues["Failed"].append(key)
        if record.bids_present:
            queues["Committed"].append(key)
        if (
            (live is not None and live.status == "review_ready")
            or record.representative_failed is not None
            or record.bids_present
            or record.missing_bids_discrepancy
        ):
            queues["All"].append(key)
    return {
        label: sorted(set(keys))
        for label, keys in queues.items()
    }


def review_queue_pairs(
    records: Iterable[SessionInventoryRecord],
) -> Dict[str, List[Pair]]:
    """Compatibility wrapper returning active-project subject/session pairs."""

    return {
        label: [key.pair for key in keys]
        for label, keys in review_queue_keys(records).items()
    }


def attempts_for_pair(jobs: Iterable[Dict[str, Any]], pair: Pair) -> list[Dict[str, Any]]:
    """Return representative attempts for one pair without collapsing history."""

    return _select_jobs(
        [job for job in jobs if pair_for_job(job) == pair]
    )


def deep_link_pair(jobs: Iterable[Dict[str, Any]], job_id: str) -> Optional[Pair]:
    """Resolve an exact job deep link, or return None rather than falling back."""

    for job in jobs:
        if str(job.get("job_id", "")) == str(job_id):
            return pair_for_job(job)
    return None


def select_attempt(
    jobs: Iterable[Dict[str, Any]],
    pair: Pair,
    preferred_job_id: str = "",
) -> Optional[Dict[str, Any]]:
    """Select an exact attempt when requested, otherwise the representative attempt."""

    # The caller has already selected representative attempts and their queue
    # order. Do not recompute _select_jobs here: that would restore committed
    # attempts ahead of pending review work and lose the queue's intended order.
    attempts = [job for job in jobs if pair_for_job(job) == pair]
    if preferred_job_id:
        return next(
            (job for job in attempts if str(job.get("job_id", "")) == preferred_job_id),
            None,
        )
    return attempts[0] if attempts else None


def clear_attempt_plan_state() -> None:
    """Clear attempt-specific plans and confirmations after a pair change."""

    for key in list(st.session_state):
        if str(key).startswith(_ATTEMPT_STATE_PREFIXES):
            st.session_state.pop(key, None)
