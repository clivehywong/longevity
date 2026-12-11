"""Transactional, collision-safe commit of reviewed ingest jobs into BIDS."""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .bids_mapping import prepare_sidecar
from .identity_cases import (
    assert_identity_gate,
    record_identity_overrides,
    validate_review_note,
)
from .ingest_jobs import list_jobs, load_job
from .ingest_validation import IngestValidationError, validate_ingest_target
from .identity_history import (
    history_path,
    record_committed_identity,
    series_identity_facts,
)
from .paths import (
    atomic_write_json,
    ensure_within,
    file_lock,
    read_json,
    sha256_file,
    validate_label,
)
from .qc_database import load_qc_database, save_qc_database, set_qc_status
from .review_navigation import newer_active_attempts
from .session_attempts import SessionAttemptError, load_attempt_for_session
from .session_keys import SessionKey
from .t1_identity import save_identity_registry


class CommitError(RuntimeError):
    """Raised when a commit cannot be completed safely."""


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def _qc_run_value(mapping: Dict[str, Any]) -> str:
    suffix = mapping.get("suffix", "")
    if suffix == "bold":
        return str(mapping.get("task") or "rest")
    if suffix in ("dwi", "T1w"):
        run = str((mapping.get("entities") or {}).get("run") or "acquisition")
        return run if run.startswith("run-") else f"run-{run}"
    return "acquisition"


def _relative_intended_for(subject: str, session: str, mapping: Dict[str, Any]) -> str:
    target_path = mapping.get("target_path", "")
    path = Path(target_path)
    # target_path is sub-XXX/ses-YY/<modality>/<filename> and is stored
    # without the NIfTI extension for display.
    name = path.name if path.name.endswith(".nii.gz") else path.name + ".nii.gz"
    return str(Path(session) / path.parent.name / name)


def _build_stage(
    job_dir: Path,
    bids_dir: Path,
    subject: str,
    session: str,
    series: List[Dict[str, Any]],
    allow_replace: bool,
    backup_dir: Path,
) -> Tuple[Path, List[Dict[str, Any]], List[Path]]:
    """Stage all files and return (stage_dir, file_plan, existing_backups)."""

    stage_dir = Path(job_dir) / "commit" / f"stage-{_timestamp()}"
    if stage_dir.exists():
        raise CommitError(f"Stage directory already exists: {stage_dir}")
    stage_dir.mkdir(parents=True, exist_ok=False)

    included = [
        item
        for item in series
        if item.get("mapping", {}).get("action") in ("include", "flag_fail")
    ]
    intended_targets = [
        item
        for item in included
        if item["mapping"].get("suffix") in ("bold", "dwi")
    ]

    plan: List[Dict[str, Any]] = []
    backups: List[Path] = []
    seen_targets: set[str] = set()

    for item in included:
        mapping = item["mapping"]
        primary = item.get("primary_output") or {}
        nifti = primary.get("nifti")
        if not nifti or not Path(nifti).exists():
            raise CommitError(
                f"Series {item.get('series_number')} has no converted NIfTI."
            )
        rel = Path(str(mapping.get("target_path", "")))
        if not rel.parts:
            raise CommitError("Mapping has an empty target path.")
        # A target override must stay in this subject/session and a valid
        # BIDS modality directory; otherwise an RA could write into another
        # subject's tree.
        if (
            len(rel.parts) != 4
            or rel.parts[0] != subject
            or rel.parts[1] != session
            or rel.parts[2] not in {"anat", "func", "dwi", "fmap"}
        ):
            raise CommitError(
                f"Unsafe target path for {subject}/{session}: {rel}"
            )
        # Mapping targets are stored without the NIfTI extension for display;
        # the actual BIDS file is always .nii.gz.
        if not rel.name.endswith(".nii.gz"):
            rel = rel.with_name(rel.name + ".nii.gz")
        target = ensure_within(bids_dir, Path(bids_dir) / rel)
        if str(target) in seen_targets:
            raise CommitError(f"Duplicate target in commit plan: {target}")
        seen_targets.add(str(target))

        json_source = Path(primary.get("json") or "")
        bval_source = Path(primary.get("bval") or "") if primary.get("bval") else None
        bvec_source = Path(primary.get("bvec") or "") if primary.get("bvec") else None

        target_json = target.parent / (target.name[: -len(".nii.gz")] + ".json")
        intended_for: Optional[List[str]] = None
        if mapping.get("suffix") == "epi":
            targets = [
                _relative_intended_for(subject, session, other["mapping"])
                for other in intended_targets
            ]
            # Existing longevity convention: prefer BOLD, otherwise DWI.
            bold_targets = [t for t in targets if "/func/" in t]
            intended_for = bold_targets[:1] if bold_targets else targets[:1]

        target_bval = target.parent / (target.name[: -len(".nii.gz")] + ".bval")
        target_bvec = target.parent / (target.name[: -len(".nii.gz")] + ".bvec")

        # Collision policy is checked before any BIDS write.
        for candidate in [target, target_json, target_bval, target_bvec]:
            if candidate.exists():
                if candidate == target and sha256_file(candidate) == sha256_file(Path(nifti)):
                    # Identical re-commit: skip this file set entirely.
                    break
                if not allow_replace:
                    raise CommitError(
                        f"Target already exists and will not be overwritten: {candidate}"
                    )
                backup = backup_dir / candidate.relative_to(bids_dir)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, backup)
                backups.append(candidate)
        else:
            # No collision: stage the file set.
            stage_target = stage_dir / target.relative_to(bids_dir)
            stage_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(nifti, stage_target)
            os.chmod(stage_target, 0o664)

            stage_json = stage_target.parent / target_json.name
            prepare_sidecar(
                json_source,
                stage_json,
                task=mapping.get("task"),
                intended_for=intended_for,
            )

            if bval_source and bval_source.exists():
                shutil.copy2(bval_source, stage_target.parent / target_bval.name)
                os.chmod(stage_target.parent / target_bval.name, 0o664)
            if bvec_source and bvec_source.exists():
                shutil.copy2(bvec_source, stage_target.parent / target_bvec.name)
                os.chmod(stage_target.parent / target_bvec.name, 0o664)

            plan.append(
                {
                    "source": str(nifti),
                    "target": str(target),
                    "target_rel": str(target.relative_to(bids_dir)),
                    "json": str(target_json),
                    "bval": str(target_bval) if bval_source and bval_source.exists() else "",
                    "bvec": str(target_bvec) if bvec_source and bvec_source.exists() else "",
                    "series": item,
                }
            )

    return stage_dir, plan, backups


def commit_job(
    project,
    job_dir: Path,
    subject: str,
    session: str,
    reviewer: str,
    allow_replace: bool = False,
    is_admin: bool = False,
    t1_identity: Optional[Dict[str, Any]] = None,
    allow_new_subject: bool = False,
    override_reason: str = "",
    identity_override_reason: str = "",
    session_key: Optional[SessionKey] = None,
) -> Dict[str, Any]:
    """Commit a reviewed job to BIDS without creating participants or sessions.

    ``allow_new_subject`` remains only for backwards API compatibility. New
    participants must always be registered through the Participants page first.
    """

    job_dir = Path(job_dir)
    bids_dir = Path(project.bids_dir)
    subject = f"sub-{validate_label(str(subject)[4:] if str(subject).startswith('sub-') else str(subject), 'subject')}"
    session = f"ses-{validate_label(str(session)[4:] if str(session).startswith('ses-') else str(session), 'session')}"
    try:
        job_record = load_job(job_dir)
    except Exception as exc:
        raise CommitError(f"Cannot load ingest job metadata: {exc}") from exc
    if str(job_record.get("project_id") or project.id) != project.id:
        raise CommitError("Ingest job belongs to a different project.")
    if str(job_record.get("subject")) != subject or str(job_record.get("session")) != session:
        raise CommitError("Ingest job subject/session does not match the commit target.")
    if job_record.get("status") != "review_ready":
        raise CommitError(
            f"Job {job_dir.name} is {job_record.get('status')}; "
            "only review-ready ingest attempts can be committed."
        )
    newer = newer_active_attempts(
        list_jobs(project, limit=100000), job_record
    )
    if newer:
        raise CommitError(
            f"A newer ingest attempt exists for {subject}/{session}: "
            f"{newer[0].get('job_id')}. Review that attempt first or explicitly "
            "cancel/supersede it before committing this older attempt."
        )
    try:
        validate_ingest_target(project, subject, session)
    except IngestValidationError as exc:
        raise CommitError(str(exc)) from exc
    if session_key is not None:
        if session_key.project_id != project.id:
            raise CommitError(
                f"Session project {session_key.project_id} does not match "
                f"active project {project.id}"
            )
        if session_key != SessionKey(project.id, subject, session):
            raise CommitError(
                f"Requested SessionKey {session_key} does not match the commit target"
            )
        try:
            job_dir, _ = load_attempt_for_session(
                project, session_key, job_dir.name
            )
        except SessionAttemptError as exc:
            raise CommitError(str(exc)) from exc
    series_path = job_dir / "series.json"
    if not series_path.exists():
        raise CommitError(f"Missing series.json in {job_dir}")
    with open(series_path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    series = payload.get("series", [])
    if not isinstance(series, list) or not series:
        raise CommitError("No series found in series.json.")
    for reason in (override_reason, identity_override_reason):
        if str(reason or "").strip():
            validate_review_note(reason, job_dir, series)

    identity = t1_identity
    if identity is None:
        identity_path = job_dir / "t1_identity.json"
        if identity_path.exists():
            with open(identity_path, "r", encoding="utf-8") as handle:
                identity = json.load(handle)

    if identity and identity.get("status") == "fail" and not is_admin:
        raise CommitError("T1 identity check failed; administrator override required.")
    if identity and identity.get("status") == "unavailable" and not is_admin:
        raise CommitError("T1 identity check unavailable; administrator override required.")

    data_checks_path = Path(job_dir) / "data_checks.json"
    data_checks = None
    if data_checks_path.exists():
        with open(data_checks_path, "r", encoding="utf-8") as handle:
            data_checks = json.load(handle)
        if data_checks.get("status") == "fail" and not is_admin:
            raise CommitError(
                "DICOM identity check failed; administrator override required."
            )

    unresolved = [
        item for item in series
        if item.get("mapping", {}).get("action") == "review"
    ]
    if unresolved:
        raise CommitError(
            f"{len(unresolved)} series still need review/exclusion before commit."
        )

    included_series = [
        item for item in series
        if item.get("mapping", {}).get("action") in ("include", "flag_fail")
    ]
    identity_hashes = sorted(
        {
            str(item.get("identity_hash", ""))
            for item in included_series
            if item.get("identity_hash")
        }
    )
    if len(identity_hashes) > 1:
        raise CommitError(
            "Cannot register multiple DICOM patient identities for one subject. "
            "Resolve the identity review before committing."
        )

    lock_root = Path(project.ingest_dir) / "locks"
    lock_path = lock_root / f"{subject}_identity.lock"
    with file_lock(lock_path):
        if session_key is not None:
            try:
                load_attempt_for_session(project, session_key, job_dir.name)
            except SessionAttemptError as exc:
                raise CommitError(
                    f"Attempt ownership changed before commit: {exc}"
                ) from exc
        # Re-read the mutable mapping only after the per-session lock is held.
        # The gate and the staged plan must never evaluate different series.
        with open(series_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        series = payload.get("series", [])
        if not isinstance(series, list) or not series:
            raise CommitError("No series found in series.json.")
        unresolved = [
            item for item in series
            if item.get("mapping", {}).get("action") == "review"
        ]
        if unresolved:
            raise CommitError(
                f"{len(unresolved)} series still need review/exclusion before commit."
            )
        included_series = [
            item for item in series
            if item.get("mapping", {}).get("action") in ("include", "flag_fail")
        ]
        identity_hashes = sorted(
            {
                str(item.get("identity_hash", ""))
                for item in included_series
                if item.get("identity_hash")
            }
        )
        if len(identity_hashes) > 1:
            raise CommitError(
                "Cannot register multiple DICOM patient identities for one subject. "
                "Resolve the identity review before committing."
            )
        identity_override_cases = assert_identity_gate(
            project,
            str(job_dir.name),
            actor=reviewer,
            is_admin=is_admin,
            override_reason=identity_override_reason,
        )
        backup_dir = Path(project.backup_dir) / _timestamp()
        stage_dir, plan, backups = _build_stage(
            job_dir,
            bids_dir,
            subject,
            session,
            series,
            allow_replace=allow_replace,
            backup_dir=backup_dir,
        )

        moved: List[Path] = []
        participants_changed = False
        qc_changed = False
        qc_backup: Optional[Path] = None
        manifest_path = job_dir / "manifest.json"
        registry_path = Path(project.identity_dir) / f"{subject}.json"
        history_file = history_path(project.identity_dir, subject)
        commit_id = _timestamp()
        snapshots = {}
        for source, backup_name in (
            (registry_path, "identity_registry.json"),
            (history_file, "identity_history.json"),
            (manifest_path, "manifest.json"),
        ):
            backup = backup_dir / backup_name
            snapshots[source] = backup
            if source.exists():
                backup_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, backup)
        try:
            for entry in plan:
                target = Path(entry["target"])
                stage_target = stage_dir / target.relative_to(bids_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(stage_target, target)
                except OSError:
                    shutil.move(str(stage_target), str(target))
                moved.append(target)
                for key in ("json", "bval", "bvec"):
                    aux_target = entry.get(key)
                    if not aux_target:
                        continue
                    aux_stage = stage_target.parent / Path(aux_target).name
                    if aux_stage.exists():
                        try:
                            os.replace(aux_stage, Path(aux_target))
                        except OSError:
                            shutil.move(str(aux_stage), str(aux_target))
                        moved.append(Path(aux_target))

            flagged = [
                entry for entry in plan
                if entry["series"].get("mapping", {}).get("action") == "flag_fail"
            ]
            replaced_targets = {str(path) for path in backups}
            cleared = [
                entry for entry in plan
                if str(Path(entry["target"])) in replaced_targets
                and entry["series"].get("mapping", {}).get("action") == "include"
            ]
            if flagged or cleared:
                qc_path = Path(bids_dir).parent / "derivatives" / "qc" / "qc_status.json"
                if qc_path.exists():
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    qc_backup = backup_dir / "qc_status.json"
                    shutil.copy2(qc_path, qc_backup)
                qc_db = load_qc_database(bids_dir)
                for entry in flagged:
                    mapping = entry["series"]["mapping"]
                    qc_db = set_qc_status(
                        qc_db,
                        subject,
                        session,
                        _qc_run_value(mapping),
                        str(mapping.get("suffix", "")),
                        "❌ Fail",
                        notes=str(mapping.get("reason", "") or "Marked bad during ingest review."),
                        reviewer=reviewer,
                    )
                # A replaced file should not keep an old QC Fail/Review flag.
                for entry in cleared:
                    mapping = entry["series"]["mapping"]
                    key = f"{subject}_{session}_{_qc_run_value(mapping)}_{mapping.get('suffix', '')}"
                    qc_db.pop(key, None)
                save_qc_database(bids_dir, qc_db)
                qc_changed = True

            override_case_ids = [case["case_id"] for case in identity_override_cases]
            manifest = {
                "commit_id": commit_id,
                "job_id": job_dir.name,
                "subject": subject,
                "session": session,
                "reviewer": reviewer,
                "committed_at": datetime.now(timezone.utc).isoformat(),
                "targets": [
                    {
                        "target_rel": entry["target_rel"],
                        "source_sha256": sha256_file(Path(entry["source"])),
                        "target_sha256": sha256_file(Path(entry["target"])),
                        "series_number": entry["series"].get("series_number"),
                        "description": entry["series"].get("description", ""),
                    }
                    for entry in plan
                ],
                "t1_identity": identity,
                "data_checks": data_checks,
                "participants_changed": participants_changed,
                "qc_flagged": bool(flagged),
                "backups": [str(p) for p in backups],
                "allow_replace": bool(allow_replace),
                "identity_override_cases": override_case_ids,
                "override_reason": override_reason.strip(),
                "identity_override_reason": identity_override_reason.strip(),
            }
            if not plan:
                previous_manifest = read_json(manifest_path, {}) or {}
                if previous_manifest.get("targets"):
                    manifest["targets"] = previous_manifest["targets"]
                manifest["qc_flagged"] = bool(
                    previous_manifest.get("qc_flagged", False)
                )
                manifest["identity_override_cases"] = sorted(
                    set(previous_manifest.get("identity_override_cases") or [])
                    | set(override_case_ids)
                )
                manifest["commit_id"] = str(
                    previous_manifest.get("commit_id") or commit_id
                )
                manifest["committed_at"] = str(
                    previous_manifest.get("committed_at")
                    or manifest["committed_at"]
                )
            # Empty/idempotent plans never rewrite identity state. Any real plan
            # is covered by the same rollback snapshot as BIDS and the manifest.
            if plan and identity_hashes:
                save_identity_registry(registry_path, subject, identity_hashes[0])
            if plan:
                record_committed_identity(
                    history_file,
                    subject,
                    session,
                    series_identity_facts(included_series),
                )
            atomic_write_json(manifest_path, manifest, mode=0o600)
            record_identity_overrides(
                project,
                {"job_id": job_dir.name, "subject": subject, "session": session},
                identity_override_cases,
                reviewer,
                identity_override_reason,
                commit_manifest=manifest_path,
                commit_id=manifest["commit_id"],
            )
            return manifest
        except BaseException:
            for path in reversed(moved):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            for path in backups:
                backup = backup_dir / path.relative_to(bids_dir)
                if backup.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup, path)
            if qc_backup and qc_changed:
                shutil.copy2(qc_backup, Path(bids_dir).parent / "derivatives" / "qc" / "qc_status.json")
            for source, backup in snapshots.items():
                if backup.exists():
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup, source)
                else:
                    source.unlink(missing_ok=True)
            raise
