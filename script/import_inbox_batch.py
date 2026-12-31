#!/usr/bin/env python3
"""Import new sub-*/ses-* folders from a project DICOM inbox as ingest jobs.

Dry run:
    python script/import_inbox_batch.py --project loneliness

Queue jobs:
    python script/import_inbox_batch.py --project loneliness --apply --max-workers 2

The importer never writes to BIDS. It only creates review-ready jobs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.ingest_jobs import (  # noqa: E402
    cancel_job,
    create_job,
    load_job,
    stage_inbox_item,
    start_worker,
)
from utils.ingest_validation import (  # noqa: E402
    IngestValidationError,
    validate_upload_target,
)
from utils.projects import get_project  # noqa: E402

try:
    import pydicom
except ImportError:  # pragma: no cover
    pydicom = None


ACTIVE_STATUSES = {
    "created", "queued", "extracting", "mapping", "review_ready", "committed"
}
TERMINAL_STATUSES = {"review_ready", "committed", "failed", "cancelled"}


def _first_patient_id(folder: Path) -> str:
    if pydicom is None:
        return ""
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        try:
            ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
            value = getattr(ds, "PatientID", "")
            if value:
                return str(value).strip()
        except Exception:
            continue
    return ""


def _digits(value: str) -> str:
    return re.sub(r"\D", "", str(value)).lstrip("0")


def _job_has_staged_dicoms(job_dir: Path) -> bool:
    dicoms = Path(job_dir) / "dicoms"
    if not dicoms.exists():
        return False
    return any(path.is_file() for path in dicoms.rglob("*"))


def scan(project, allow_identity_mismatch: bool = False):
    bids = Path(project.bids_dir)
    inbox = Path(project.dicom_dir)
    jobs_root = Path(project.ingest_dir) / "jobs"
    job_map = {}
    if jobs_root.exists():
        for jp in jobs_root.glob("*/job.json"):
            try:
                job = json.load(open(jp, "r", encoding="utf-8"))
            except Exception:
                continue
            job["_job_dir"] = str(jp.parent)
            job_map.setdefault((job.get("subject"), job.get("session")), []).append(job)

    rows = []
    for subject_dir in sorted(inbox.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        for session_dir in sorted(subject_dir.glob("ses-*")):
            if not session_dir.is_dir():
                continue
            files = [p for p in session_dir.rglob("*") if p.is_file()]
            if not files:
                continue
            in_bids = (bids / subject_dir.name / session_dir.name).exists()
            existing = job_map.get((subject_dir.name, session_dir.name), [])
            live = []
            dead = []
            for job in existing:
                if job.get("status") in ("failed", "cancelled") and not _job_has_staged_dicoms(
                    Path(job["_job_dir"])
                ):
                    dead.append(job)
                else:
                    live.append(job)
            patient_id = _first_patient_id(session_dir)
            subject_digits = _digits(subject_dir.name)
            patient_digits = _digits(patient_id)
            id_match = (
                None
                if not patient_digits or not subject_digits
                else patient_digits == subject_digits
            )
            reason = ""
            eligible = True
            if in_bids:
                eligible, reason = False, "already in BIDS"
            elif live:
                eligible, reason = False, "job already exists: " + ", ".join(
                    j.get("job_id", "") + " (" + j.get("status", "") + ")" for j in live
                )
            elif dead:
                reason = (
                    f"replaces {len(dead)} dead job(s) with no staged DICOMs: "
                    + ", ".join(f"{j.get('job_id')} ({j.get('status')})" for j in dead)
                )
            if eligible:
                try:
                    validate_upload_target(
                        project, subject_dir.name, session_dir.name
                    )
                except IngestValidationError as exc:
                    eligible, reason = False, str(exc)
            if eligible and id_match is False:
                mismatch = f"PatientID {patient_id!r} does not match {subject_dir.name}"
                if allow_identity_mismatch:
                    reason = (reason + "; " if reason else "") + mismatch + (
                        " (queued; commit requires admin override)"
                    )
                else:
                    eligible, reason = False, mismatch
            rows.append(
                {
                    "subject": subject_dir.name,
                    "session": session_dir.name,
                    "path": str(session_dir),
                    "files": len(files),
                    "patient_id": patient_id,
                    "eligible": eligible,
                    "reason": reason,
                }
            )
    return rows


def queue_rows(project, rows):
    """Stage independent rows without leaving active orphan jobs on failure."""

    queued = []
    failures = []
    for row in rows:
        job_dir = None
        try:
            job_dir = create_job(
                project,
                row["subject"],
                row["session"],
                "inbox-batch",
                "inbox-batch",
            )
            stage_inbox_item(Path(row["path"]), job_dir)
        except Exception as exc:
            if job_dir is not None:
                try:
                    cancel_job(job_dir)
                except Exception as cleanup_exc:
                    exc = f"{exc}; cancellation also failed: {cleanup_exc}"
            failures.append((row, str(exc)))
            continue
        queued.append((row, job_dir))
    return queued, failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--max-workers", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--include-identity-mismatch",
        action="store_true",
        help=(
            "Also queue sessions whose DICOM PatientID disagrees with the folder "
            "subject. The job still fails the DICOM check, so commit stays blocked "
            "until an administrator or authorized identity reviewer override."
        ),
    )
    args = parser.parse_args()

    project = get_project(args.project)
    rows = scan(project, allow_identity_mismatch=args.include_identity_mismatch)
    eligible = [row for row in rows if row["eligible"]]
    print(f"Inbox: {project.dicom_dir}")
    print(f"Groups found: {len(rows)}; eligible new groups: {len(eligible)}")
    for row in rows:
        mark = "QUEUE" if row["eligible"] else "skip "
        print(
            f"  {mark} {row['subject']}/{row['session']}: "
            f"{row['files']} files, PatientID={row['patient_id']!r} "
            f"{row['reason']}"
        )
    if not args.apply:
        print("\nDry run only. Add --apply to create and start jobs.")
        return 0
    if args.limit:
        eligible = eligible[: args.limit]

    queued, failures = queue_rows(project, eligible)
    active = []
    for row, job_dir in queued:
        print(f"staged {row['subject']}/{row['session']} -> {job_dir.name}")
    for row, error in failures:
        print(f"FAILED {row['subject']}/{row['session']}: {error}")

    while queued or active:
        while queued and len(active) < max(1, args.max_workers):
            row, job_dir = queued.pop(0)
            start_worker(job_dir)
            active.append((row, job_dir))
            print(f"started {row['subject']}/{row['session']} ({job_dir.name})")
        time.sleep(5)
        still_active = []
        for row, job_dir in active:
            job = load_job(job_dir)
            status = job.get("status", "")
            if status in TERMINAL_STATUSES:
                print(f"finished {row['subject']}/{row['session']}: {status}")
            else:
                still_active.append((row, job_dir))
        active = still_active
    print("All queued inbox jobs have finished conversion.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
