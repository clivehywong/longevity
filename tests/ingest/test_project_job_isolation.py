"""Project-store isolation for corrupt or legacy job metadata."""

from __future__ import annotations

import json

from utils.bids_history import committed_bids_history
from utils.ingest_jobs import create_job, list_jobs, update_job
from utils.ingest_sessions import list_session_inventory
from utils.ingest_summary import build_ingest_summary


def test_foreign_project_job_is_excluded_from_all_read_models(temp_project):
    bids_session = temp_project.bids_dir / "sub-902" / "ses-01"
    bids_session.mkdir(parents=True)
    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job_dir, project_id="loneliness", status="review_ready")

    assert list_jobs(temp_project, limit=1000) == []
    record = next(
        record for record in list_session_inventory(temp_project)
        if record.subject == "sub-902" and record.session == "ses-01"
    )
    assert record.project_id == temp_project.id
    assert record.attempts == ()

    history_row = next(
        row for row in committed_bids_history(temp_project)
        if row["Subject"] == "sub-902" and row["Session"] == "ses-01"
    )
    assert history_row["Ingest job"] == "No ingest job"

    summary = build_ingest_summary(temp_project)
    assert all(issue.get("job_id") != job_dir.name for issue in summary["issues"])
    coverage = next(
        row for row in summary["coverage"]
        if row["subject"] == "sub-902" and row["session"] == "ses-01"
    )
    assert coverage["status"] == "committed"


def test_job_without_project_id_remains_legacy_visible(temp_project):
    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    path = job_dir / "job.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("project_id")
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert [job["job_id"] for job in list_jobs(temp_project, limit=1000)] == [
        job_dir.name
    ]
