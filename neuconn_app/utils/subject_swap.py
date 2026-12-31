"""Transactional subject swaps between two uncommitted ingest jobs."""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from .ingest_jobs import load_job, update_job
from .ingest_validation import IngestValidationError, validate_ingest_target
from .paths import atomic_write_json, file_lock, sha256_file
from .projects import Project
from .subject_admin import _prefix_replace, _refresh_data_checks, reset_identity_for_assignment


class SwapError(RuntimeError):
    pass


def _series_payload(job_dir: Path) -> Dict[str, Any]:
    path = Path(job_dir) / "series.json"
    if not path.exists():
        raise SwapError(f"Missing series.json in {job_dir}")
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _patient_names(payload: Dict[str, Any]) -> list[str]:
    return sorted(
        {
            str(entry.get("patient_name", "")).strip()
            for entry in payload.get("series", [])
            if str(entry.get("patient_name", "")).strip()
        }
    )


def _plan_job(project: Project, job_id: str) -> Dict[str, Any]:
    job_dir = project.job_dir(job_id)
    try:
        job = load_job(job_dir)
    except Exception as exc:
        raise SwapError(f"Cannot load ingest job {job_id}.") from exc
    if job.get("status") != "review_ready":
        raise SwapError(
            f"Job {job_id} is {job.get('status')}; only review_ready jobs can be swapped."
        )
    payload = _series_payload(job_dir)
    return {
        "job_id": job_id,
        "job_dir": str(job_dir),
        "subject": str(job["subject"]),
        "session": str(job["session"]),
        "updated_at": str(job.get("updated_at", "")),
        "series_sha256": sha256_file(job_dir / "series.json"),
        "patient_names": _patient_names(payload),
    }


def plan_subject_swap(project: Project, first_job_id: str, second_job_id: str) -> Dict[str, Any]:
    """Build a read-only preview for exchanging two pending jobs' subjects."""

    if first_job_id == second_job_id:
        raise SwapError("Choose two different ingest jobs.")
    first = _plan_job(project, first_job_id)
    second = _plan_job(project, second_job_id)
    if first["subject"] == second["subject"]:
        raise SwapError("The two jobs already have the same subject assignment.")
    try:
        validate_ingest_target(project, second["subject"], first["session"])
        validate_ingest_target(project, first["subject"], second["session"])
    except IngestValidationError as exc:
        raise SwapError(str(exc)) from exc
    first["new_subject"] = second["subject"]
    first["new_session"] = first["session"]
    second["new_subject"] = first["subject"]
    second["new_session"] = second["session"]
    return {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "jobs": [first, second],
        "bids_modified": False,
        "dicom_sources_modified": False,
    }


def _check_unchanged(job_dir: Path, planned: Dict[str, Any]) -> None:
    job = load_job(job_dir)
    if job.get("status") != "review_ready":
        raise SwapError(f"Job {planned['job_id']} changed status after the preview.")
    if str(job.get("updated_at", "")) != planned["updated_at"]:
        raise SwapError(f"Job {planned['job_id']} changed after the preview. Preview again.")
    if sha256_file(job_dir / "series.json") != planned["series_sha256"]:
        raise SwapError(
            f"Job {planned['job_id']} series mappings changed after the preview. Preview again."
        )


def _audit(project: Project, record: Dict[str, Any]) -> None:
    path = Path(project.audit_dir) / "subject_swap.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def apply_subject_swap(project: Project, plan: Dict[str, Any], actor: str) -> Dict[str, Any]:
    """Swap both pending job subjects with backups and two-job rollback."""

    planned_jobs = plan.get("jobs") or []
    if len(planned_jobs) != 2:
        raise SwapError("Invalid swap preview. Preview again.")
    first, second = planned_jobs
    if (
        first.get("new_subject") != second.get("subject")
        or second.get("new_subject") != first.get("subject")
        or first.get("new_session") != first.get("session")
        or second.get("new_session") != second.get("session")
    ):
        raise SwapError("Invalid swap destinations. Preview again.")
    job_dirs = [project.job_dir(first["job_id"]), project.job_dir(second["job_id"])]
    global_lock = Path(project.ingest_dir) / "locks" / "subject_swap.lock"
    ordered_dirs = sorted(job_dirs, key=str)
    with file_lock(global_lock):
        with file_lock(ordered_dirs[0] / "swap.lock"):
            with file_lock(ordered_dirs[1] / "swap.lock"):
                for planned, job_dir in zip((first, second), job_dirs):
                    _check_unchanged(job_dir, planned)
                # Revalidate the complete preview under the write lock.
                plan_subject_swap(project, first["job_id"], second["job_id"])

                timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
                backup_root = Path(project.backup_dir) / f"subject_swap_{timestamp}"
                backup_root.mkdir(parents=True, exist_ok=False)
                relative_names = (
                    "job.json",
                    "series.json",
                    "data_checks.json",
                    "t1_identity.json",
                    "identity_comparison.json",
                )
                for planned, job_dir in zip((first, second), job_dirs):
                    backup_job = backup_root / planned["job_id"]
                    backup_job.mkdir(parents=True, exist_ok=True)
                    for name in relative_names:
                        source = job_dir / name
                        if source.exists():
                            shutil.copy2(source, backup_job / name)

                try:
                    for planned, job_dir in zip((first, second), job_dirs):
                        payload = _series_payload(job_dir)
                        changes = 0
                        for entry in payload.get("series", []):
                            mapping = entry.get("mapping", {})
                            before = mapping.get("target_path", "")
                            _prefix_replace(
                                mapping,
                                planned["subject"],
                                planned["session"],
                                planned["new_subject"],
                                planned["new_session"],
                            )
                            changes += mapping.get("target_path", "") != before
                        atomic_write_json(job_dir / "series.json", payload, mode=0o600)
                        update_job(
                            job_dir,
                            subject=planned["new_subject"],
                            session=planned["new_session"],
                        )
                        reset_identity_for_assignment(
                            project,
                            job_dir,
                            planned["new_subject"],
                            planned["new_session"],
                            "Subject assignment swapped; administrator or authorized identity reviewer review is required before commit.",
                        )
                        checks = _refresh_data_checks(
                            project, job_dir, planned["new_subject"]
                        )
                        planned["data_check_status"] = checks.get("status", "unknown")
                        planned["mapping_changes"] = changes

                    record = {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "actor": actor,
                        "action": "pending_job_subject_swap",
                        "backup": str(backup_root),
                        "bids_modified": False,
                        "dicom_sources_modified": False,
                        "jobs": [
                            {
                                "job_id": planned["job_id"],
                                "from": f"{planned['subject']}/{planned['session']}",
                                "to": f"{planned['new_subject']}/{planned['new_session']}",
                                "mapping_changes": planned["mapping_changes"],
                                "data_check_status": planned["data_check_status"],
                            }
                            for planned in (first, second)
                        ],
                    }
                    _audit(project, record)
                except BaseException:
                    for planned, job_dir in zip((first, second), job_dirs):
                        backup_job = backup_root / planned["job_id"]
                        for name in relative_names:
                            backup_file = backup_job / name
                            target = job_dir / name
                            if backup_file.exists():
                                shutil.copy2(backup_file, target)
                            else:
                                target.unlink(missing_ok=True)
                    raise

                return record
