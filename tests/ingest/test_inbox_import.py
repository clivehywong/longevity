"""Inbox batch staging failure tests."""

from __future__ import annotations

from script import import_inbox_batch
from utils.ingest_jobs import list_jobs


def test_partial_staging_failure_cancels_attempt_and_allows_retry(
    temp_project, monkeypatch
):
    for subject in ("sub-902", "sub-903"):
        folder = temp_project.dicom_dir / subject / "ses-01"
        folder.mkdir(parents=True)
        (folder / "image.dcm").write_bytes(b"original-inbox-data")

    rows = import_inbox_batch.scan(temp_project)
    assert [row["subject"] for row in rows] == ["sub-902", "sub-903"]
    original = import_inbox_batch.stage_inbox_item
    calls = 0

    def fail_second(path, job_dir):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic staging failure")
        return original(path, job_dir)

    monkeypatch.setattr(import_inbox_batch, "stage_inbox_item", fail_second)
    queued, failures = import_inbox_batch.queue_rows(temp_project, rows)
    assert [row["subject"] for row, _ in queued] == ["sub-902"]
    assert len(failures) == 1
    assert "synthetic staging failure" in failures[0][1]

    jobs = list_jobs(temp_project, limit=1000)
    by_subject = {job["subject"]: job for job in jobs}
    assert by_subject["sub-902"]["status"] == "created"
    assert by_subject["sub-903"]["status"] == "cancelled"

    retried = {
        row["subject"]: row for row in import_inbox_batch.scan(temp_project)
    }
    assert retried["sub-902"]["eligible"] is False
    assert retried["sub-903"]["eligible"] is True
    assert (
        temp_project.dicom_dir / "sub-903" / "ses-01" / "image.dcm"
    ).read_bytes() == b"original-inbox-data"
