"""Cross-page ingest navigation state tests."""

from __future__ import annotations

import streamlit as st

from utils.ingest_navigation import go_to_ingest_page


def test_exact_attempt_navigation_overrides_stale_review_link():
    st.session_state.clear()
    for key in list(st.query_params):
        st.query_params.pop(key, None)
    st.session_state["ingest_review_key"] = "stale-key"
    st.session_state["ingest_review_pair"] = ("sub-902", "ses-01")
    st.query_params["review_job"] = "old-job"
    st.query_params["review_project"] = "longevity"
    st.query_params["review_subject"] = "sub-902"
    st.query_params["review_session"] = "ses-01"

    go_to_ingest_page("Review & Commit", ingest_review_job="new-job")()

    assert st.query_params["review_job"] == "new-job"
    assert st.query_params["ingest_page"] == "Review & Commit"
    assert "review_project" not in st.query_params
    assert "review_subject" not in st.query_params
    assert "review_session" not in st.query_params
    assert "ingest_review_key" not in st.session_state
    assert "ingest_review_pair" not in st.session_state
    assert st.session_state["ingest_review_job"] == "new-job"
