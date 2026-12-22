"""Scoped authorization for strong identity-conflict review."""

from __future__ import annotations

import pytest

from tests.ingest.test_identity_cases import _project
from tests.ingest.test_identity_safety import _warning_job
from utils.auth import (
    authenticate,
    can_confirm_identity,
    create_user,
    set_permissions,
)
from utils.identity_cases import build_identity_cases, record_case_decision
from utils.identity_ledger import read_ledger
from utils.projects import auth_settings


def test_ra_with_identity_confirm_can_resolve_strong_conflict(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(
        case for case in build_identity_cases(project) if case["job_id"] == job.name
    )
    assert case["strong_conflict"] is True

    user = {
        "username": "reviewer1",
        "role": "ra",
        "permissions": ["identity_confirm"],
    }
    record_case_decision(
        project, case, "confirmed_same", "Overlay appears consistent", user
    )

    event = read_ledger(project)[-1]
    assert event["decision"] == "confirmed_same"
    assert event["actor"] == "reviewer1"
    assert event["role"] == "ra"


def test_identity_confirm_rejects_missing_permission_and_bad_accounts(temp_project):
    project = _project(temp_project)
    job = _warning_job(project)
    case = next(
        case for case in build_identity_cases(project) if case["job_id"] == job.name
    )

    with pytest.raises(ValueError, match="identity reviewer"):
        record_case_decision(
            project,
            case,
            "confirmed_same",
            "Overlay appears consistent",
            {"username": "ra1", "role": "ra"},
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


def test_set_permissions_is_included_at_next_authentication(temp_project):
    auth = auth_settings()
    create_user(
        auth,
        "reviewer1",
        "correct-horse-battery",
        role="ra",
        projects=["longevity"],
    )

    user, error = authenticate(auth, "reviewer1", "correct-horse-battery")
    assert error == ""
    assert user is not None and user["permissions"] == []
    assert not can_confirm_identity(user)

    set_permissions(auth, "reviewer1", ["identity_confirm"])
    user, error = authenticate(auth, "reviewer1", "correct-horse-battery")
    assert error == ""
    assert user is not None and user["permissions"] == ["identity_confirm"]
    assert can_confirm_identity(user)

    set_permissions(auth, "reviewer1", [])
    user, _ = authenticate(auth, "reviewer1", "correct-horse-battery")
    assert user is not None and user["permissions"] == []
    assert not can_confirm_identity(user)

    with pytest.raises(ValueError, match="Unknown permission"):
        set_permissions(auth, "reviewer1", ["admin_everything"])
