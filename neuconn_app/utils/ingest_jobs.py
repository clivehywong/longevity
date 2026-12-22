"""Persistent ingest job state and worker process management."""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .paths import (
    atomic_write_json,
    ensure_within,
    file_lock,
    json_payload_bytes,
    read_json,
)
from .ingest_validation import validate_upload_target
from .projects import Project


REPO_ROOT = Path(__file__).resolve().parents[2]


class JobError(RuntimeError):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_job_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def job_paths(job_dir: Path) -> Dict[str, Path]:
    job_dir = Path(job_dir)
    return {
        "job": job_dir,
        "source": job_dir / "source",
        "dicoms": job_dir / "dicoms",
        "nifti": job_dir / "nifti",
        "previews": job_dir / "previews",
        "logs": job_dir / "logs",
        "private": job_dir / "private",
        "commit": job_dir / "commit",
        "job_json": job_dir / "job.json",
        "series_json": job_dir / "series.json",
        "identity_json": job_dir / "t1_identity.json",
        "data_checks_json": job_dir / "data_checks.json",
        "protocol_checks_json": job_dir / "protocol_checks.json",
        "identity_comparison_json": job_dir / "identity_comparison.json",
        "manifest_json": job_dir / "manifest.json",
    }


def create_job(
    project: Project,
    subject: str,
    session: str,
    created_by: str,
    source_kind: str,
) -> Path:
    validate_upload_target(project, subject, session)
    project.ensure_layout()
    job_id = new_job_id()
    job_dir = project.job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=False)
    try:
        os.chmod(job_dir, 0o700)
    except OSError:
        pass
    paths = job_paths(job_dir)
    for key in ("source", "dicoms", "nifti", "previews", "logs", "private", "commit"):
        paths[key].mkdir(parents=True, exist_ok=True)
    os.chmod(paths["private"], 0o700)
    job = {
        "job_id": job_id,
        "project_id": project.id,
        "subject": subject,
        "session": session,
        "created_by": created_by,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "heartbeat": time.time(),
        "status": "created",
        "source_kind": source_kind,
        "worker_pid": None,
        "error": "",
    }
    atomic_write_json(paths["job_json"], job, mode=0o664)
    return job_dir


def load_job(job_dir: Path) -> Dict[str, Any]:
    job = read_json(Path(job_dir) / "job.json")
    if not isinstance(job, dict):
        raise JobError(f"Missing or invalid job.json in {job_dir}")
    return job


def save_job(
    job_dir: Path,
    job: Dict[str, Any],
    before_write: Optional[Callable[[Path, bytes], None]] = None,
) -> None:
    """Persist *job*.

    ``before_write`` is an optional journal hook called with the exact bytes
    the replacement will install, immediately before the atomic write. It
    defaults to ``None``, so every existing caller is unchanged.
    """

    job["updated_at"] = _now_iso()
    path = Path(job_dir) / "job.json"
    if before_write is not None:
        before_write(path, json_payload_bytes(job))
    atomic_write_json(path, job, mode=0o664)


def update_job(
    job_dir: Path,
    before_write: Optional[Callable[[Path, bytes], None]] = None,
    **fields: Any,
) -> Dict[str, Any]:
    expected_statuses = fields.pop("expected_statuses", None)
    job_dir = Path(job_dir)
    with file_lock(job_dir / "job.lock"):
        job = load_job(job_dir)
        if expected_statuses is not None and job.get("status") not in expected_statuses:
            raise JobError(
                f"Job {job_dir.name} is {job.get('status')}; expected one of "
                f"{sorted(expected_statuses)}."
            )
        job.update(fields)
        save_job(job_dir, job, before_write=before_write)
        return job


def list_jobs(project: Project, limit: int = 50) -> List[Dict[str, Any]]:
    jobs_root = Path(project.ingest_dir) / "jobs"
    if not jobs_root.exists():
        return []
    jobs = []
    for path in sorted(jobs_root.iterdir(), reverse=True):
        if not path.is_dir():
            continue
        try:
            job = load_job(path)
        except Exception:
            continue
        # The directory scopes the store, but a cloned or manually edited
        # job.json can carry a foreign project_id. Legacy jobs without the field
        # belong to this store; explicit foreign records are never projected.
        if str(job.get("project_id") or project.id) != project.id:
            continue
        job["_job_dir"] = str(path)
        jobs.append(job)
        if len(jobs) >= limit:
            break
    return jobs


def start_worker(job_dir: Path) -> subprocess.Popen:
    job_dir = Path(job_dir)
    paths = job_paths(job_dir)
    log_path = paths["logs"] / "worker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    job = load_job(job_dir)
    status = str(job.get("status", ""))
    if status not in {"created", "failed", "queued"}:
        raise JobError(f"Cannot start a worker for job status {status}.")
    if status == "queued" and worker_alive(job):
        raise JobError("A worker is already running for this job.")
    log_handle = open(log_path, "a", encoding="utf-8")
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "neuconn_app.ingest_worker", str(job_dir)],
        cwd=str(REPO_ROOT),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env,
    )
    try:
        update_job(
            job_dir,
            expected_statuses={"created", "failed", "queued"},
            worker_pid=proc.pid,
            status="queued",
        )
    except BaseException:
        proc.terminate()
        raise
    return proc


def worker_alive(job: Dict[str, Any]) -> bool:
    pid = job.get("worker_pid")
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def refresh_orphan(job_dir: Path, stale_seconds: int = 900) -> Dict[str, Any]:
    job_dir = Path(job_dir)
    # Use the same lock as update_job so a stale read cannot clobber a
    # concurrent cancellation or worker status update.
    with file_lock(job_dir / "job.lock"):
        job = load_job(job_dir)
        if job.get("status") in (
            "completed", "committed", "failed", "cancelled", "review_ready"
        ):
            return job
        heartbeat = float(job.get("heartbeat") or 0)
        if heartbeat and time.time() - heartbeat < stale_seconds:
            return job
        # No heartbeat: mark as failed only if no process is alive.
        if not worker_alive(job):
            job["status"] = "failed"
            job["error"] = job.get("error") or "Worker stopped without completing."
            save_job(job_dir, job)
        return job


def cancel_job(job_dir: Path) -> None:
    job = load_job(job_dir)
    pid = job.get("worker_pid")
    if pid and worker_alive(job):
        try:
            os.killpg(os.getpgid(int(pid)), signal.SIGTERM)
        except Exception:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except Exception:
                pass
    update_job(job_dir, status="cancelled", error="Cancelled by user.")


def scan_inbox(project: Project, include_names: bool = False) -> List[Dict[str, Any]]:
    """List top-level items in the project's DICOM inbox.

    Names are hidden by default because they may contain patient identifiers.
    """

    inbox = Path(project.dicom_dir)
    if not inbox.exists():
        return []
    items: List[Dict[str, Any]] = []
    for idx, entry in enumerate(sorted(inbox.iterdir()), 1):
        if entry.name.startswith("."):
            continue
        files = [p for p in entry.rglob("*") if p.is_file()] if entry.is_dir() else [entry]
        if not files:
            continue
        size = sum(p.stat().st_size for p in files)
        items.append(
            {
                "item_id": f"inbox-{idx:03d}",
                "path": str(entry),
                "display_name": entry.name if include_names else f"Inbox item {idx}",
                "is_dir": entry.is_dir(),
                "file_count": len(files),
                "size_bytes": size,
                "modified": datetime.fromtimestamp(
                    entry.stat().st_mtime, tz=timezone.utc
                ).isoformat(),
            }
        )
    return items


def stage_inbox_item(entry_path: Path, job_dir: Path) -> Path:
    """Copy an inbox item into the job's source directory without moving it."""

    source_dir = job_paths(job_dir)["source"]
    entry_path = Path(entry_path)
    if entry_path.is_file():
        if entry_path.suffix.lower() == ".zip":
            target = ensure_within(source_dir, source_dir / "upload.zip")
            if target.exists():
                raise JobError(f"Inbox upload target already exists: {target}")
            shutil.copy2(entry_path, target)
            return target
        inbox = source_dir / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        target = ensure_within(inbox, inbox / entry_path.name)
        shutil.copy2(entry_path, target)
        return inbox
    target = ensure_within(source_dir, source_dir / "inbox")
    if target.exists():
        raise JobError(f"Inbox staging target already exists: {target}")
    shutil.copytree(entry_path, target)
    return target


def save_uploaded_zip(uploaded_file, job_dir: Path) -> Path:
    """Stream a Streamlit UploadedFile to disk under an opaque name."""

    source_dir = job_paths(job_dir)["source"]
    target = source_dir / "upload.zip"
    source_dir.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as handle:
        while True:
            chunk = uploaded_file.read(1024 * 1024)
            if not chunk:
                break
            handle.write(chunk)
    return target


def save_uploaded_files(uploaded_files, job_dir: Path) -> Path:
    """Save one ZIP or a set of individual DICOM files under opaque names.

    Browsers cannot always upload a folder directly. This accepts either a
    session ZIP or the files selected from inside a DICOM folder. Folder
    structure is not needed because series grouping uses DICOM headers.
    """

    files = list(uploaded_files or [])
    if not files:
        raise JobError("No files were selected.")
    if len(files) == 1 and str(getattr(files[0], "name", "")).lower().endswith(".zip"):
        return save_uploaded_zip(files[0], job_dir)
    if any(str(getattr(item, "name", "")).lower().endswith(".zip") for item in files):
        raise JobError("Upload either one ZIP or individual DICOM files, not both.")

    source_dir = job_paths(job_dir)["source"]
    inbox = source_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    saved = 0
    for item in files:
        original_name = str(getattr(item, "name", "") or "")
        if "/" in original_name or "\\" in original_name:
            raise JobError(f"Unsafe uploaded filename: {original_name}")
        digest = hashlib.sha256()
        tmp_path = inbox / ".uploading"
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = item.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                handle.write(chunk)
        suffix = ".dcm" if original_name.lower().endswith((".dcm", ".ima")) else ".bin"
        target = inbox / f"{digest.hexdigest()}{suffix}"
        if target.exists():
            tmp_path.unlink(missing_ok=True)
            continue
        tmp_path.replace(target)
        saved += 1
    if not saved:
        raise JobError("No usable DICOM files were received.")
    return inbox


def archive_job_source(project: Project, job_dir: Path, subject: str, session: str) -> Optional[Path]:
    """Move staged DICOMs into the project archive after a successful commit."""

    job_dir = Path(job_dir)
    dicoms = job_dir / "dicoms"
    if not dicoms.exists():
        return None
    destination = Path(project.archive_dir) / subject / session / job_dir.name
    if destination.exists():
        raise JobError(f"Archive destination already exists: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(destination, 0o700)
    except OSError:
        pass
    shutil.move(str(dicoms), str(destination / "dicoms"))
    # Remove the PHI-bearing source copies now that the opaque archive exists.
    for candidate in (
        job_dir / "source" / "inbox",
        job_dir / "source" / "upload.zip",
        job_dir / "extracted",
    ):
        if candidate.is_dir():
            shutil.rmtree(candidate, ignore_errors=True)
        elif candidate.exists():
            try:
                candidate.unlink()
            except OSError:
                pass
    return destination
