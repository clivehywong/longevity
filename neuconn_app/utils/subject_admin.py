"""Admin tools for reassigning ingest jobs and migrating committed subjects."""

from __future__ import annotations

import csv
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .data_checks import evaluate_dicom_checks
from .dicom_ingest import _identity_hash
from .identity_history import (
    compare_with_history,
    history_path,
    load_identity_history,
    series_identity_facts,
)
from .ingest_jobs import job_paths, load_job, update_job
from .ingest_validation import IngestValidationError, validate_ingest_target
from .paths import (
    atomic_write_json,
    file_lock,
    normalize_session_id,
    normalize_subject_id,
    validate_label,
)
from .projects import Project


class ReassignError(RuntimeError):
    pass


def _prefix_replace(
    mapping: Dict[str, Any],
    old_subject: str,
    old_session: str,
    new_subject: str,
    new_session: str,
) -> None:
    target = Path(str(mapping.get("target_path", "") or ""))
    if not target.parts:
        return
    parts = list(target.parts)
    if len(parts) >= 2 and parts[0] == old_subject and parts[1] == old_session:
        parts[0] = new_subject
        parts[1] = new_session
    filename = parts[-1]
    old_prefix = f"{old_subject}_{old_session}_"
    new_prefix = f"{new_subject}_{new_session}_"
    if filename.startswith(old_prefix):
        filename = new_prefix + filename[len(old_prefix):]
    parts[-1] = filename
    mapping["target_path"] = str(Path(*parts))
    mapping["target"] = filename
    entities = mapping.setdefault("entities", {})
    entities["sub"] = new_subject[4:]
    entities["ses"] = new_session[4:]


def _refresh_data_checks(
    project: Project, job_dir: Path, subject: str
) -> Dict[str, Any]:
    path = job_paths(job_dir)["series_json"]
    payload = json.load(open(path, "r", encoding="utf-8"))
    series = payload.get("series", [])
    for entry in series:
        primary = entry.get("primary_output") or entry.get("mapping", {}).get("primary_output") or {}
        nifti = primary.get("nifti", "")
        if not nifti:
            continue
        series_dir = job_dir / "dicoms" / Path(nifti).parent.name
        files = sorted(series_dir.glob("*.dcm"))
        if not files:
            continue
        try:
            import pydicom

            first = pydicom.dcmread(str(files[0]), stop_before_pixels=True, force=True)
            entry["patient_id"] = str(getattr(first, "PatientID", "") or "")
            entry["identity_hash"] = _identity_hash(
                {
                    "PatientID": getattr(first, "PatientID", None),
                    "PatientName": getattr(first, "PatientName", None),
                    "PatientBirthDate": getattr(first, "PatientBirthDate", None),
                }
            )
            numbers = []
            for file_path in files:
                ds = pydicom.dcmread(str(file_path), stop_before_pixels=True, force=True)
                value = getattr(ds, "InstanceNumber", None)
                if value is not None:
                    numbers.append(int(value))
            entry["instance_numbers"] = numbers
        except Exception:
            continue
    checks = evaluate_dicom_checks(series, subject)
    for entry in series:
        entry.pop("patient_id", None)
        entry.pop("instance_numbers", None)
    atomic_write_json(path, payload, mode=0o600)
    atomic_write_json(job_paths(job_dir)["data_checks_json"], checks, mode=0o600)
    update_job(
        job_dir,
        data_check_status=checks["status"],
        data_check_reason="; ".join(
            checks.get("failures", []) + checks.get("warnings", [])
        )[:1000],
    )
    return checks


def reset_identity_for_assignment(
    project: Project, job_dir: Path, subject: str, session: str, reason: str
) -> Dict[str, Any]:
    """Block identity until the new assignment is checked; recompute references."""

    payload = json.load(open(job_paths(job_dir)["series_json"], "r", encoding="utf-8"))
    included = [
        entry
        for entry in payload.get("series", [])
        if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
    ]
    comparison = compare_with_history(
        series_identity_facts(included),
        load_identity_history(history_path(project.identity_dir, subject)),
        session,
    )
    atomic_write_json(job_paths(job_dir)["identity_comparison_json"], comparison, mode=0o600)
    atomic_write_json(
        job_paths(job_dir)["identity_json"],
        {
            "status": "unavailable",
            "code": "identity_reassigned",
            "reason": reason,
            "pairs": [],
            "best_score": None,
        },
        mode=0o600,
    )
    update_job(job_dir, t1_status="unavailable", t1_best_score=None)
    return comparison


def _audit_subject_action(project: Project, record: Dict[str, Any]) -> None:
    path = Path(project.audit_dir) / "subject_admin.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_suffix(".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)


def reassign_job_subject(
    project: Project,
    job_dir: Path,
    new_subject: str,
    new_session: Optional[str],
    actor: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Reassign a pending job to another subject/session before commit."""

    job_dir = Path(job_dir)
    job = load_job(job_dir)
    if job.get("status") == "committed":
        raise ReassignError(
            "This job is already committed. Use the committed-subject migration "
            "tool instead."
        )
    if job.get("status") not in ("review_ready", "failed", "cancelled"):
        raise ReassignError(f"Cannot reassign a job with status {job.get('status')}.")

    old_subject = str(job["subject"])
    old_session = str(job["session"])
    new_subject = normalize_subject_id(new_subject, project.bids_dir)
    subject_dir = Path(project.bids_dir) / new_subject
    new_session = normalize_session_id(new_session or old_session, subject_dir)
    try:
        validate_ingest_target(project, new_subject, new_session)
    except IngestValidationError as exc:
        raise ReassignError(str(exc)) from exc
    if new_subject == old_subject and new_session == old_session:
        return {"changed": False, "reason": "Subject/session unchanged."}

    with file_lock(job_dir / "reassign.lock"):
        payload = json.load(open(job_paths(job_dir)["series_json"], "r", encoding="utf-8"))
        series = payload.get("series", [])
        changes = []
        for entry in series:
            mapping = entry.get("mapping", {})
            before = mapping.get("target_path", "")
            _prefix_replace(mapping, old_subject, old_session, new_subject, new_session)
            if mapping.get("target_path") != before:
                changes.append(before + " -> " + mapping["target_path"])
        if not dry_run:
            atomic_write_json(job_paths(job_dir)["series_json"], payload, mode=0o600)
            update_job(job_dir, subject=new_subject, session=new_session)
            if job.get("status") in ("failed", "cancelled") and (job_dir / "series.json").exists():
                update_job(job_dir, status="review_ready", error="")
            # Old T1 identity is no longer valid for the new subject. Block a
            # fresh check and recompute cross-session references for that subject.
            reset_identity_for_assignment(
                project,
                job_dir,
                new_subject,
                new_session,
                "Job reassigned; administrator or authorized identity reviewer review is required before commit.",
            )
            checks = _refresh_data_checks(project, job_dir, new_subject)
            status = checks.get("status", "unknown")
        else:
            status = "not checked (dry run)"

    record = {
        "changed": True,
        "old_subject": old_subject,
        "old_session": old_session,
        "new_subject": new_subject,
        "new_session": new_session,
        "changes": changes,
        "data_check_status": status,
        "dry_run": dry_run,
        "actor": actor,
    }
    if not dry_run:
        _audit_subject_action(
            project,
            {
                **record,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "action": "pending_job_reassign",
                "job_id": job_dir.name,
            },
        )
    return record

# ---------------------------------------------------------------------------
# Committed-subject migration
# ---------------------------------------------------------------------------


def _participants_path(project: Project) -> Path:
    return Path(project.bids_dir) / "participants.tsv"


def _qc_path(project: Project) -> Path:
    return Path(project.bids_dir).parent / "derivatives" / "qc" / "qc_status.json"


def plan_subject_migration(project: Project, from_sub: str, to_sub: str) -> Dict[str, Any]:
    """Build a dry-run plan for renaming a committed BIDS subject."""

    from_sub = "sub-" + validate_label(
        from_sub[4:] if from_sub.startswith("sub-") else from_sub, "subject"
    )
    to_sub = "sub-" + validate_label(
        to_sub[4:] if to_sub.startswith("sub-") else to_sub, "subject"
    )
    if from_sub == to_sub:
        raise ReassignError("Source and target subject IDs are identical.")
    src = Path(project.bids_dir) / from_sub
    dst = Path(project.bids_dir) / to_sub
    if not src.exists():
        raise ReassignError(f"Source BIDS subject does not exist: {src}")
    if dst.exists():
        raise ReassignError(
            f"Target subject already exists: {dst}. Merging is not supported."
        )

    file_plan = []
    for source in sorted(src.rglob("*")):
        if not source.is_file():
            continue
        rel = source.relative_to(src)
        target_name = source.name.replace(from_sub, to_sub)
        target = dst / rel.parent / target_name
        if target.exists():
            raise ReassignError(f"Target file already exists: {target}")
        file_plan.append(
            {"source": str(source), "relative": str(rel), "target": str(target)}
        )

    participants_path = _participants_path(project)
    participant_plan = {"path": str(participants_path), "from": from_sub, "to": to_sub}
    if participants_path.exists():
        with open(participants_path, "r", encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle, delimiter="\t"))
        if rows:
            header, data = rows[0], rows[1:]
            idx = header.index("participant_id") if "participant_id" in header else -1
            if idx >= 0:
                ids = [row[idx] for row in data if len(row) > idx]
                if to_sub in ids:
                    raise ReassignError(
                        f"{to_sub} already exists in participants.tsv."
                    )
                participant_plan["present"] = from_sub in ids
            else:
                participant_plan["present"] = False
    else:
        participant_plan["present"] = False

    qc_plan = {"path": str(_qc_path(project)), "keys": []}
    qc_path = _qc_path(project)
    if qc_path.exists():
        qc_db = json.load(open(qc_path, "r", encoding="utf-8"))
        for key in list(qc_db):
            if key.startswith(from_sub + "_"):
                new_key = to_sub + key[len(from_sub):]
                if new_key in qc_db:
                    raise ReassignError(f"Target QC key already exists: {new_key}")
                qc_plan["keys"].append({"from": key, "to": new_key})

    identity_src = Path(project.identity_dir) / f"{from_sub}.json"
    identity_dst = Path(project.identity_dir) / f"{to_sub}.json"
    if identity_dst.exists():
        raise ReassignError(f"Target identity registry already exists: {identity_dst}")

    derivatives = []
    derivatives_root = Path(project.root) / "derivatives"
    if derivatives_root.exists():
        for path in derivatives_root.rglob("*"):
            if path.is_file() and from_sub in path.name:
                derivatives.append(str(path))

    return {
        "from_sub": from_sub,
        "to_sub": to_sub,
        "source": str(src),
        "target": str(dst),
        "files": file_plan,
        "participants": participant_plan,
        "qc": qc_plan,
        "identity": {
            "from": str(identity_src) if identity_src.exists() else "",
            "to": str(identity_dst),
        },
        "derivatives": derivatives,
    }


def apply_subject_migration(
    project: Project, from_sub: str, to_sub: str, actor: str
) -> Dict[str, Any]:
    """Apply a committed-subject rename with backups and rollback."""

    plan = plan_subject_migration(project, from_sub, to_sub)
    from_sub = plan["from_sub"]
    to_sub = plan["to_sub"]
    src = Path(plan["source"])
    dst = Path(plan["target"])
    if plan["derivatives"]:
        raise ReassignError(
            "Derivative files still reference the old subject ID. "
            "Move/rename or re-run preprocessing before migrating raw BIDS."
        )
    lock_path = Path(project.ingest_dir) / "locks" / "migrate_subject.lock"
    with file_lock(lock_path):
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = Path(project.backup_dir) / f"migrate_{timestamp}"
        backup_dir.mkdir(parents=True, exist_ok=False)
        backup_bids = backup_dir / "bids" / from_sub
        shutil.copytree(src, backup_bids)
        participants_path = _participants_path(project)
        qc_path = _qc_path(project)
        if participants_path.exists():
            shutil.copy2(participants_path, backup_dir / "participants.tsv")
        if qc_path.exists():
            shutil.copy2(qc_path, backup_dir / "qc_status.json")
        identity_from = Path(plan["identity"]["from"]) if plan["identity"]["from"] else None
        if identity_from and identity_from.exists():
            shutil.copy2(identity_from, backup_dir / "identity.json")

        try:
            src.rename(dst)
            for item in plan["files"]:
                old_path = dst / item["relative"]
                new_path = Path(item["target"])
                new_path.parent.mkdir(parents=True, exist_ok=True)
                if old_path != new_path:
                    os.replace(old_path, new_path)
                if new_path.suffix == ".json":
                    text = new_path.read_text(encoding="utf-8")
                    if from_sub in text:
                        new_path.write_text(
                            text.replace(from_sub, to_sub), encoding="utf-8"
                        )

            participants = plan["participants"]
            if participants.get("present"):
                with open(participants_path, "r", encoding="utf-8", newline="") as handle:
                    rows = list(csv.reader(handle, delimiter="\t"))
                header, data = rows[0], rows[1:]
                idx = header.index("participant_id")
                for row in data:
                    if len(row) > idx and row[idx] == from_sub:
                        row[idx] = to_sub
                fd, tmp_name = __import__("tempfile").mkstemp(
                    prefix=".participants.", dir=str(participants_path.parent)
                )
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                    writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
                    writer.writerow(header)
                    writer.writerows(data)
                os.replace(tmp_name, participants_path)

            if plan["qc"]["keys"]:
                qc_db = json.load(open(qc_path, "r", encoding="utf-8"))
                for item in plan["qc"]["keys"]:
                    qc_db[item["to"]] = qc_db.pop(item["from"])
                atomic_write_json(qc_path, qc_db, mode=0o664)

            if identity_from and identity_from.exists():
                identity_from.replace(Path(plan["identity"]["to"]))
        except BaseException:
            if dst.exists():
                shutil.rmtree(dst, ignore_errors=True)
            if src.exists():
                shutil.rmtree(src, ignore_errors=True)
            shutil.copytree(backup_bids, src)
            if (backup_dir / "participants.tsv").exists():
                shutil.copy2(backup_dir / "participants.tsv", participants_path)
            if (backup_dir / "qc_status.json").exists():
                shutil.copy2(backup_dir / "qc_status.json", qc_path)
            raise

        manifest = {
            "from_sub": from_sub,
            "to_sub": to_sub,
            "actor": actor,
            "timestamp": timestamp,
            "backup": str(backup_dir),
            "files": len(plan["files"]),
            "qc_keys": len(plan["qc"]["keys"]),
            "derivatives_untouched": plan["derivatives"],
        }
        migration_dir = Path(project.ingest_dir) / "migrations"
        migration_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(migration_dir / f"{timestamp}.json", manifest, mode=0o600)
        return manifest
