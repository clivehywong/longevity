"""Participant/session registration rules shared by every ingest entry point."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from .projects import Project


class IngestValidationError(ValueError):
    """Raised when an ingest target is not preregistered for the project."""


def participant_ids(project: Project) -> set[str]:
    """Return canonical participant IDs registered in the project's BIDS table."""

    path = Path(project.bids_dir) / "participants.tsv"
    if not path.exists():
        return set()
    with open(path, "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or "participant_id" not in reader.fieldnames:
            raise IngestValidationError(
                f"The project participant table has no participant_id column: {path}"
            )
        return {
            str(row.get("participant_id", "")).strip()
            for row in reader
            if str(row.get("participant_id", "")).strip()
        }


def registered_subjects(project: Project) -> list[str]:
    """Return the only subjects that may be selected for new ingest jobs."""

    return sorted(participant_ids(project))


def configured_sessions(project: Project) -> tuple[str, ...]:
    """Return configured sessions, rejecting an incomplete project definition."""

    sessions = tuple(project.expected_sessions)
    if not sessions:
        raise IngestValidationError(
            f"Project {project.id!r} has no expected_sessions configured. "
            "Define the session list in projects.yaml before uploading."
        )
    return sessions


def validate_ingest_target(project: Project, subject: str, session: str) -> None:
    """Require a preregistered participant and a project-configured session."""

    subject = str(subject or "").strip()
    session = str(session or "").strip()
    if subject not in participant_ids(project):
        raise IngestValidationError(
            f"{subject or 'This subject'} is not registered in "
            f"{Path(project.bids_dir) / 'participants.tsv'}. "
            "Open Participants and add the participant before uploading."
        )
    sessions = configured_sessions(project)
    if session not in sessions:
        raise IngestValidationError(
            f"{session or 'This session'} is not configured for project {project.id!r}. "
            f"Expected sessions: {', '.join(sessions)}. "
            "New sessions cannot be created from Upload DICOM."
        )


def session_overrides(
    project: Project,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Read all session overrides, failing closed on an unreadable table."""

    path = Path(project.bids_dir).parent / "derivatives" / "qc" / "session_status.tsv"
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            required = {"participant_id", "session_id", "status", "notes"}
            if not reader.fieldnames or not required.issubset(reader.fieldnames):
                raise IngestValidationError(
                    f"Session expectation table is missing required columns: {path}"
                )
            result = {}
            for line_number, row in enumerate(reader, start=2):
                if None in row:
                    raise IngestValidationError(
                        f"Malformed session expectation row {line_number} in {path}"
                    )
                status = str(row.get("status", "")).strip().lower()
                if status not in {"not_expected", "withdrawn", "not_applicable"}:
                    continue
                subject = str(row.get("participant_id", "")).strip()
                session = str(row.get("session_id", "")).strip()
                if not subject or not session:
                    raise IngestValidationError(
                        f"Session expectation row {line_number} has an empty target in {path}"
                    )
                result[(subject, session)] = dict(row)
            return result
    except IngestValidationError:
        raise
    except (OSError, csv.Error, UnicodeError) as exc:
        raise IngestValidationError(
            f"Session expectations could not be validated from {path}: {exc}"
        ) from exc


def session_override(
    project: Project, subject: str, session: str
) -> Optional[Dict[str, Any]]:
    """Return a not-expected/withdrawn override for one target, if present."""

    return session_overrides(project).get((str(subject), str(session)))


def validate_upload_target(project: Project, subject: str, session: str) -> None:
    """Validate a new upload, including explicit session-expectation overrides."""

    validate_ingest_target(project, subject, session)
    override = session_override(project, subject, session)
    if override:
        status = str(override.get("status", "not_expected")).strip().lower()
        raise IngestValidationError(
            f"{subject}/{session} is marked {status}. It is not available for "
            "upload. An administrator must restore the expected session on the "
            "ingest dashboard before creating a new ingest job."
        )


def validate_ingest_targets(
    project: Project, targets: Iterable[tuple[str, str]]
) -> None:
    """Validate every target before a batch creates any jobs or upload directories."""

    for subject, session in targets:
        validate_upload_target(project, subject, session)
