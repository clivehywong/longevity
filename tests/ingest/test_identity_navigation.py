"""Session-first identity case navigation tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from utils.identity_cases import (
    IdentityCaseNavigationError,
    cases_for_session,
    select_identity_case,
    session_key_for_case,
)
from utils.session_keys import SessionKey


def _cases():
    project_id = "longevity"
    return [
        {
            "case_id": "case-a",
            "project_id": project_id,
            "session_key": SessionKey(project_id, "sub-902", "ses-01"),
            "subject": "sub-902",
            "session": "ses-01",
            "job_id": "job-a",
            "issue_codes": ["identity_t1_warn"],
            "status": "open",
        },
        {
            "case_id": "case-b",
            "project_id": project_id,
            "session_key": SessionKey(project_id, "sub-902", "ses-01"),
            "subject": "sub-902",
            "session": "ses-01",
            "job_id": "job-b",
            "issue_codes": ["identity_name_mismatch"],
            "status": "resolved_same",
        },
        {
            "case_id": "case-c",
            "project_id": project_id,
            "session_key": SessionKey(project_id, "sub-902", "ses-02"),
            "subject": "sub-902",
            "session": "ses-02",
            "job_id": "job-c",
            "issue_codes": ["identity_t1_low"],
            "status": "open",
        },
    ]


def test_session_selection_supports_exact_case_and_resolved_history():
    project = SimpleNamespace(id="longevity")
    key = SessionKey("longevity", "sub-902", "ses-01")
    cases = _cases()
    assert [case["case_id"] for case in cases_for_session(project, cases, key)] == [
        "case-a",
        "case-b",
    ]
    assert select_identity_case(project, cases, key)["case_id"] == "case-a"
    assert select_identity_case(project, cases, key, job_id="job-b")["case_id"] == "case-b"
    assert select_identity_case(project, cases, key, case_id="case-b")["status"] == "resolved_same"
    assert session_key_for_case(project, cases[0]) == key


def test_identity_navigation_rejects_mismatch_and_cross_project_links():
    project = SimpleNamespace(id="longevity")
    key = SessionKey("longevity", "sub-902", "ses-01")
    other_session = SessionKey("longevity", "sub-902", "ses-02")
    with pytest.raises(IdentityCaseNavigationError, match="not found"):
        select_identity_case(project, _cases(), other_session, case_id="case-a")
    with pytest.raises(IdentityCaseNavigationError, match="attempt"):
        select_identity_case(project, _cases(), key, job_id="missing")
    with pytest.raises(IdentityCaseNavigationError, match="issue"):
        select_identity_case(project, _cases(), key, code="identity_t1_low")
    with pytest.raises(IdentityCaseNavigationError, match="active project"):
        select_identity_case(
            project,
            _cases(),
            SessionKey("loneliness", "sub-902", "ses-01"),
        )


def test_case_project_mismatch_fails_closed():
    project = SimpleNamespace(id="longevity")
    foreign = dict(_cases()[0], project_id="loneliness")
    with pytest.raises(IdentityCaseNavigationError, match="does not match"):
        session_key_for_case(project, foreign)
