"""Cross-session Dashboard snapshots with indexed metadata change detection."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import streamlit as st

from .dashboard_refresh import record_metadata_refresh, schedule_metadata_refresh
from .ingest_inventory_cache import set_session_inventory
from .ingest_jobs import list_jobs, scan_inbox
from .ingest_sessions import SessionInventoryRecord, list_session_inventory
from .ingest_summary import build_ingest_summary
from .metadata_index import metadata_index_revision, scan_project_metadata
from .paths import file_lock
from .projects import Project


def _file_signature(path: Path) -> List[Any]:
    try:
        stat = path.stat()
        return [str(path), stat.st_size, stat.st_mtime_ns]
    except OSError:
        return [str(path), "missing"]


def _directory_tree_signature(
    root: Path, *, include_files: bool = False
) -> List[Any]:
    """Fingerprint directory metadata without reading file contents."""

    root = Path(root)
    if not root.exists():
        return [str(root), "missing"]
    result = []
    try:
        for path in sorted(root.rglob("*")):
            try:
                if path.is_dir() or include_files or path.parent == root:
                    result.append(_file_signature(path))
            except OSError:
                continue
    except OSError:
        return [str(root), "unreadable"]
    return result


def _index_revision(project: Project) -> int | None:
    try:
        return metadata_index_revision(project)
    except Exception:
        return None


def dashboard_input_signature(project: Project) -> str:
    """Fingerprint authoritative small inputs plus the logical index revision."""

    parts: List[Any] = [
        project.id,
        list(project.expected_sessions),
        str(project.bids_dir),
        str(project.dicom_dir),
        str(project.archive_dir),
    ]
    for path in (
        project.rules_path,
        Path(project.bids_dir) / "participants.tsv",
        Path(project.bids_dir).parent / "derivatives" / "qc" / "session_status.tsv",
        Path(project.bids_dir).parent / "derivatives" / "qc" / "protocol_exceptions.tsv",
        Path(project.audit_dir) / "identity_review.jsonl",
    ):
        parts.append(_file_signature(Path(path)))
    # BIDS sidecars and identity files can change in place without changing a
    # directory mtime, so include all of their file metadata.
    parts.append(_directory_tree_signature(Path(project.bids_dir), include_files=True))
    parts.append(_directory_tree_signature(Path(project.identity_dir), include_files=True))

    revision = _index_revision(project)
    parts.append(["metadata_index_revision", revision])
    jobs_root = Path(project.ingest_dir) / "jobs"
    for job_dir in sorted(jobs_root.glob("*")) if jobs_root.exists() else []:
        if not job_dir.is_dir():
            continue
        for name in (
            "job.json",
            "series.json",
            "data_checks.json",
            "t1_identity.json",
            "identity_comparison.json",
        ):
            parts.append(_file_signature(job_dir / name))
        if revision is None:
            for name in ("source", "dicoms"):
                parts.append(_directory_tree_signature(job_dir / name))
    if revision is None:
        # Safe cold/failure fallback. Once indexed, these large trees are
        # represented by the logical revision instead of traversed in the UI.
        parts.append(_directory_tree_signature(Path(project.dicom_dir)))
        parts.append(_directory_tree_signature(Path(project.archive_dir)))
    text = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@st.cache_data(show_spinner=False, max_entries=8)
def _build_dashboard_snapshot(
    project: Project, signature: str, refresh_protocol_cache: bool = False
) -> Tuple[List[SessionInventoryRecord], Dict[str, Any]]:
    """Build one internally consistent project snapshot."""

    del signature  # The cache key includes it; the builder does not need its value.
    records = list_session_inventory(project)
    summary = build_ingest_summary(
        project,
        inventory=records,
        refresh_protocol_cache=refresh_protocol_cache,
    )
    summary["inbox_count"] = len(scan_inbox(project, include_names=False))
    summary["recent_jobs"] = list_jobs(project, limit=20)
    return records, summary


def clear_dashboard_snapshot_cache() -> None:
    _build_dashboard_snapshot.clear()


def get_dashboard_snapshot(
    project: Project, rescan: bool = False
) -> Tuple[List[SessionInventoryRecord], Dict[str, Any]]:
    """Reuse unchanged data, refresh in background, or synchronously rescan."""

    if rescan:
        lock_path = (
            Path(project.ingest_dir) / "locks" / "metadata_index_refresh.lock"
        )
        try:
            with file_lock(lock_path, timeout_seconds=60):
                scan_project_metadata(project)
        except TimeoutError:
            summary_flags = {"rescan_pending": True}
            rescan = False
            schedule_metadata_refresh(project)
        except (sqlite3.DatabaseError, RuntimeError):
            # The index is disposable. A corrupt or unsupported database must
            # never become a permanent reason to stay on the legacy slow path.
            from .metadata_index import index_path

            base = index_path(project)
            for suffix in ("", "-wal", "-shm"):
                Path(str(base) + suffix).unlink(missing_ok=True)
            with file_lock(lock_path, timeout_seconds=60):
                scan_project_metadata(project)
            summary_flags = {"index_rebuilt": True}
        else:
            summary_flags = {}
        if not summary_flags.get("rescan_pending"):
            record_metadata_refresh(project)
        rescan_token = str(time.time_ns()) if rescan else ""
        summary_flags["rescan_pending"] = summary_flags.get("rescan_pending", False)
        summary_flags["index_rebuilt"] = summary_flags.get("index_rebuilt", False)
    else:
        schedule_metadata_refresh(project)
        rescan_token = ""
        summary_flags = {"rescan_pending": False, "index_rebuilt": False}

    # Avoid labelling a snapshot with a revision that changed while it was built.
    # Retry once; if writes continue, return usable findings with an explicit flag.
    stable = False
    for _ in range(2):
        signature = dashboard_input_signature(project)
        cache_signature = f"{signature}:{rescan_token}" if rescan else signature
        records, summary = _build_dashboard_snapshot(
            project, cache_signature, refresh_protocol_cache=rescan
        )
        stable = dashboard_input_signature(project) == signature
        if stable:
            break
    summary = dict(summary)
    summary["input_signature_stable"] = stable
    summary.update(summary_flags)
    set_session_inventory(project, records)
    return records, summary
