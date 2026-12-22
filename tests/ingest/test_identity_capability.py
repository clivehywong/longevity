"""Scoped ``identity_confirm`` capability for strong identity conflicts."""

from __future__ import annotations

import json

import pytest

from tests.ingest.test_commit import _make_job
from tests.ingest.test_identity_cases import _project
from utils.auth import (
    authenticate,
    can_confirm_identity,
    create_user,
    set_permissions,
)
from utils.identity_cases import build_identity_cases, record_case_decision
from utils.identity_ledger import read_ledger
from utils.projects import auth_settings


def _warning_job(project):
    job, _ = _make_job(project)
    payload_path = job / "series.json"
    payload = json.loads(payload_path.read_text())
    payload["series"][0].update(
        {
            "identity_hash": "main-identity",
            "identity_hash_version": "2",
            "patient_name": "TEST PERSON",
        }
    )
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    (job / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (job / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "reason": "Verify the stored identity key.",
                "best_score": 1.2,
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    return job


def test_ra_with_identity_confirm_can_resolve_strong_conflict(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(
        case for case in build_identity_cases(project) if case["job_id"] == job.name
    )
    assert case["strong_conflict"] is True

    user = {"username": "ra1", "role": "ra", "permissions": ["identity_confirm"]}
    record_case_decision(
        project, case, "confirmed_same", "Overlay appears consistent", user
    )
    events = read_ledger(project)
    assert events[-1]["decision"] == "confirmed_same"
    assert events[-1]["actor"] == "ra1"
    assert events[-1]["role"] == "ra"


def test_ra_without_permission_or_with_bad_account_is_blocked(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(
        case for case in build_identity_cases(project) if case["job_id"] == job.name
    )

    with pytest.raises(ValueError, match="identity reviewer"):
        record_case_decision(
            project, case, "confirmed_same", "Overlay appears consistent", {"username": "ra1", "role": "ra"}
        )
    assert read_ledger(project) == []

    assert not can_confirm_identity(
        {"username": "ra1", "role": "viewer", "permissions": ["identity_confirm"]}
    )
    assert not can_confirm_identity(
        {
            "username": "ra1",
            "role": "ra",
            "disabled": True,
            "permissions": ["identity_confirm"],
        }
    )
    assert can_confirm_identity({"username": "admin", "role": "admin"})
    assert can_confirm_identity({"username": "a1", "role": "analyst", "permissions": ["identity_confirm"]})


def test_set_permissions_updates_authentication_record(temp_project):
    auth = auth_settings()
    create_user(auth, "lily", "correct-horse-battery", role="ra", projects=["longevity"])

    user, error = authenticate(auth, "lily", "correct-horse-battery")
    assert user is not None and user["permissions"] == [] and not error
    assert not can_confirm_identity(user)

    set_permissions(auth, "lily", ["identity_confirm"])
    user, error = authenticate(auth, "lily", "correct-horse-battery")
    assert user is not None and user["permissions"] == ["identity_confirm"] and not error
    assert can_confirm_identity(user)

    set_permissions(auth, "lily", [])
    user, _ = authenticate(auth, "lily", "correct-horse-battery")
    assert user is not None and user["permissions"] == []
    assert not can_confirm_identity(user)

    with pytest.raises(ValueError, match="Unknown permission"):
        set_permissions(auth, "lily", ["admin_everything"])
