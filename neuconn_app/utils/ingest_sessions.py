"""Read-only derived session inventory for a project.

This module projects a canonical, per-(subject, session) view of ingest state
without ever writing to BIDS, ingest jobs, or any ``session.json``. It is the
Stage 1 foundation for a migrated ingest UI: a pure function from the project
definition and on-disk truth to a list of :class:`SessionInventoryRecord`.

The canonical key is :class:`~utils.session_keys.SessionKey`, an immutable
``(project_id, subject, session)`` triple. Every record carries its project ID
explicitly, so identical subject/session labels in different projects cannot
collide. Legacy ``(subject, session)`` pair APIs remain as compatibility wrappers.
Canonical new-upload labels are BIDS labels (``sub-XXX`` / ``ses-XX``); legacy
source folders are projected without silently renaming them.

Sources of truth, in order of precedence for a single record:

1. **Project config** -- ``projects.yaml`` (``expected_sessions``) and the
   BIDS ``participants.tsv`` table (registered participants). Both are read via
   ``ingest_validation.participant_ids`` / ``ingest_validation.configured_sessions``.
2. **Physical BIDS** -- ``<bids_dir>/sub-*/ses-*`` directories. Presence is the
   authoritative BIDS truth, kept strictly separate from DICOM source state.
3. **Ingest jobs** -- ``list_jobs``, grouped by (subject, session). Every
   attempt (including cancelled and superseded ones) is preserved; representative
   committed/live/failed attempts reuse ``ingest_summary._select_jobs`` verbatim.
4. **DICOM sources** -- inbox, archive, and quarantine directories are reported
   as availability strings, never conflated with BIDS presence.
5. **Overrides** -- ``derivatives/qc/session_status.tsv`` withdrawn/not_expected
   rows are read through ``ingest_summary._session_overrides``.

Quarantine discovery supports the preserved duplicate layout
``<root>/.neuconn/quarantine/dicom-duplicates/<case>/sub-*/ses-*`` and the
earlier ``<root>/.neuconn/dicom_quarantine/sub-*/ses-*`` layout. Quarantine is
reported only as evidence of preserved source data; it never enables queueing or
recovery and is not conflated with inbox availability.

No writes are performed anywhere in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .ingest_jobs import list_jobs
from .ingest_summary import (
    ACTIVE_STATUSES,
    COMMITTED_STATUSES,
    _select_jobs,
    _session_overrides,
)
from .ingest_validation import (
    IngestValidationError,
    configured_sessions,
    participant_ids,
)
from .projects import Project
from .session_keys import Pair, SessionKey


@dataclass(frozen=True)
class SessionAttempt:
    """A single ingest-job attempt projected from ``job.json``."""

    job_id: str
    status: str
    created_at: str
    committed_at: str = ""
    created_by: str = ""
    source_kind: str = ""
    error: str = ""


@dataclass(frozen=True)
class SessionInventoryRecord:
    """Canonical, read-only state for one project-scoped logical session."""

    project_id: str
    subject: str
    session: str
    registered: bool
    expected: bool
    bids_present: bool
    bids_path: str
    reported_committed: bool
    missing_bids_discrepancy: bool
    sources: Tuple[str, ...]
    inbox_files: int
    attempts: Tuple[SessionAttempt, ...]
    representative_committed: Optional[SessionAttempt]
    representative_live: Optional[SessionAttempt]
    representative_failed: Optional[SessionAttempt]
    override_status: str
    override_notes: str
    issues: Tuple[str, ...]
    capabilities: Tuple[str, ...]

    @property
    def key(self) -> SessionKey:
        return SessionKey(self.project_id, self.subject, self.session)

    @property
    def pair(self) -> Pair:
        """Legacy active-project pair used by compatibility wrappers."""

        return self.key.pair


def _quarantine_dirs(project: Project) -> Tuple[Path, ...]:
    """Supported preserved-quarantine roots, current layout first."""

    return (
        project.root / ".neuconn" / "quarantine" / "dicom-duplicates",
        project.root / ".neuconn" / "dicom_quarantine",
    )


def _quarantine_session_dirs(
    project: Project, subject: str, session: str
) -> List[Path]:
    """Find a pair in both case-nested and legacy direct quarantine layouts."""

    candidates: List[Path] = []
    for root in _quarantine_dirs(project):
        candidates.append(root / subject / session)
        candidates.extend(sorted(root.glob(f"*/{subject}/{session}")))
    return candidates


def _contains_files(path: Path) -> bool:
    """True when *path* is a non-empty directory tree containing files."""

    try:
        return path.is_dir() and any(item.is_file() for item in path.rglob("*"))
    except OSError:
        return False


def _file_count(path: Path) -> int:
    try:
        return sum(1 for item in path.rglob("*") if item.is_file()) if path.is_dir() else 0
    except OSError:
        return 0


def _attempt_from_job(job: Dict[str, Any]) -> SessionAttempt:
    """Project a raw ``job.json`` dict into a :class:`SessionAttempt`."""

    return SessionAttempt(
        job_id=str(job.get("job_id", "")),
        status=str(job.get("status", "")),
        created_at=str(job.get("created_at", "")),
        committed_at=str(job.get("committed_at", "")),
        created_by=str(job.get("created_by", "")),
        source_kind=str(job.get("source_kind", "")),
        error=str(job.get("error", "")),
    )


def _attempt_sort_key(attempt: SessionAttempt) -> Tuple[str, str]:
    """Deterministic descending order: newest created_at, then newest job_id."""

    return (attempt.created_at, attempt.job_id)


def _available_sources(project: Project, subject: str, session: str) -> Tuple[str, ...]:
    """Return the DICOM source locations that currently hold data for a pair."""

    found: List[str] = []
    if _contains_files(Path(project.dicom_dir) / subject / session):
        found.append("inbox")
    if _contains_files(Path(project.archive_dir) / subject / session):
        found.append("archive")
    if any(
        _contains_files(path)
        for path in _quarantine_session_dirs(project, subject, session)
    ):
        found.append("quarantine")
    return tuple(sorted(found))


def _discover_pairs(
    project: Project,
    jobs: List[Dict[str, Any]],
    overrides: Dict[Tuple[str, str], Dict[str, str]],
    expected_sessions: Tuple[str, ...],
    registered: Set[str],
) -> List[Tuple[str, str]]:
    """Union of every (subject, session) pair implied by any input source."""

    pairs: Set[Tuple[str, str]] = set()

    # Registered participants x configured sessions (always included, even when
    # BIDS/jobs/sources are all missing for the pair).
    for subject in registered:
        for session in expected_sessions:
            pairs.add((subject, session))

    # Physical BIDS, including BIDS-only sessions and unregistered subjects.
    bids_dir = Path(project.bids_dir)
    for subject_dir in bids_dir.glob("sub-*"):
        if not subject_dir.is_dir():
            continue
        for session_dir in subject_dir.glob("ses-*"):
            if session_dir.is_dir():
                pairs.add((subject_dir.name, session_dir.name))

    # Job-only pairs (no BIDS, no sources, but ingest attempts exist).
    for job in jobs:
        pairs.add((str(job.get("subject", "")), str(job.get("session", ""))))

    # DICOM inbox/archive sources as string availability.
    for source_root in (Path(project.dicom_dir), Path(project.archive_dir)):
        for subject_dir in source_root.glob("sub-*"):
            if not subject_dir.is_dir():
                continue
            for session_dir in subject_dir.glob("ses-*"):
                if session_dir.is_dir():
                    pairs.add((subject_dir.name, session_dir.name))

    # Current quarantine nests subject/session below an opaque case directory;
    # the legacy layout stores subject/session directly below its root.
    for source_root in _quarantine_dirs(project):
        for session_dir in source_root.glob("sub-*/ses-*"):
            if session_dir.is_dir():
                pairs.add((session_dir.parent.name, session_dir.name))
        for session_dir in source_root.glob("*/sub-*/ses-*"):
            if session_dir.is_dir():
                pairs.add((session_dir.parent.name, session_dir.name))

    # Withdrawn / not_expected overrides may reference pairs absent elsewhere.
    for key in overrides:
        pairs.add(key)

    return sorted(pair for pair in pairs if pair[0] and pair[1])


def _compute_issues(
    *,
    registered: bool,
    expected: bool,
    override_status: str,
    bids_present: bool,
    reported_committed: bool,
    missing_bids_discrepancy: bool,
    sources: Tuple[str, ...],
    representative_committed: Optional[SessionAttempt],
    representative_live: Optional[SessionAttempt],
    representative_failed: Optional[SessionAttempt],
) -> Tuple[str, ...]:
    """Deterministic attention flags, computed from record truth only."""

    withdrawn = bool(override_status)
    codes: List[str] = []
    if not registered:
        codes.append("unregistered_subject")
    if not expected:
        codes.append("unexpected_session")
    if withdrawn:
        codes.append(f"override_{override_status}")
    if missing_bids_discrepancy:
        codes.append("committed_without_bids")
    elif bids_present and not reported_committed:
        codes.append("bids_without_job")
    if representative_failed is not None:
        codes.append("job_failed")
    if representative_live is not None and representative_committed is not None:
        codes.append("reupload_pending")
    if expected and not withdrawn:
        has_activity = (
            reported_committed
            or representative_live is not None
            or representative_failed is not None
            or bids_present
        )
        if not has_activity:
            codes.append("inbox_only" if "inbox" in sources else "session_missing")
    return tuple(codes)


def _compute_capabilities(
    *,
    registered: bool,
    expected: bool,
    override_status: str,
    bids_present: bool,
    reported_committed: bool,
    missing_bids_discrepancy: bool,
    sources: Tuple[str, ...],
    representative_live: Optional[SessionAttempt],
    representative_failed: Optional[SessionAttempt],
) -> Tuple[str, ...]:
    """Read-only action descriptors; nothing here mutates state."""

    withdrawn = bool(override_status)
    caps: Set[str] = set()
    if registered and expected and not withdrawn:
        if (
            not reported_committed
            and not bids_present
            and representative_live is None
        ):
            caps.add("upload")
            if "inbox" in sources:
                caps.add("queue")
    if representative_live is not None:
        caps.add("cancel")
        if representative_live.status == "review_ready":
            caps.add("review")
            caps.add("commit")
        else:
            caps.add("monitor")
    if representative_failed is not None:
        caps.add("retry")
    if missing_bids_discrepancy:
        caps.add("recover")
    if reported_committed and bids_present:
        caps.add("uncommit")
    return tuple(sorted(caps))


def _build_record(
    project: Project,
    subject: str,
    session: str,
    *,
    registered: Set[str],
    expected_sessions: Tuple[str, ...],
    overrides: Dict[Tuple[str, str], Dict[str, str]],
    jobs_by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]],
    selected_by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]],
) -> SessionInventoryRecord:
    bids_path = Path(project.bids_dir) / subject / session
    bids_present = bids_path.is_dir()

    pair_jobs = jobs_by_pair.get((subject, session), [])
    attempts = tuple(
        sorted(
            (_attempt_from_job(job) for job in pair_jobs),
            key=_attempt_sort_key,
            reverse=True,
        )
    )
    non_cancelled = [a for a in attempts if a.status != "cancelled"]
    reported_committed = any(a.status in COMMITTED_STATUSES for a in non_cancelled)
    missing_bids_discrepancy = reported_committed and not bids_present

    representative_committed: Optional[SessionAttempt] = None
    representative_live: Optional[SessionAttempt] = None
    representative_failed: Optional[SessionAttempt] = None
    for job in selected_by_pair.get((subject, session), []):
        attempt = _attempt_from_job(job)
        if attempt.status in COMMITTED_STATUSES:
            representative_committed = attempt
        elif attempt.status == "failed":
            representative_failed = attempt
        else:
            representative_live = attempt

    override_row = overrides.get((subject, session), {})
    override_status = str(override_row.get("status", ""))
    override_notes = str(override_row.get("notes", ""))

    sources = _available_sources(project, subject, session)
    inbox_files = (
        _file_count(Path(project.dicom_dir) / subject / session)
        if "inbox" in sources
        else 0
    )
    issues = _compute_issues(
        registered=subject in registered,
        expected=session in expected_sessions,
        override_status=override_status,
        bids_present=bids_present,
        reported_committed=reported_committed,
        missing_bids_discrepancy=missing_bids_discrepancy,
        sources=sources,
        representative_committed=representative_committed,
        representative_live=representative_live,
        representative_failed=representative_failed,
    )
    capabilities = _compute_capabilities(
        registered=subject in registered,
        expected=session in expected_sessions,
        override_status=override_status,
        bids_present=bids_present,
        reported_committed=reported_committed,
        missing_bids_discrepancy=missing_bids_discrepancy,
        sources=sources,
        representative_live=representative_live,
        representative_failed=representative_failed,
    )

    return SessionInventoryRecord(
        project_id=project.id,
        subject=subject,
        session=session,
        registered=subject in registered,
        expected=session in expected_sessions,
        bids_present=bids_present,
        bids_path=str(bids_path) if bids_present else "",
        reported_committed=reported_committed,
        missing_bids_discrepancy=missing_bids_discrepancy,
        sources=sources,
        inbox_files=inbox_files,
        attempts=attempts,
        representative_committed=representative_committed,
        representative_live=representative_live,
        representative_failed=representative_failed,
        override_status=override_status,
        override_notes=override_notes,
        issues=issues,
        capabilities=capabilities,
    )


def list_session_inventory(
    project: Project,
    jobs: Optional[List[Dict[str, Any]]] = None,
) -> List[SessionInventoryRecord]:
    """Return the full read-only session inventory, ordered by (subject, session).

    Records cover every (subject, session) pair implied by the project config,
    physical BIDS, ``participants.tsv``, ingest jobs, DICOM sources, and any
    withdrawn/not_expected overrides. Nothing is written. Callers building a
    larger summary may supply an already-read job list to avoid duplicate I/O.
    """

    registered = participant_ids(project)
    try:
        expected_sessions = configured_sessions(project)
    except IngestValidationError:
        expected_sessions = ()

    if jobs is None:
        jobs = list_jobs(project, limit=100000)
    selected = _select_jobs(jobs)
    overrides = _session_overrides(project)

    jobs_by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for job in jobs:
        key = (str(job.get("subject", "")), str(job.get("session", "")))
        jobs_by_pair.setdefault(key, []).append(job)

    selected_by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for job in selected:
        key = (str(job.get("subject", "")), str(job.get("session", "")))
        selected_by_pair.setdefault(key, []).append(job)

    pairs = _discover_pairs(
        project, jobs, overrides, expected_sessions, registered
    )
    return [
        _build_record(
            project,
            subject,
            session,
            registered=registered,
            expected_sessions=expected_sessions,
            overrides=overrides,
            jobs_by_pair=jobs_by_pair,
            selected_by_pair=selected_by_pair,
        )
        for subject, session in pairs
    ]


def session_inventory_by_key(
    project: Project,
) -> Dict[SessionKey, SessionInventoryRecord]:
    """Return the inventory keyed by explicit project/subject/session keys."""

    return {record.key: record for record in list_session_inventory(project)}


def session_inventory_by_pair(
    project: Project,
) -> Dict[Pair, SessionInventoryRecord]:
    """Compatibility wrapper for callers using only ``(subject, session)``."""

    return {
        key.pair: record
        for key, record in session_inventory_by_key(project).items()
    }
