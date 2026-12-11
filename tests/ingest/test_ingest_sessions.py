"""Read-only derived session inventory tests (Stage 1 migration).

Every test builds an isolated temporary project via the ingest ``temp_project``
fixture and never touches production data. Job attempts are written directly as
``job.json`` files so their statuses and timestamps are fully deterministic.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from utils.ingest_sessions import (
    SessionAttempt,
    SessionInventoryRecord,
    list_session_inventory,
    session_inventory_by_key,
    session_inventory_by_pair,
)
from utils.session_keys import SessionKey


def _write_job(
    project,
    job_id,
    subject,
    session,
    status,
    created_at,
    *,
    committed_at="",
    source_kind="inbox",
    error="",
):
    job_dir = Path(project.ingest_dir) / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "job_id": job_id,
        "project_id": project.id,
        "subject": subject,
        "session": session,
        "created_by": "tester",
        "created_at": created_at,
        "updated_at": created_at,
        "status": status,
        "source_kind": source_kind,
        "error": error,
    }
    if committed_at:
        job["committed_at"] = committed_at
    (job_dir / "job.json").write_text(json.dumps(job), encoding="utf-8")


def _add_bids(project, subject, session):
    path = Path(project.bids_dir) / subject / session / "anat"
    path.mkdir(parents=True)
    (path / "file.nii.gz").write_bytes(b"bids")
    return path


def _add_inbox(project, subject, session):
    path = Path(project.dicom_dir) / subject / session
    path.mkdir(parents=True)
    (path / "one.dcm").write_bytes(b"dicom")
    return path


def _add_archive(project, subject, session):
    path = Path(project.archive_dir) / subject / session / "job" / "dicoms"
    path.mkdir(parents=True)
    (path / "one.dcm").write_bytes(b"dicom")
    return path


def _add_quarantine(project, subject, session):
    path = (
        project.root
        / ".neuconn"
        / "quarantine"
        / "dicom-duplicates"
        / f"20261201T000000Z-{subject}_{session}"
        / subject
        / session
    )
    path.mkdir(parents=True)
    (path / "one.dcm").write_bytes(b"dicom")
    return path


def _only_subject(project, *subjects):
    (Path(project.bids_dir) / "participants.tsv").write_text(
        "participant_id\n" + "\n".join(subjects) + "\n", encoding="utf-8"
    )


def _write_overrides(project, *rows):
    path = Path(project.bids_dir).parent / "derivatives" / "qc" / "session_status.tsv"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "participant_id\tsession_id\tstatus\tnotes\n"
    body = "\n".join(
        "\t".join(str(cell) for cell in row) for row in rows
    )
    path.write_text(header + body + "\n", encoding="utf-8")


def _pair(inventory, subject, session):
    for record in inventory:
        if record.subject == subject and record.session == session:
            return record
    raise AssertionError(f"missing record for {subject}/{session}")


def test_missing_expected_session(temp_project):
    _only_subject(temp_project, "sub-902")
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert isinstance(record, SessionInventoryRecord)
    assert record.registered is True
    assert record.expected is True
    assert record.bids_present is False
    assert record.bids_path == ""
    assert record.reported_committed is False
    assert record.missing_bids_discrepancy is False
    assert record.sources == ()
    assert record.attempts == ()
    assert record.representative_committed is None
    assert record.representative_live is None
    assert record.representative_failed is None
    assert "session_missing" in record.issues
    assert "upload" in record.capabilities


def test_withdrawn_override_is_not_missing(temp_project):
    _only_subject(temp_project, "sub-902")
    _write_overrides(temp_project, ("sub-902", "ses-02", "withdrawn", "Withdrew"))
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-02")
    assert record.override_status == "withdrawn"
    assert record.override_notes == "Withdrew"
    assert "override_withdrawn" in record.issues
    assert "session_missing" not in record.issues
    assert "upload" not in record.capabilities
    # The other configured session is still missing.
    other = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert "session_missing" in other.issues


def test_inbox_only_session(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_inbox(temp_project, "sub-902", "ses-01")
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.sources == ("inbox",)
    assert record.inbox_files == 1
    assert record.bids_present is False
    assert "inbox_only" in record.issues
    assert "queue" in record.capabilities
    assert "upload" in record.capabilities


def test_bids_only_session(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.bids_present is True
    assert record.bids_path == str(Path(temp_project.bids_dir) / "sub-902" / "ses-01")
    assert record.reported_committed is False
    assert record.attempts == ()
    assert "bids_without_job" in record.issues


def test_job_only_pair_unregistered_unexpected(temp_project):
    _only_subject(temp_project, "sub-902")
    _write_job(temp_project, "job-0001", "sub-999", "ses-09", "failed", "2026-11-24T07:50:00")
    record = _pair(list_session_inventory(temp_project), "sub-999", "ses-09")
    assert record.registered is False
    assert record.expected is False
    assert record.bids_present is False
    assert record.sources == ()
    assert [a.job_id for a in record.attempts] == ["job-0001"]
    assert record.representative_failed is not None
    assert record.representative_failed.job_id == "job-0001"
    assert "job_failed" in record.issues
    assert "retry" in record.capabilities


def test_committed_with_newer_pending(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00", committed_at="2026-11-24T08:00:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-01", "review_ready",
        "2026-11-24T08:10:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert [a.job_id for a in record.attempts] == ["job-0002", "job-0001"]
    assert record.representative_committed.job_id == "job-0001"
    assert record.representative_live.job_id == "job-0002"
    assert record.representative_failed is None
    assert "reupload_pending" in record.issues
    assert "uncommit" in record.capabilities


def test_committed_with_newer_failed(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-01", "failed",
        "2026-11-24T08:10:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.representative_committed.job_id == "job-0001"
    assert record.representative_failed.job_id == "job-0002"
    assert record.representative_live is None
    assert "job_failed" in record.issues


def test_superseded_older_attempts_never_collapse(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-01", "failed",
        "2026-11-24T07:42:00",
    )
    _write_job(
        temp_project, "job-0003", "sub-902", "ses-01", "review_ready",
        "2026-11-24T07:40:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    # All three attempts preserved, ordered newest first.
    assert [a.job_id for a in record.attempts] == ["job-0001", "job-0002", "job-0003"]
    # Older live/failed are superseded by the committed record.
    assert record.representative_committed.job_id == "job-0001"
    assert record.representative_live is None
    assert record.representative_failed is None


def test_cancelled_attempt_preserved_but_not_representative(temp_project):
    _only_subject(temp_project, "sub-902")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "cancelled",
        "2026-11-24T07:40:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00",
    )
    _add_bids(temp_project, "sub-902", "ses-01")
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert [a.job_id for a in record.attempts] == ["job-0002", "job-0001"]
    assert record.attempts[1].status == "cancelled"
    assert record.representative_committed.job_id == "job-0002"
    assert record.representative_live is None
    assert record.representative_failed is None


def test_duplicate_committed_attempts_keep_latest_representative(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-01", "committed",
        "2026-11-24T08:50:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert len(record.attempts) == 2
    assert record.representative_committed.job_id == "job-0002"


def test_legacy_completed_status_counts_as_committed(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "completed",
        "2026-11-24T07:50:00", committed_at="2026-11-24T08:00:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.reported_committed is True
    assert record.representative_committed is not None
    assert record.representative_committed.status == "completed"


def test_committed_without_bids_discrepancy(temp_project):
    _only_subject(temp_project, "sub-902")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-01", "committed",
        "2026-11-24T07:50:00", committed_at="2026-11-24T08:00:00",
    )
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.bids_present is False
    assert record.reported_committed is True
    assert record.missing_bids_discrepancy is True
    assert "committed_without_bids" in record.issues
    assert "recover" in record.capabilities


def test_sources_kept_separate_from_bids_truth(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_archive(temp_project, "sub-902", "ses-01")
    _add_quarantine(temp_project, "sub-902", "ses-01")
    record = _pair(list_session_inventory(temp_project), "sub-902", "ses-01")
    assert record.sources == ("archive", "quarantine")
    assert record.bids_present is False
    assert "queue" not in record.capabilities
    assert "recover" not in record.capabilities


def test_deterministic_record_and_attempt_ordering(temp_project):
    _only_subject(temp_project, "sub-903", "sub-902")
    _write_job(
        temp_project, "job-0001", "sub-902", "ses-02", "failed",
        "2026-11-24T07:00:00",
    )
    _write_job(
        temp_project, "job-0002", "sub-902", "ses-02", "failed",
        "2026-11-24T09:00:00",
    )
    inventory = list_session_inventory(temp_project)
    pairs = [(r.subject, r.session) for r in inventory]
    assert pairs == sorted(pairs)
    record = _pair(inventory, "sub-902", "ses-02")
    # Attempts descend by created_at, then job_id.
    assert [a.job_id for a in record.attempts] == ["job-0002", "job-0001"]
    assert isinstance(record.attempts[0], SessionAttempt)


def test_session_inventory_by_pair_keys(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    by_key = session_inventory_by_key(temp_project)
    expected_key = SessionKey(temp_project.id, "sub-902", "ses-01")
    assert expected_key in by_key
    assert by_key[expected_key].project_id == temp_project.id
    assert by_key[expected_key].key == expected_key
    assert by_key[expected_key].bids_present is True

    by_pair = session_inventory_by_pair(temp_project)
    assert set(by_pair) >= {("sub-902", "ses-01"), ("sub-902", "ses-02")}
    assert by_pair[expected_key.pair] == by_key[expected_key]


def test_inventory_reuses_supplied_job_list_without_rereading(temp_project, monkeypatch):
    _only_subject(temp_project, "sub-902")

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("job list was read a second time")

    monkeypatch.setattr("utils.ingest_sessions.list_jobs", fail_if_reread)
    records = list_session_inventory(temp_project, jobs=[])
    assert _pair(records, "sub-902", "ses-01").attempts == ()


def test_identical_pairs_in_different_projects_have_distinct_inventory_keys(temp_project):
    _only_subject(temp_project, "sub-902")
    _add_bids(temp_project, "sub-902", "ses-01")
    longevity = session_inventory_by_key(temp_project)
    loneliness = session_inventory_by_key(replace(temp_project, id="loneliness"))
    assert set(longevity).isdisjoint(loneliness)
    key = SessionKey("loneliness", "sub-902", "ses-01")
    assert loneliness[key].project_id == "loneliness"
    assert loneliness[key].pair == ("sub-902", "ses-01")


def test_review_queues_use_bids_truth_and_keep_bids_only_pairs(temp_project):
    from utils.review_navigation import review_queue_keys, review_queue_pairs

    _only_subject(temp_project, "sub-902", "sub-903", "sub-961", "sub-962")
    _add_bids(temp_project, "sub-902", "ses-01")
    _write_job(
        temp_project, "job-committed", "sub-903", "ses-02", "committed",
        "2026-11-24T07:50:00",
    )
    _write_job(
        temp_project, "job-pending", "sub-961", "ses-01", "review_ready",
        "2026-11-24T08:50:00",
    )
    _write_job(
        temp_project, "job-failed", "sub-962", "ses-02", "failed",
        "2026-11-24T09:50:00",
    )
    records = list_session_inventory(temp_project)
    keyed = review_queue_keys(records)
    assert keyed["Committed"] == [
        SessionKey(temp_project.id, "sub-902", "ses-01")
    ]
    queues = review_queue_pairs(records)
    assert queues["Committed"] == [("sub-902", "ses-01")]
    assert queues["Needs review"] == [("sub-961", "ses-01")]
    assert queues["Failed"] == [("sub-962", "ses-02")]
    assert ("sub-903", "ses-02") in queues["All"]
    assert ("sub-903", "ses-02") not in queues["Committed"]
