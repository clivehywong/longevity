"""Project-scoped ingest attempt guard tests."""

from __future__ import annotations

import pytest

from utils.ingest_jobs import create_job, update_job
from utils.session_attempts import SessionAttemptError, load_attempt_for_session
from utils.session_keys import SessionKey


def test_load_attempt_for_session_validates_ownership(temp_project):
    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    key = SessionKey(temp_project.id, "sub-902", "ses-01")
    loaded_dir, job = load_attempt_for_session(temp_project, key, job_dir.name)
    assert loaded_dir == job_dir
    assert job["project_id"] == temp_project.id

    with pytest.raises(SessionAttemptError, match="does not belong"):
        load_attempt_for_session(
            temp_project,
            SessionKey(temp_project.id, "sub-903", "ses-01"),
            job_dir.name,
        )
    with pytest.raises(SessionAttemptError, match="active project"):
        load_attempt_for_session(
            temp_project,
            SessionKey("loneliness", "sub-902", "ses-01"),
            job_dir.name,
        )

    update_job(job_dir, project_id="loneliness")
    with pytest.raises(SessionAttemptError, match="does not belong"):
        load_attempt_for_session(temp_project, key, job_dir.name)


def test_load_attempt_for_session_checks_status(temp_project):
    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    key = SessionKey(temp_project.id, "sub-902", "ses-01")
    with pytest.raises(SessionAttemptError, match="not one of"):
        load_attempt_for_session(
            temp_project, key, job_dir.name, expected_statuses={"committed"}
        )
