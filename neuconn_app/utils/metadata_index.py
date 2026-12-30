"""Disposable per-project SQLite metadata index for scanning-heavy UI reads.

BIDS, DICOMs, job.json, and identity ledgers remain authoritative. This module
only builds derived metadata and can be deleted/rebuilt safely. No image pixels
are stored. DICOM headers are read only when a file is new or its size/mtime
changes; unchanged files are skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from .paths import file_lock
from .projects import Project


SCHEMA_VERSION = "2"
JOB_METADATA_FILES = (
    "job.json",
    "series.json",
    "data_checks.json",
    "t1_identity.json",
    "identity_comparison.json",
    "protocol_checks.json",
    "identity_timeline.json",
)


def index_path(project: Project) -> Path:
    return Path(project.root) / ".neuconn" / "metadata_index.sqlite"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bump_index_revision(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT value FROM scan_state WHERE key = 'index_revision'"
    ).fetchone()
    revision = int(row["value"]) + 1 if row else 1
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES ('index_revision', ?)",
        (str(revision),),
    )


def _refresh_source_revision(
    connection: sqlite3.Connection, source_root: Path, kind: str
) -> None:
    """Advance the logical revision only when indexed source metadata changes."""

    rows = connection.execute(
        """
        SELECT path, size, mtime_ns, status, error FROM files
        WHERE source_root = ? AND kind = ? ORDER BY path
        """,
        (str(source_root), kind),
    ).fetchall()
    payload = json.dumps(
        [tuple(row) for row in rows], ensure_ascii=False, separators=(",", ":")
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    key = f"source_signature:{kind}:{source_root}"
    row = connection.execute(
        "SELECT value FROM scan_state WHERE key = ?", (key,)
    ).fetchone()
    if row and row["value"] == digest:
        return
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
        (key, digest),
    )
    _bump_index_revision(connection)


def _restrict_index_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            try:
                os.chmod(candidate, 0o600)
            except OSError:
                pass


@contextmanager
def _connect(project: Project, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    path = index_path(project)
    if readonly and not path.exists():
        raise FileNotFoundError(f"Metadata index does not exist: {path}")
    connection: Optional[sqlite3.Connection] = None
    try:
        if readonly:
            # Read-only URI avoids DDL/write transactions and fails quickly rather
            # than sending the UI into a slow legacy scan during a busy writer.
            connection = sqlite3.connect(
                f"{path.as_uri()}?mode=ro", uri=True, timeout=1
            )
        else:
            project.ensure_layout()
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            os.close(descriptor)
            _restrict_index_files(path)
            connection = sqlite3.connect(str(path), timeout=5)
        connection.row_factory = sqlite3.Row
        if not readonly:
            connection.execute("PRAGMA journal_mode=WAL")
            _restrict_index_files(path)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=1000" if readonly else "PRAGMA busy_timeout=5000")
        if not readonly:
            _init_schema(connection)
            _restrict_index_files(path)
        else:
            row = connection.execute(
                "SELECT value FROM scan_state WHERE key = 'schema_version'"
            ).fetchone()
            if not row or str(row["value"]) != SCHEMA_VERSION:
                raise RuntimeError(
                    "Metadata index schema is missing or unsupported; rebuild the disposable index"
                )
        yield connection
        if not readonly:
            connection.commit()
    except BaseException:
        if connection is not None and not readonly:
            connection.rollback()
        raise
    finally:
        if connection is not None:
            connection.close()
        if not readonly:
            _restrict_index_files(path)


def _init_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            source_root TEXT NOT NULL,
            kind TEXT NOT NULL,
            size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            status TEXT NOT NULL,
            error TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS files_by_source
            ON files(source_root, kind, status);
        CREATE TABLE IF NOT EXISTS dicom_instances (
            path TEXT PRIMARY KEY REFERENCES files(path) ON DELETE CASCADE,
            source_root TEXT NOT NULL,
            series_dir TEXT NOT NULL,
            series_uid TEXT NOT NULL,
            study_uid TEXT NOT NULL,
            series_number TEXT NOT NULL,
            description TEXT NOT NULL,
            patient_name TEXT NOT NULL,
            patient_id TEXT NOT NULL,
            study_date TEXT NOT NULL,
            study_time TEXT NOT NULL,
            acquisition_time TEXT NOT NULL,
            acquisition_datetime_raw TEXT NOT NULL,
            acquisition_time_raw TEXT NOT NULL,
            approximate INTEGER NOT NULL,
            instance_number TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS dicom_by_series
            ON dicom_instances(source_root, series_dir, path);
        CREATE TABLE IF NOT EXISTS scan_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bids_protocol_cache (
            subject TEXT NOT NULL,
            session TEXT NOT NULL,
            rules_hash TEXT NOT NULL,
            input_signature TEXT NOT NULL,
            result_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(subject, session)
        );
        """
    )
    connection.execute(
        "INSERT OR IGNORE INTO scan_state(key, value) VALUES (?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )
    row = connection.execute(
        "SELECT value FROM scan_state WHERE key = 'schema_version'"
    ).fetchone()
    if row and str(row["value"]) != SCHEMA_VERSION:
        if str(row["value"]) == "1" and SCHEMA_VERSION == "2":
            # Version 2 adds only derived protocol-cache tables. Existing DICOM
            # rows remain valid and are reused without another header backfill.
            connection.execute(
                "UPDATE scan_state SET value = ? WHERE key = 'schema_version'",
                (SCHEMA_VERSION,),
            )
        else:
            raise RuntimeError(
                f"Unsupported metadata index schema {row['value']}; rebuild the disposable index"
            )


def _upsert_file(
    connection: sqlite3.Connection,
    path: Path,
    source_root: Path,
    kind: str,
    *,
    status: str = "indexed",
    error: str = "",
) -> None:
    stat = path.stat()
    connection.execute(
        """
        INSERT INTO files(path, source_root, kind, size, mtime_ns, status, error, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            source_root=excluded.source_root,
            kind=excluded.kind,
            size=excluded.size,
            mtime_ns=excluded.mtime_ns,
            status=excluded.status,
            error=excluded.error,
            updated_at=excluded.updated_at
        """,
        (
            str(path),
            str(source_root),
            kind,
            stat.st_size,
            stat.st_mtime_ns,
            status,
            error,
            _now(),
        ),
    )


def _unchanged(connection: sqlite3.Connection, path: Path) -> bool:
    row = connection.execute(
        "SELECT size, mtime_ns, status FROM files WHERE path = ?",
        (str(path),),
    ).fetchone()
    if row is None:
        return False
    stat = path.stat()
    return (
        int(row["size"]) == stat.st_size
        and int(row["mtime_ns"]) == stat.st_mtime_ns
        and row["status"] == "indexed"
    )


def _mark_deleted(
    connection: sqlite3.Connection,
    source_root: Path,
    kind: str,
    current_paths: set[str],
) -> None:
    rows = connection.execute(
        "SELECT path FROM files WHERE source_root = ? AND kind = ? AND status != 'deleted'",
        (str(source_root), kind),
    ).fetchall()
    for row in rows:
        if row["path"] in current_paths:
            continue
        connection.execute(
            "UPDATE files SET status = 'deleted', updated_at = ? WHERE path = ?",
            (_now(), row["path"]),
        )
        connection.execute("DELETE FROM dicom_instances WHERE path = ?", (row["path"],))


def _index_static_tree(
    connection: sqlite3.Connection,
    root: Path,
    kind: str,
    only_files: Optional[Tuple[str, ...]] = None,
) -> int:
    root = Path(root)
    if not root.exists():
        _mark_deleted(connection, root, kind, set())
        _refresh_source_revision(connection, root, kind)
        return 0
    paths = []
    if only_files is not None:
        paths = [root / name for name in only_files if (root / name).is_file()]
    else:
        paths = [path for path in root.rglob("*") if path.is_file()]
    current = set()
    for path in paths:
        try:
            _upsert_file(connection, path, root, kind)
        except OSError:
            current.discard(str(path))
            continue
        current.add(str(path))
    _mark_deleted(connection, root, kind, current)
    _refresh_source_revision(connection, root, kind)
    return len(current)


def _dicom_record(
    path: Path,
    source_root: Path,
    series_dir: Path,
) -> Dict[str, Any]:
    import pydicom

    from .identity_timeline import parse_dicom_datetime

    ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
    parsed = parse_dicom_datetime(ds)
    return {
        "path": str(path),
        "source_root": str(source_root),
        "series_dir": series_dir.name,
        "series_uid": str(getattr(ds, "SeriesInstanceUID", "") or ""),
        "study_uid": str(getattr(ds, "StudyInstanceUID", "") or ""),
        "series_number": str(getattr(ds, "SeriesNumber", "") or ""),
        "description": str(getattr(ds, "SeriesDescription", "") or ""),
        "patient_name": str(getattr(ds, "PatientName", "") or ""),
        "patient_id": str(getattr(ds, "PatientID", "") or ""),
        "study_date": str(getattr(ds, "StudyDate", "") or ""),
        "study_time": str(getattr(ds, "StudyTime", "") or ""),
        "acquisition_time": parsed.isoformat() if parsed else "",
        "acquisition_datetime_raw": str(getattr(ds, "AcquisitionDateTime", "") or ""),
        "acquisition_time_raw": str(getattr(ds, "AcquisitionTime", "") or ""),
        "approximate": int(
            not bool(
                getattr(ds, "AcquisitionDateTime", "")
                or getattr(ds, "AcquisitionTime", "")
            )
        ),
        "instance_number": str(getattr(ds, "InstanceNumber", "") or ""),
        "updated_at": _now(),
    }


def _store_dicom_record(
    connection: sqlite3.Connection,
    record: Dict[str, Any],
) -> None:
    columns = [
        "path",
        "source_root",
        "series_dir",
        "series_uid",
        "study_uid",
        "series_number",
        "description",
        "patient_name",
        "patient_id",
        "study_date",
        "study_time",
        "acquisition_time",
        "acquisition_datetime_raw",
        "acquisition_time_raw",
        "approximate",
        "instance_number",
        "updated_at",
    ]
    connection.execute(
        f"""
        INSERT INTO dicom_instances({', '.join(columns)})
        VALUES ({', '.join('?' for _ in columns)})
        ON CONFLICT(path) DO UPDATE SET
        {', '.join(f'{column}=excluded.{column}' for column in columns[1:])}
        """,
        [record[column] for column in columns],
    )


def _scan_dicom_source(
    source_root: Path,
    connection: sqlite3.Connection,
    *,
    layout: str = "auto",
) -> Dict[str, int]:
    source_root = Path(source_root)
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, '1')",
        (f"source_scanning:{source_root}",),
    )
    # Publish the in-progress guard before header reads and batch commits.
    connection.commit()
    if not source_root.exists():
        _mark_deleted(connection, source_root, "dicom", set())
        connection.execute(
            "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
            (f"source_errors:{source_root}", "0"),
        )
        connection.execute(
            "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, '0')",
            (f"source_scanning:{source_root}",),
        )
        _refresh_source_revision(connection, source_root, "dicom")
        return {"indexed": 0, "skipped": 0, "errors": 0}
    if layout == "auto":
        layout = (
            "series_dirs"
            if any(
                path.is_dir() and path.name.startswith("series-")
                for path in source_root.iterdir()
            )
            else "first_level"
        )
    paths = [path for path in source_root.rglob("*") if path.is_file()]
    current = {str(path) for path in paths}
    indexed = skipped = errors = 0
    for path in paths:
        relative = path.relative_to(source_root)
        if len(relative.parts) < 2:
            series_dir = source_root
        else:
            top_level = relative.parts[0]
            if layout == "series_dirs" and not top_level.startswith("series-"):
                current.discard(str(path))
                continue
            # Job/archive legacy reads use direct series-* folders. Inbox reads
            # use every first-level directory, even when it wraps other series.
            series_dir = source_root / top_level
        try:
            if _unchanged(connection, path):
                skipped += 1
                continue
            record = _dicom_record(path, source_root, series_dir)
            _upsert_file(connection, path, source_root, "dicom")
            _store_dicom_record(connection, record)
            indexed += 1
        except FileNotFoundError:
            # A commit/archive move can remove a file after directory discovery.
            current.discard(str(path))
            continue
        except Exception as exc:
            connection.execute("DELETE FROM dicom_instances WHERE path = ?", (str(path),))
            try:
                _upsert_file(
                    connection,
                    path,
                    source_root,
                    "dicom",
                    status="error",
                    error=f"{type(exc).__name__}: {exc}"[:500],
                )
            except OSError:
                current.discard(str(path))
                continue
            errors += 1
        if (indexed + skipped + errors) % 100 == 0:
            connection.commit()
    _mark_deleted(connection, source_root, "dicom", current)
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
        (f"source_complete:{source_root}", _now()),
    )
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
        (f"source_errors:{source_root}", str(errors)),
    )
    connection.execute(
        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, '0')",
        (f"source_scanning:{source_root}",),
    )
    _refresh_source_revision(connection, source_root, "dicom")
    return {"indexed": indexed, "skipped": skipped, "errors": errors}


def _source_lock(project: Project, root: Path) -> Path:
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return Path(project.ingest_dir) / "locks" / f"metadata_index_{digest}.lock"


def _default_dicom_sources(project: Project) -> List[Tuple[Path, str]]:
    """Discover the exact source roots and layouts used by timeline callers."""

    sources: List[Tuple[Path, str]] = []
    inbox = Path(project.dicom_dir)
    for subject_dir in sorted(inbox.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if session_dir.is_dir():
                sources.append((session_dir, "first_level"))
    archive = Path(project.archive_dir)
    for dicoms in sorted(archive.glob("sub-*/ses-*/*/dicoms")):
        if dicoms.is_dir():
            sources.append((dicoms, "series_dirs"))
    jobs_root = Path(project.ingest_dir) / "jobs"
    for job_dir in sorted(jobs_root.glob("*")) if jobs_root.exists() else []:
        dicoms = job_dir / "dicoms"
        if dicoms.is_dir():
            sources.append((dicoms, "series_dirs"))
    return sources


def _previously_indexed_dicom_sources(project: Project) -> List[Path]:
    """Include vanished roots so default scans can record their deletion."""

    if not index_path(project).exists():
        return []
    try:
        with _connect(project, readonly=True) as connection:
            rows = connection.execute(
                "SELECT key FROM scan_state WHERE key LIKE 'source_complete:%'"
            ).fetchall()
    except Exception:
        return []
    return [Path(str(row["key"])[len("source_complete:"):]) for row in rows]


def scan_project_metadata(
    project: Project,
    dicom_roots: Optional[Iterable[Path]] = None,
    *,
    layout: str = "auto",
    include_static: bool = True,
) -> Dict[str, Any]:
    """Incrementally index selected DICOM roots and optional file inventories."""

    started = time.monotonic()
    totals = {"indexed": 0, "skipped": 0, "errors": 0, "files": 0}
    if dicom_roots is None:
        sources = _default_dicom_sources(project)
        seen = {root for root, _ in sources}
        for root in _previously_indexed_dicom_sources(project):
            if root in seen:
                continue
            try:
                root.relative_to(Path(project.dicom_dir))
                source_layout = "first_level"
            except ValueError:
                source_layout = "series_dirs"
            sources.append((root, source_layout))
            seen.add(root)
    else:
        sources = [(Path(root), layout) for root in dicom_roots]
    for root, source_layout in sources:
        try:
            with file_lock(_source_lock(project, root), timeout_seconds=60):
                with _connect(project) as connection:
                    result = _scan_dicom_source(
                        root, connection, layout=source_layout
                    )
                    for key in ("indexed", "skipped", "errors"):
                        totals[key] += result[key]
        except OSError as exc:
            totals["errors"] += 1
            try:
                with _connect(project) as connection:
                    connection.execute(
                        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
                        (f"source_errors:{root}", "1"),
                    )
                    connection.execute(
                        "INSERT OR REPLACE INTO scan_state(key, value) VALUES (?, ?)",
                        (f"source_scanning:{root}", "0"),
                    )
            except Exception:
                pass
            continue
    if include_static:
        with file_lock(
            Path(project.ingest_dir) / "locks" / "metadata_index_static.lock",
            timeout_seconds=60,
        ):
            with _connect(project) as connection:
                totals["files"] += _index_static_tree(
                    connection, Path(project.bids_dir), "bids"
                )
                totals["files"] += _index_static_tree(
                    connection, Path(project.identity_dir), "identity"
                )
                jobs_root = Path(project.ingest_dir) / "jobs"
                for job_dir in sorted(jobs_root.glob("*")) if jobs_root.exists() else []:
                    if job_dir.is_dir():
                        totals["files"] += _index_static_tree(
                            connection,
                            job_dir,
                            "job",
                            only_files=JOB_METADATA_FILES,
                        )
    totals["elapsed_seconds"] = round(time.monotonic() - started, 3)
    totals["sources"] = len(sources)
    totals["status"] = "complete_with_errors" if totals["errors"] else "complete"
    return totals


def query_dicom_records(
    project: Project, source_root: Path
) -> Optional[List[Dict[str, Any]]]:
    """Return indexed DICOM records only after a complete source scan."""

    if not index_path(project).exists():
        return None
    root = str(Path(source_root))
    with _connect(project, readonly=True) as connection:
        states = dict(
            connection.execute(
                "SELECT key, value FROM scan_state WHERE key IN (?, ?)",
                (f"source_complete:{root}", f"source_scanning:{root}"),
            ).fetchall()
        )
        if (
            f"source_complete:{root}" not in states
            or states.get(f"source_scanning:{root}") == "1"
        ):
            return None
        rows = connection.execute(
            """
            SELECT * FROM dicom_instances
            WHERE source_root = ?
            ORDER BY path
            """,
            (root,),
        ).fetchall()
        scanning = connection.execute(
            "SELECT value FROM scan_state WHERE key = ?",
            (f"source_scanning:{root}",),
        ).fetchone()
        if scanning and scanning["value"] == "1":
            return None
        return [dict(row) for row in rows]


def query_dicom_patient_names(
    project: Project,
    source_root: Path,
    *,
    include_series_uids: Optional[set[str]] = None,
    include_series_dirs: Optional[set[str]] = None,
    layout: str = "auto",
) -> Optional[List[str]]:
    """Match legacy one-file-per-series PatientName reads for one source.

    ``None`` means this source needs its legacy reader. Sources with header
    errors use fallback because the first file in a series may be the unreadable
    one; querying only successfully parsed instances could otherwise diverge.
    """

    if not index_path(project).exists():
        return None
    source_root = Path(source_root)
    root = str(source_root)
    with _connect(project, readonly=True) as connection:
        states = dict(
            connection.execute(
                "SELECT key, value FROM scan_state WHERE key IN (?, ?, ?)",
                (
                    f"source_complete:{root}",
                    f"source_errors:{root}",
                    f"source_scanning:{root}",
                ),
            ).fetchall()
        )
        if (
            f"source_complete:{root}" not in states
            or states.get(f"source_scanning:{root}") == "1"
        ):
            return None
        if int(states.get(f"source_errors:{root}", "0") or 0):
            return None
        rows = connection.execute(
            """
            SELECT series_dir, series_uid, patient_name, path FROM dicom_instances
            WHERE source_root = ?
            ORDER BY series_dir, path
            """,
            (root,),
        ).fetchall()
        scanning = connection.execute(
            "SELECT value FROM scan_state WHERE key = ?",
            (f"source_scanning:{root}",),
        ).fetchone()
        if scanning and scanning["value"] == "1":
            return None
    if layout == "series_dirs":
        rows = [
            row
            for row in rows
            if str(row["path"]).lower().endswith(".dcm")
            and Path(row["path"]).parent == source_root / str(row["series_dir"])
        ]
    if include_series_uids is not None and include_series_dirs is not None:
        rows = [
            row
            for row in rows
            if str(row["path"]).lower().endswith(".dcm")
            and Path(row["path"]).parent == source_root / str(row["series_dir"])
        ]
        rows = [
            row
            for row in rows
            if str(row["series_uid"] or "") in include_series_uids
            or str(row["series_dir"] or "") in include_series_dirs
        ]
    elif include_series_uids is not None:
        rows = [row for row in rows if str(row["series_uid"] or "") in include_series_uids]
    elif include_series_dirs is not None:
        rows = [row for row in rows if str(row["series_dir"] or "") in include_series_dirs]
    try:
        has_directories = any(path.is_dir() for path in source_root.iterdir())
    except OSError:
        return None
    if has_directories:
        # Legacy readers ignore loose root files when series directories exist.
        rows = [row for row in rows if row["series_dir"] != source_root.name]
        first_by_series = {}
        for row in rows:
            first_by_series.setdefault(row["series_dir"], row)
        selected = list(first_by_series.values())
    else:
        # With no series directories the legacy inbox reader tries every file.
        selected = list(rows)
    return sorted(
        {
            str(row["patient_name"] or "").strip()
            for row in selected
            if str(row["patient_name"] or "").strip()
        }
    )


def bids_protocol_input_signature(
    bids_dir: Path, subject: str, session: str
) -> str:
    """Fingerprint only files that can affect committed protocol findings."""

    session_dir = Path(bids_dir) / subject / session
    relevant = []
    if session_dir.is_dir():
        for path in sorted(session_dir.rglob("*")):
            if not path.is_file() or not path.name.endswith(
                (".nii.gz", ".nii", ".json", ".bval", ".bvec")
            ):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            relevant.append(
                [
                    str(path.relative_to(session_dir)),
                    stat.st_size,
                    stat.st_mtime_ns,
                ]
            )
    payload = json.dumps(relevant, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_bids_protocol_cache(
    project: Project, subject: str, session: str, rules_hash: str
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Return the current input signature and a valid cached result, if any."""

    signature = bids_protocol_input_signature(
        Path(project.bids_dir), subject, session
    )
    if not index_path(project).exists():
        return signature, None
    with _connect(project, readonly=True) as connection:
        row = connection.execute(
            """
            SELECT rules_hash, input_signature, result_json
            FROM bids_protocol_cache WHERE subject = ? AND session = ?
            """,
            (subject, session),
        ).fetchone()
    if (
        row
        and row["rules_hash"] == rules_hash
        and row["input_signature"] == signature
    ):
        try:
            result = json.loads(row["result_json"])
        except (TypeError, json.JSONDecodeError):
            return signature, None
        if isinstance(result, dict):
            return signature, result
    return signature, None


def store_bids_protocol_cache(
    project: Project,
    subject: str,
    session: str,
    rules_hash: str,
    input_signature: str,
    result: Dict[str, Any],
) -> None:
    """Store derived protocol findings under the signature that was evaluated."""

    payload = json.dumps(result, sort_keys=True, separators=(",", ":"))
    with _connect(project) as connection:
        connection.execute(
            """
            INSERT INTO bids_protocol_cache(
                subject, session, rules_hash, input_signature, result_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(subject, session) DO UPDATE SET
                rules_hash=excluded.rules_hash,
                input_signature=excluded.input_signature,
                result_json=excluded.result_json,
                updated_at=excluded.updated_at
            """,
            (subject, session, rules_hash, input_signature, payload, _now()),
        )


def source_error_count(project: Project, source_root: Path) -> int:
    """Return the latest header-read error count for one indexed source."""

    if not index_path(project).exists():
        return 0
    with _connect(project, readonly=True) as connection:
        row = connection.execute(
            "SELECT value FROM scan_state WHERE key = ?",
            (f"source_errors:{Path(source_root)}",),
        ).fetchone()
    return int(row["value"]) if row else 0


def metadata_index_revision(project: Project) -> Optional[int]:
    """Return the last completed logical scan revision without writing."""

    if not index_path(project).exists():
        return None
    with _connect(project, readonly=True) as connection:
        row = connection.execute(
            "SELECT value FROM scan_state WHERE key = 'index_revision'"
        ).fetchone()
    return int(row["value"]) if row else None


def index_status(project: Project) -> Dict[str, Any]:
    """Return non-PHI scanner status for diagnostics."""

    if not index_path(project).exists():
        return {"exists": False, "schema_version": SCHEMA_VERSION}
    with _connect(project, readonly=True) as connection:
        files = connection.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        instances = connection.execute(
            "SELECT COUNT(*) FROM dicom_instances"
        ).fetchone()[0]
        protocol_results = connection.execute(
            "SELECT COUNT(*) FROM bids_protocol_cache"
        ).fetchone()[0]
        states = dict(
            connection.execute("SELECT key, value FROM scan_state").fetchall()
        )
    return {
        "exists": True,
        "schema_version": states.get("schema_version", SCHEMA_VERSION),
        "files": files,
        "dicom_instances": instances,
        "bids_protocol_results": protocol_results,
        "revision": int(states["index_revision"]) if "index_revision" in states else None,
        "sources_in_progress": sum(
            value == "1" for key, value in states.items() if key.startswith("source_scanning:")
        ),
        "last_source_scan": max(
            (value for key, value in states.items() if key.startswith("source_complete:")),
            default="",
        ),
    }
