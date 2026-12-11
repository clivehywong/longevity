"""Tests for the chunked uploader service and signed tokens."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from neuconn_app import uploader_server
from utils.auth import create_user
from utils.projects import auth_settings
from utils.uploader_auth import create_token, secret_path, verify_token


def _user(temp_project):
    auth = auth_settings()
    create_user(auth, "ra1", "test-password-123", role="ra", projects=["longevity"])
    return auth


def test_token_roundtrip_and_tamper(temp_project):
    token = create_token(temp_project, "ra1", "sub-902", "ses-01")
    payload = verify_token(temp_project, token)
    assert payload["u"] == "ra1"
    assert payload["s"] == "sub-902"
    assert payload["e"] == "ses-01"
    with pytest.raises(ValueError):
        verify_token(temp_project, token + "x")


def test_legacy_secret_whitespace_is_not_stripped(temp_project):
    path = secret_path(temp_project)
    path.write_bytes(b"raw-secret-with-space \n")
    token = create_token(temp_project, "ra1", "sub-902", "ses-01")
    assert verify_token(temp_project, token)["u"] == "ra1"


def test_batch_init_creates_one_job_per_subject_session(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", batch=True)
    payload = uploader_server.handle_init(
        {
            "token": token,
            "files": [
                {"id": "f000001", "path": "sub-961/ses-01/a.dcm", "size": 4},
                {"id": "f000002", "path": "sub-962 dicom/ses-01/b.dcm", "size": 4},
                {"id": "f000003", "path": "sub-961/ses-01/.DS_Store", "size": 4},
                {"id": "f000004", "path": "__MACOSX/._b.dcm", "size": 4},
            ],
        }
    )
    assert payload["group_count"] == 2
    subjects = {(job["subject"], job["session"]) for job in payload["jobs"]}
    assert subjects == {("sub-961", "ses-01"), ("sub-962", "ses-01")}

    upload_id = payload["upload_id"]
    for file_id, body in (("f000001", b"1234"), ("f000002", b"5678")):
        uploader_server.handle_chunk(token, upload_id, file_id, 0, body)

    started = []
    original = uploader_server.start_worker
    uploader_server.start_worker = lambda job_dir: started.append(job_dir)
    try:
        result = uploader_server.handle_finish({"upload_id": upload_id, "token": token})
    finally:
        uploader_server.start_worker = original
    assert len(result["jobs"]) == 2
    assert len(started) == 2

    repeated = uploader_server.handle_finish({"upload_id": upload_id, "token": token})
    assert {job["job_id"] for job in repeated["jobs"]} == {
        job["job_id"] for job in result["jobs"]
    }
    assert len(started) == 2  # A finish retry never starts duplicate workers.


def test_finish_retry_after_partial_failure_does_not_duplicate_workers(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", batch=True)
    payload = uploader_server.handle_init(
        {
            "token": token,
            "files": [
                {"id": "f000001", "path": "sub-961/ses-01/a.dcm", "size": 4},
                {"id": "f000002", "path": "sub-962/ses-01/b.dcm", "size": 4},
            ],
        }
    )
    upload_id = payload["upload_id"]
    for file_id, body in (("f000001", b"1234"), ("f000002", b"5678")):
        uploader_server.handle_chunk(token, upload_id, file_id, 0, body)

    started = []
    original = uploader_server.start_worker

    def fail_second(job_dir):
        started.append(Path(job_dir).name)
        if len(started) == 2:
            raise RuntimeError("synthetic second worker failure")

    uploader_server.start_worker = fail_second
    try:
        with pytest.raises(RuntimeError, match="second worker failure"):
            uploader_server.handle_finish({"upload_id": upload_id, "token": token})
        uploader_server.start_worker = original
        result = uploader_server.handle_finish({"upload_id": upload_id, "token": token})
    finally:
        uploader_server.start_worker = original

    assert len(result["jobs"]) == 2
    assert started.count(payload["jobs"][0]["job_id"]) == 1
    assert started.count(payload["jobs"][1]["job_id"]) == 1
    manifest = uploader_server._load_manifest(temp_project, upload_id)
    assert manifest["status"] == "worker_started"


def test_single_init_and_unauthorised_user(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", "sub-902", "ses-01")
    result = uploader_server.handle_init(
        {
            "token": token,
            "files": [{"id": "f000001", "path": "a.dcm", "size": 3}],
        }
    )
    assert result["group_count"] == 1
    assert result["jobs"][0]["subject"] == "sub-902"

    # A valid signature for a user no longer assigned to the project is denied.
    auth = auth_settings()
    create_user(auth, "ra2", "test-password-123", role="ra", projects=[])
    token2 = create_token(temp_project, "ra2", "sub-903", "ses-01")
    with pytest.raises(PermissionError):
        uploader_server.handle_init(
            {
                "token": token2,
                "files": [{"id": "f000001", "path": "a.dcm", "size": 3}],
            }
        )


def test_batch_rejects_unregistered_target_before_creating_any_jobs(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", batch=True)
    with pytest.raises(ValueError, match="not registered"):
        uploader_server.handle_init(
            {
                "token": token,
                "files": [
                    {"id": "f000001", "path": "sub-902/ses-01/a.dcm", "size": 4},
                    {"id": "f000002", "path": "sub-999/ses-01/b.dcm", "size": 4},
                ],
            }
        )
    from utils.ingest_jobs import list_jobs

    assert list_jobs(temp_project, limit=1000) == []


def test_single_upload_rejects_undefined_session(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", "sub-902", "ses-03")
    with pytest.raises(ValueError, match="not configured"):
        uploader_server.handle_init(
            {
                "token": token,
                "files": [{"id": "f000001", "path": "a.dcm", "size": 3}],
            }
        )


def test_preflight_reports_group_errors_without_creating_jobs(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", batch=True)
    result = uploader_server.handle_preflight(
        {
            "token": token,
            "files": [
                {"id": "f000001", "path": "sub-902/ses-01/a.dcm", "size": 4},
                {"id": "f000002", "path": "sub-999/ses-01/b.dcm", "size": 4},
                {"id": "f000003", "path": "sub-903/ses-03/c.dcm", "size": 4},
            ],
        }
    )
    assert result["valid"] is False
    groups = {(g["subject"], g["session"]): g for g in result["groups"]}
    assert groups[("sub-902", "ses-01")]["valid"] is True
    assert "not registered" in groups[("sub-999", "ses-01")]["reason"]
    assert "not configured" in groups[("sub-903", "ses-03")]["reason"]
    from utils.ingest_jobs import list_jobs

    assert list_jobs(temp_project, limit=1000) == []


def test_preflight_and_init_block_bids_and_existing_jobs(temp_project):
    _user(temp_project)
    from utils.ingest_jobs import create_job, list_jobs, update_job

    (temp_project.bids_dir / "sub-902" / "ses-01").mkdir(parents=True)
    existing = create_job(temp_project, "sub-903", "ses-02", "tester", "inbox")
    update_job(existing, status="review_ready")
    token = create_token(temp_project, "ra1", batch=True)
    files = [
        {"id": "f000001", "path": "sub-902/ses-01/a.dcm", "size": 4},
        {"id": "f000002", "path": "sub-903/ses-02/b.dcm", "size": 4},
    ]
    result = uploader_server.handle_preflight({"token": token, "files": files})
    assert result["valid"] is False
    reasons = [group["reason"] for group in result["groups"]]
    assert any("committed BIDS session exists" in reason for reason in reasons)
    assert any(existing.name in reason and "review_ready" in reason for reason in reasons)
    with pytest.raises(ValueError, match="Already uploaded"):
        uploader_server.handle_init({"token": token, "files": files})
    assert len(list_jobs(temp_project, limit=1000)) == 1


def test_single_preflight_and_init_block_duplicate_target(temp_project):
    _user(temp_project)
    from utils.ingest_jobs import create_job, list_jobs, update_job

    existing = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    update_job(existing, status="review_ready")
    token = create_token(temp_project, "ra1", "sub-902", "ses-01")
    files = [{"id": "f000001", "path": "a.dcm", "size": 4}]
    result = uploader_server.handle_preflight({"token": token, "files": files})
    assert result["valid"] is False
    assert existing.name in result["groups"][0]["reason"]
    with pytest.raises(ValueError, match="Already uploaded"):
        uploader_server.handle_init({"token": token, "files": files})
    assert len(list_jobs(temp_project, limit=1000)) == 1


def test_init_rolls_back_partial_jobs_without_blocking_retry(temp_project, monkeypatch):
    _user(temp_project)
    from utils.ingest_jobs import list_jobs

    token = create_token(temp_project, "ra1", batch=True)
    files = [
        {"id": "f000001", "path": "sub-961/ses-01/a.dcm", "size": 4},
        {"id": "f000002", "path": "sub-962/ses-01/b.dcm", "size": 4},
    ]
    original = uploader_server.create_job
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic create failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(uploader_server, "create_job", fail_second)
    with pytest.raises(RuntimeError, match="synthetic create failure"):
        uploader_server.handle_init({"token": token, "files": files})

    jobs = list_jobs(temp_project, limit=1000)
    assert len(jobs) == 1
    assert jobs[0]["status"] == "cancelled"
    assert "initialization failed" in jobs[0]["error"]
    upload_root = Path(temp_project.ingest_dir) / "uploads"
    assert not upload_root.exists() or not any(upload_root.iterdir())

    monkeypatch.setattr(uploader_server, "create_job", original)
    retry = uploader_server.handle_preflight(
        {"token": token, "files": [files[0]]}
    )
    assert retry["valid"] is True


def test_preflight_and_init_reject_not_expected_before_creating_jobs(temp_project):
    _user(temp_project)
    from utils.ingest_jobs import list_jobs
    from utils.session_status import set_session_override

    set_session_override(
        temp_project,
        "sub-902",
        "ses-02",
        "withdrawn",
        "Dropped out after baseline",
        "admin",
        is_admin=True,
    )
    token = create_token(temp_project, "ra1", batch=True)
    files = [
        {"id": "f000001", "path": "sub-902/ses-01/a.dcm", "size": 4},
        {"id": "f000002", "path": "sub-902/ses-02/b.dcm", "size": 4},
    ]
    result = uploader_server.handle_preflight({"token": token, "files": files})
    groups = {(g["subject"], g["session"]): g for g in result["groups"]}
    assert groups[("sub-902", "ses-01")]["valid"] is True
    assert groups[("sub-902", "ses-02")]["valid"] is False
    assert "marked withdrawn" in groups[("sub-902", "ses-02")]["reason"]
    assert result["valid"] is False

    with pytest.raises(ValueError, match="not available for upload"):
        uploader_server.handle_init({"token": token, "files": files})
    assert list_jobs(temp_project, limit=1000) == []


def test_preflight_rejects_malformed_paths_without_jobs(temp_project):
    _user(temp_project)
    token = create_token(temp_project, "ra1", batch=True)
    result = uploader_server.handle_preflight(
        {
            "token": token,
            "files": [{"id": "f000001", "path": "not-a-session/file.dcm", "size": 4}],
        }
    )
    assert result["valid"] is False
    assert "sub-*/ses-*" in result["error"]
    from utils.ingest_jobs import list_jobs

    assert list_jobs(temp_project, limit=1000) == []
