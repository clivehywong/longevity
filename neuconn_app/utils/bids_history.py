"""Read-only committed BIDS history for the Review & Commit page."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .ingest_jobs import list_jobs
from .projects import Project


def committed_bids_history(project: Project) -> List[Dict[str, str]]:
    """List committed BIDS sessions, including those without ingest jobs."""

    jobs_by_pair: Dict[tuple[str, str], List[str]] = {}
    for job in list_jobs(project, limit=100000):
        key = (str(job.get("subject", "")), str(job.get("session", "")))
        jobs_by_pair.setdefault(key, []).append(str(job.get("status", "")))

    rows = []
    for subject_dir in sorted(Path(project.bids_dir).glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if not session_dir.is_dir():
                continue
            key = (subject_dir.name, session_dir.name)
            statuses = jobs_by_pair.get(key, [])
            rows.append(
                {
                    "Subject": subject_dir.name,
                    "Session": session_dir.name,
                    "Ingest job": ", ".join(statuses) if statuses else "No ingest job",
                    "Access": (
                        "Job actions available"
                        if any(status in ("review_ready", "committed", "completed") for status in statuses)
                        else "Read-only history"
                    ),
                }
            )
    return rows
