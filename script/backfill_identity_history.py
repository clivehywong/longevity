#!/usr/bin/env python3
"""Backfill hashed per-session identity history from staged ingest DICOMs.

Dry run:
    python script/backfill_identity_history.py --project loneliness

Write identity history and pending-job comparisons:
    python script/backfill_identity_history.py --project loneliness --apply

No BIDS files are modified. PatientName is saved in protected identity/job
metadata for authorized RA verification, but is never printed. Raw PatientID
and birth dates are not saved.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

import pydicom  # noqa: E402

from utils.dicom_ingest import _identity_hash  # noqa: E402
from utils.identity_history import (  # noqa: E402
    compare_with_history,
    hash_birth_date,
    hash_patient_name,
    history_path,
    load_identity_history,
    record_committed_identity,
    series_identity_facts,
)
from utils.ingest_jobs import list_jobs  # noqa: E402
from utils.paths import atomic_write_json  # noqa: E402
from utils.projects import get_project  # noqa: E402


def _job_facts(job_dir: Path, apply: bool = False, project=None) -> dict:
    payload = {}
    series_path = job_dir / "series.json"
    if series_path.exists():
        payload = json.load(open(series_path, "r", encoding="utf-8"))
    series = payload.get("series") or []
    included = [
        entry
        for entry in series
        if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
    ]
    facts = series_identity_facts(included)
    included_dirs = {
        Path(
            str(
                (entry.get("primary_output") or entry.get("mapping", {}).get("primary_output") or {}).get("nifti", "")
            )
        ).parent.name
        for entry in included
    }
    series_names = {}

    dicom_root = job_dir / "dicoms"
    has_staged = dicom_root.exists() and any(
        path.is_file() for path in dicom_root.rglob("*")
    )
    if project is not None and not has_staged:
        job = next(
            (item for item in list_jobs(project, limit=100000)
             if str(item.get("job_id")) == job_dir.name),
            None,
        )
        if job:
            archive_root = (
                Path(project.archive_dir)
                / str(job.get("subject"))
                / str(job.get("session"))
                / job_dir.name
                / "dicoms"
            )
            if archive_root.exists():
                dicom_root = archive_root
    if dicom_root.exists():
        for series_dir in sorted(dicom_root.glob("series-*")):
            if not series_dir.is_dir() or series_dir.name not in included_dirs:
                continue
            for path in sorted(series_dir.iterdir()):
                if not path.is_file():
                    continue
                try:
                    ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
                except Exception:
                    continue
                patient_name = str(getattr(ds, "PatientName", "") or "")
                series_names[series_dir.name] = patient_name
                values = {
                    "identity_hash": _identity_hash(
                        {
                            "PatientID": getattr(ds, "PatientID", ""),
                            "PatientName": patient_name,
                            "PatientBirthDate": getattr(ds, "PatientBirthDate", ""),
                        }
                    ),
                    "patient_name_hash": hash_patient_name(patient_name),
                    "birth_date_hash": hash_birth_date(
                        getattr(ds, "PatientBirthDate", "")
                    ),
                    "identity_hash_version": "2",
                    "patient_name": patient_name,
                }
                for key, value in values.items():
                    if value and value not in facts.setdefault(key, []):
                        facts[key].append(value)
                break
    if apply and series_names:
        for entry in series:
            primary = entry.get("primary_output") or entry.get("mapping", {}).get(
                "primary_output"
            ) or {}
            series_name = Path(str(primary.get("nifti", ""))).parent.name
            if series_name in series_names:
                entry["patient_name"] = series_names[series_name]
        atomic_write_json(series_path, payload, mode=0o600)
    return {key: sorted(values) for key, values in facts.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    project = get_project(args.project)
    jobs = list_jobs(project, limit=100000)
    facts_by_job = {}
    committed_count = 0
    pending_count = 0
    for job in jobs:
        if job.get("status") not in ("committed", "completed", "review_ready"):
            continue
        job_dir = Path(job["_job_dir"])
        if not (job_dir / "series.json").exists():
            continue
        facts = _job_facts(job_dir, apply=False, project=project)
        if not any(facts.values()):
            continue
        facts_by_job[job["job_id"]] = facts
        subject = str(job["subject"])
        session = str(job["session"])
        if job.get("status") in ("committed", "completed"):
            committed_count += 1
        else:
            pending_count += 1

    committed_pairs = {}
    for job in jobs:
        if job.get("status") not in ("committed", "completed") or job.get("job_id") not in facts_by_job:
            continue
        manifest_path = Path(job["_job_dir"]) / "manifest.json"
        if manifest_path.exists():
            try:
                targets = json.loads(manifest_path.read_text(encoding="utf-8")).get("targets") or []
            except Exception:
                targets = []
            if not targets:
                # An empty/idempotent or zero-target commit cannot supersede the
                # identity of the attempt that actually wrote BIDS files.
                continue
        pair = (str(job["subject"]), str(job["session"]))
        committed_pairs.setdefault(pair, []).append(job)
    divergent = []
    for pair, candidates in committed_pairs.items():
        identities = {
            str(facts_by_job[job["job_id"]].get("identity_hash") or "")
            for job in candidates
            if facts_by_job[job["job_id"]].get("identity_hash")
        }
        if len(identities) > 1:
            divergent.append(pair)
    if divergent and args.apply:
        raise ValueError(
            "Committed jobs for the same session have divergent identities; "
            "manual reconciliation is required before backfill."
        )

    if args.apply:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_root = Path(project.backup_dir) / f"identity_backfill_{timestamp}"
        for path in Path(project.identity_dir).glob("*_sessions.json"):
            backup_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup_root / path.name)
        for (subject, session), candidates in committed_pairs.items():
            latest = max(
                candidates,
                key=lambda job: str(
                    job.get("committed_at") or job.get("created_at") or job.get("job_id", "")
                ),
            )
            facts = facts_by_job[latest["job_id"]]
            path = history_path(project.identity_dir, subject)
            history = load_identity_history(path)
            existing = history.get("sessions", {}).get(session, {})
            merged = {
                key: sorted(facts.get(key) or existing.get(key) or [])
                for key in (
                    "identity_hash",
                    "patient_name_hash",
                    "birth_date_hash",
                    "identity_hash_version",
                    "patient_name",
                )
            }
            record_committed_identity(path, subject, session, merged)
        # Enrich job metadata only after all committed-history validation passed.
        for job in jobs:
            if job.get("job_id") in facts_by_job:
                _job_facts(Path(job["_job_dir"]), apply=True, project=project)
        print(f"Identity-history backup: {backup_root}")
    if divergent:
        print(f"Divergent committed sessions requiring manual review: {len(divergent)}")

    comparison_count = 0
    for job in jobs:
        if job.get("status") != "review_ready" or job.get("job_id") not in facts_by_job:
            continue
        subject = str(job["subject"])
        comparison = compare_with_history(
            facts_by_job[job["job_id"]],
            load_identity_history(history_path(project.identity_dir, subject)),
            str(job["session"]),
        )
        comparison_count += len(comparison.get("issues") or [])
        if args.apply:
            atomic_write_json(
                Path(job["_job_dir"]) / "identity_comparison.json",
                comparison,
                mode=0o600,
            )

    mode = "applied" if args.apply else "dry run"
    print(f"{mode}: {committed_count} committed jobs and {pending_count} pending jobs read")
    print(f"identity comparisons would produce {comparison_count} issue(s)")
    if not args.apply:
        print("No files were changed. Add --apply to write hashed identity history.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
