"""Pair-first review navigation compatibility tests."""

from __future__ import annotations

import streamlit as st

from types import SimpleNamespace

import pytest

from utils.review_navigation import (
    ReviewNavigationError,
    attempts_for_key,
    attempts_for_pair,
    clear_attempt_plan_state,
    current_attempts_for_key,
    current_review_attempts,
    deep_link_pair,
    attempt_context_label,
    normalize_session_key,
    resolve_review_link,
    select_attempt,
    select_attempt_for_key,
)
from utils.session_keys import SessionKey


def _jobs():
    return [
        {
            "job_id": "old-partial",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "review_ready",
            "created_at": "2026-11-24T07:40:00",
        },
        {
            "job_id": "committed",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "committed",
            "created_at": "2026-11-24T07:50:00",
            "committed_at": "2026-11-24T08:00:00",
        },
        {
            "job_id": "new-reupload",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "review_ready",
            "created_at": "2026-11-24T08:10:00+00:00",
            "source_kind": "web-uploader",
            "series_count": 3,
        },
        {
            "job_id": "other-subject",
            "subject": "sub-902",
            "session": "ses-01",
            "status": "committed",
            "created_at": "2026-11-24T07:00:00",
        },
    ]


def test_deep_link_requires_exact_job():
    jobs = _jobs()
    assert deep_link_pair(jobs, "new-reupload") == ("sub-939", "ses-01")
    assert deep_link_pair(jobs, "missing-job") is None


def test_attempt_selection_is_pair_scoped_and_fail_closed():
    jobs = _jobs()
    assert select_attempt(jobs, ("sub-939", "ses-01"), "new-reupload")["job_id"] == "new-reupload"
    assert select_attempt(jobs, ("sub-939", "ses-01"), "missing-job") is None
    assert select_attempt(jobs, ("sub-939", "ses-02")) is None
    assert [job["job_id"] for job in attempts_for_pair(jobs, ("sub-939", "ses-01"))] == [
        "committed",
        "new-reupload",
    ]


def test_current_review_attempts_keep_multiple_postcommit_reuploads():
    jobs = _jobs() + [
        {
            "job_id": "second-reupload",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "review_ready",
            "created_at": "2026-11-24T08:20:00",
        },
        {
            "job_id": "cancelled",
            "subject": "sub-939",
            "session": "ses-01",
            "status": "cancelled",
            "created_at": "2026-11-24T08:30:00",
        },
    ]
    current = current_review_attempts(jobs)
    assert {job["job_id"] for job in current} == {
        "committed",
        "new-reupload",
        "second-reupload",
        "other-subject",
    }
    assert "old-partial" not in {job["job_id"] for job in current}
    assert "cancelled" not in {job["job_id"] for job in current}
    selected = current_attempts_for_key(
        current, SessionKey("longevity", "sub-939", "ses-01")
    )
    assert [job["job_id"] for job in selected] == [
        "committed",
        "new-reupload",
        "second-reupload",
    ]
    label = attempt_context_label(jobs[2])
    assert "2026-11-24 08:10 UTC" in label
    assert "web-uploader" in label
    assert "3 series" in label
    case_label = attempt_context_label(
        {
            "status": "resolved_same",
            "job_status": "review_ready",
            "created_at": "2026-11-24T08:10:00+00:00",
            "series_count": "not-a-number",
        }
    )
    assert case_label.startswith("review_ready")
    assert "resolved_same" not in case_label
    assert "not-a-number" not in case_label


def test_pair_change_clears_only_attempt_plan_state():
    st.session_state.clear()
    st.session_state["swap_plan_job-a"] = {"job_id": "job-a"}
    st.session_state["reassign_subject_job-a"] = "sub-903"
    st.session_state["identity_selected_case"] = "case-a"
    st.session_state["ingest_review_pair"] = ("sub-939", "ses-01")
    clear_attempt_plan_state()
    assert "swap_plan_job-a" not in st.session_state
    assert "reassign_subject_job-a" not in st.session_state
    assert st.session_state["identity_selected_case"] == "case-a"
    assert st.session_state["ingest_review_pair"] == ("sub-939", "ses-01")


def test_session_first_link_resolves_job_and_legacy_pair():
    project = SimpleNamespace(id="longevity")
    key = SessionKey("longevity", "sub-939", "ses-01")
    resolved, job_id = resolve_review_link(project, _jobs(), job_id="new-reupload")
    assert resolved == key
    assert job_id == "new-reupload"
    assert resolve_review_link(project, _jobs(), key, "new-reupload") == (
        key,
        "new-reupload",
    )
    assert normalize_session_key(project, key.pair) == key
    assert normalize_session_key(project, key) == key


def test_session_first_link_rejects_cross_project_and_mismatched_attempts():
    project = SimpleNamespace(id="longevity")
    key = SessionKey("longevity", "sub-939", "ses-01")
    other_pair = SessionKey("longevity", "sub-902", "ses-01")
    with pytest.raises(ReviewNavigationError, match="does not belong"):
        resolve_review_link(project, _jobs(), other_pair, "new-reupload")
    with pytest.raises(ReviewNavigationError, match="active project"):
        resolve_review_link(
            project,
            _jobs(),
            SessionKey("loneliness", "sub-939", "ses-01"),
        )

    foreign = dict(_jobs()[2], project_id="loneliness")
    with pytest.raises(ReviewNavigationError, match="belongs to project loneliness"):
        resolve_review_link(project, [foreign], job_id="new-reupload")
    assert attempts_for_key([foreign], key) == []


def test_keyed_attempt_selection_is_exact_and_project_scoped():
    key = SessionKey("longevity", "sub-939", "ses-01")
    attempts = attempts_for_key(_jobs(), key)
    assert [job["job_id"] for job in attempts] == ["committed", "new-reupload"]
    assert select_attempt_for_key(attempts, key, "new-reupload")["job_id"] == (
        "new-reupload"
    )
    assert select_attempt_for_key(attempts, key, "other-subject") is None
    with pytest.raises(ReviewNavigationError, match="not longevity"):
        normalize_session_key(
            SimpleNamespace(id="longevity"),
            SessionKey("loneliness", "sub-939", "ses-01"),
        )
