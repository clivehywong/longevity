"""Guard ingest attempt access with an explicit project-scoped SessionKey."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from .ingest_jobs import load_job
from .projects import Project
from .review_navigation import job_matches_key
from .session_keys import SessionKey


class SessionAttemptError(ValueError):
    """Raised when an attempt does not belong to the requested SessionKey."""


def assert_attempt_matches_session(
    project: Project,
    job: Dict[str, Any],
    key: SessionKey,
) -> None:
    if key.project_id != project.id:
        raise SessionAttemptError(
            f"Session project {key.project_id} does not match active project {project.id}"
        )
    if not job_matches_key(job, key):
        raise SessionAttemptError(
            f"Attempt {job.get('job_id', '')} does not belong to {key}"
        )


def load_attempt_for_session(
    project: Project,
    key: SessionKey,
    job_id: str,
    *,
    expected_statuses: Optional[Iterable[str]] = None,
) -> Tuple[Path, Dict[str, Any]]:
    """Load an attempt only if project, subject, session, and status all match."""

    if key.project_id != project.id:
        raise SessionAttemptError(
            f"Session project {key.project_id} does not match active project {project.id}"
        )
    try:
        job_dir = project.job_dir(str(job_id))
        job = load_job(job_dir)
    except Exception as exc:
        raise SessionAttemptError(
            f"Cannot load ingest attempt {job_id} for {key}"
        ) from exc
    assert_attempt_matches_session(project, job, key)
    if expected_statuses is not None and job.get("status") not in set(expected_statuses):
        raise SessionAttemptError(
            f"Attempt {job_id} is {job.get('status')}, not one of "
            f"{sorted(set(expected_statuses))}"
        )
    return job_dir, job


def session_key_for_plan(project: Project, plan: Dict[str, Any]) -> SessionKey:
    """Build the SessionKey represented by an uncommit/recovery plan."""

    return SessionKey(
        str(plan.get("project_id") or project.id),
        str(plan.get("subject", "")),
        str(plan.get("session", "")),
    )
