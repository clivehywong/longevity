"""Recover committed BIDS sessions into guarded ingest-job records."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pydicom

from .dicom_ingest import _identity_hash
from .ingest_jobs import create_job, list_jobs, update_job
from .ingest_validation import IngestValidationError, validate_upload_target
from .paths import atomic_write_json, file_lock, sha256_file
from .projects import Project
from .session_attempts import (
    SessionAttemptError,
    load_attempt_for_session,
    session_key_for_plan,
)
from .session_keys import SessionKey
from .uncommit import _derivative_references


class RecoveryError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tree_signature(root: Path) -> str:
    digest = hashlib.sha256()
    if not Path(root).exists():
        return ""
    for path in sorted(Path(root).rglob("*")):
        if not path.is_file():
            continue
        stat = path.stat()
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(str(stat.st_mtime_ns).encode("ascii"))
    return digest.hexdigest()


def _has_files(root: Path) -> bool:
    return Path(root).is_dir() and any(path.is_file() for path in Path(root).rglob("*"))


def _dicom_source(project: Project, subject: str, session: str) -> Optional[Path]:
    inbox_root = Path(project.dicom_dir)
    exact = inbox_root / subject / session
    if _has_files(exact):
        return exact
    for candidate in sorted(inbox_root.glob(f"{subject} */{session}")):
        if _has_files(candidate):
            return candidate
    archive_root = Path(project.archive_dir) / subject / session
    for candidate in sorted(archive_root.glob("*/dicoms"), reverse=True):
        if _has_files(candidate):
            return candidate
    return None


def _workflow_block(project: Project, subject: str, session: str) -> bool:
    workflow = Path(project.bids_dir).parent / ".neuconn" / "hpc_workflow_state.json"
    if not workflow.exists():
        return False
    text = workflow.read_text(encoding="utf-8", errors="replace")
    return subject in text and session in text


def plan_bids_recovery(project: Project, subject: str, session: str) -> Dict[str, Any]:
    """Build a read-only recovery preview for one committed BIDS session."""

    try:
        validate_upload_target(project, subject, session)
    except IngestValidationError as exc:
        raise RecoveryError(str(exc)) from exc
    bids_session = Path(project.bids_dir) / subject / session
    if not bids_session.is_dir():
        raise RecoveryError(f"Committed BIDS session is missing: {bids_session}")
    existing = [
        job for job in list_jobs(project, limit=100000)
        if job.get("subject") == subject and job.get("session") == session
    ]
    if existing:
        raise RecoveryError(
            f"An ingest job already exists for {subject}/{session}; recovery is not needed."
        )
    nifti_files = sorted(bids_session.rglob("*.nii.gz"))
    if not nifti_files:
        raise RecoveryError(f"No NIfTI files were found in {bids_session}")
    source = _dicom_source(project, subject, session)
    derivatives = _derivative_references(project, subject, session)
    workflow_block = _workflow_block(project, subject, session)
    return {
        "version": 1,
        "project_id": project.id,
        "session_key": SessionKey(project.id, subject, session),
        "subject": subject,
        "session": session,
        "bids_session": str(bids_session),
        "bids_signature": _tree_signature(bids_session),
        "nifti_count": len(nifti_files),
        "dicom_source": str(source) if source else "",
        "dicom_signature": _tree_signature(source) if source else "",
        "derivatives": derivatives,
        "workflow_block": workflow_block,
        "can_apply": True,
        "created_at": _now(),
    }


def _sidecar_path(nifti: Path) -> Path:
    return nifti.with_name(nifti.name[:-len(".nii.gz")] + ".json")


def _load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _series_directories(source: Optional[Path]) -> Dict[int, Path]:
    result: Dict[int, Path] = {}
    if not source:
        return result
    for directory in sorted(path for path in source.iterdir() if path.is_dir()):
        first = next((path for path in sorted(directory.rglob("*")) if path.is_file()), None)
        if not first:
            continue
        try:
            ds = pydicom.dcmread(str(first), stop_before_pixels=True, force=True)
            number = int(getattr(ds, "SeriesNumber", 0) or 0)
        except Exception:
            continue
        if number > 0 and number not in result:
            result[number] = directory
    return result


def _dicom_metadata(directory: Optional[Path]) -> Dict[str, Any]:
    if not directory:
        return {}
    first = next((path for path in sorted(directory.rglob("*")) if path.is_file()), None)
    if not first:
        return {}
    try:
        ds = pydicom.dcmread(str(first), stop_before_pixels=True, force=True)
    except Exception:
        return {}
    identity = _identity_hash(
        {
            "PatientID": getattr(ds, "PatientID", None),
            "PatientName": getattr(ds, "PatientName", None),
            "PatientBirthDate": getattr(ds, "PatientBirthDate", None),
        }
    )
    return {
        "patient_name": str(getattr(ds, "PatientName", "") or ""),
        "identity_hash": identity,
        "series_uid": str(getattr(ds, "SeriesInstanceUID", "") or ""),
        "study_uid": str(getattr(ds, "StudyInstanceUID", "") or ""),
        "description": str(getattr(ds, "SeriesDescription", "") or ""),
        "dicom_count": sum(1 for path in directory.rglob("*") if path.is_file()),
    }


def _mapping_for_bids_file(
    project: Project,
    job_dir: Path,
    bids_session: Path,
    nifti: Path,
    series_dir: Optional[Path],
) -> Dict[str, Any]:
    subject = bids_session.parent.name
    session = bids_session.name
    stem = nifti.name[:-len(".nii.gz")]
    parts = stem.split("_")
    suffix = parts[-1]
    entities = {}
    for part in parts[2:-1]:
        if "-" in part:
            key, value = part.split("-", 1)
            entities[key] = value
    target_rel = nifti.parent.relative_to(bids_session) / stem
    staged_dir = job_dir / "nifti" / (series_dir.name if series_dir else "recovered")
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged_nifti = staged_dir / nifti.name
    shutil.copy2(nifti, staged_nifti)
    sidecar = _sidecar_path(nifti)
    staged_json = staged_dir / sidecar.name
    if sidecar.exists():
        shutil.copy2(sidecar, staged_json)
    primary = {"nifti": str(staged_nifti), "json": str(staged_json) if sidecar.exists() else ""}
    for extension in ("bval", "bvec"):
        source = nifti.with_name(stem + f".{extension}")
        if source.exists():
            target = staged_dir / source.name
            shutil.copy2(source, target)
            primary[extension] = str(target)
    metadata = _load_json(sidecar)
    dicom = _dicom_metadata(series_dir)
    series_number = int(metadata.get("SeriesNumber") or 0)
    return {
        "series_uid": dicom.get("series_uid") or str(metadata.get("SeriesInstanceUID", "")),
        "series_number": series_number,
        "description": dicom.get("description") or str(metadata.get("SeriesDescription", "")),
        "study_uid": dicom.get("study_uid") or str(metadata.get("StudyInstanceUID", "")),
        "patient_name": dicom.get("patient_name", ""),
        "identity_hash": dicom.get("identity_hash", ""),
        "dicom_count": dicom.get("dicom_count", 0),
        "source_sha256": sha256_file(nifti),
        "primary_output": primary,
        "mapping": {
            "action": "include",
            "target_path": f"{subject}/{session}/{target_rel}",
            "target": stem,
            "suffix": suffix,
            "task": entities.get("task", ""),
            "entities": entities,
            "reason": "Recovered from committed BIDS",
        },
    }


def _link_dicom_tree(source: Optional[Path], destination: Path) -> None:
    if not source:
        return
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, target)
        except (OSError, FileExistsError):
            if not target.exists():
                shutil.copy2(path, target)


def _audit(project: Project, record: Dict[str, Any]) -> None:
    path = Path(project.audit_dir) / "bids_recovery.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def apply_bids_recovery(
    project: Project,
    plan: Dict[str, Any],
    actor: str,
    is_admin: bool,
    session_key: Optional[SessionKey] = None,
) -> Dict[str, Any]:
    """Create a recovered committed job without modifying BIDS or DICOM sources."""

    if not is_admin:
        raise RecoveryError("Administrator access is required to recover a committed session.")
    if not plan.get("can_apply"):
        raise RecoveryError("This recovery preview cannot be applied.")
    subject = str(plan["subject"])
    session = str(plan["session"])
    bids_session = Path(plan["bids_session"])
    source = Path(plan["dicom_source"]) if plan.get("dicom_source") else None
    expected_key = session_key or plan.get("session_key") or session_key_for_plan(
        project, plan
    )
    if expected_key != session_key_for_plan(project, plan):
        raise RecoveryError("The requested SessionKey does not match the recovery plan")
    lock = Path(project.ingest_dir) / "locks" / "bids_recovery.lock"
    with file_lock(lock):
        if _tree_signature(bids_session) != plan.get("bids_signature"):
            raise RecoveryError("The BIDS session changed after the preview. Preview again.")
        if source and _tree_signature(source) != plan.get("dicom_signature"):
            raise RecoveryError("The DICOM source changed after the preview. Preview again.")
        # Re-run all read-only guards under the write lock.
        plan_bids_recovery(project, subject, session)

        try:
            job_dir = create_job(project, subject, session, actor, "bids-recovery")
        except IngestValidationError as exc:
            raise RecoveryError(str(exc)) from exc
        try:
            try:
                load_attempt_for_session(project, expected_key, job_dir.name)
            except SessionAttemptError as exc:
                raise RecoveryError(str(exc)) from exc
            series_dirs = _series_directories(source)
            entries = []
            for nifti in sorted(bids_session.rglob("*.nii.gz")):
                sidecar = _load_json(_sidecar_path(nifti))
                number = int(sidecar.get("SeriesNumber") or 0)
                entries.append(
                    _mapping_for_bids_file(
                        project,
                        job_dir,
                        bids_session,
                        nifti,
                        series_dirs.get(number),
                    )
                )
            if not entries:
                raise RecoveryError("No recoverable NIfTI series were found.")
            if source:
                _link_dicom_tree(source, job_dir / "dicoms")
            atomic_write_json(
                job_dir / "series.json",
                {
                    "series": entries,
                    "mapping_summary": {"missing": {}, "extra": {}},
                    "recovered_from_bids": True,
                },
                mode=0o600,
            )
            atomic_write_json(
                job_dir / "t1_identity.json",
                {
                    "status": "unavailable",
                    "reason": "Recovered from BIDS; rerun the T1 identity check before recommit.",
                    "pairs": [],
                    "best_score": None,
                },
                mode=0o600,
            )
            atomic_write_json(
                job_dir / "data_checks.json",
                {
                    "status": "warn",
                    "warnings": [
                        "Recovered from committed BIDS; verify DICOM identity and protocol before recommit."
                    ],
                },
                mode=0o600,
            )
            timestamp = _now()
            update_job(
                job_dir,
                status="committed",
                committed_at=timestamp,
                recovered_from_bids=True,
                recovered_at=timestamp,
                recovered_by=actor,
                recovered_bids_signature=plan["bids_signature"],
                source_dicom_root=str(source) if source else "",
                error="",
            )
            record = {
                "timestamp": timestamp,
                "actor": actor,
                "action": "recover_committed_bids_session",
                "job_id": job_dir.name,
                "subject": subject,
                "session": session,
                "series_count": len(entries),
                "dicom_source": str(source) if source else "",
                "bids_modified": False,
                "dicom_sources_modified": False,
            }
            atomic_write_json(job_dir / "commit" / "recovered_manifest.json", record, mode=0o600)
            _audit(project, record)
            return record
        except BaseException:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
