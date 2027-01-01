"""Safe callbacks for navigating between widget-backed ingest pages."""

from __future__ import annotations

from typing import Any, Callable

import streamlit as st


def go_to_ingest_page(page: str, **state: Any) -> Callable[[], None]:
    """Return an on_click callback that updates ingest navigation state safely.

    Streamlit forbids assigning a widget's session-state key after that widget
    has been instantiated in the current run. Callbacks run before the next
    render, so the sidebar selectbox is recreated with the requested page.
    """

    def _navigate() -> None:
        st.session_state["ingest_page"] = page
        st.query_params["ingest_page"] = page
        if "ingest_review_job" in state:
            # A newly requested exact attempt must override an older URL link.
            # Leave session-only params cleared so the job is resolved as a
            # legacy alias and its owning SessionKey is verified on render.
            st.query_params["review_job"] = state["ingest_review_job"]
            for param in ("review_project", "review_subject", "review_session"):
                st.query_params.pop(param, None)
            st.session_state.pop("ingest_review_key", None)
            st.session_state.pop("ingest_review_pair", None)
        for key, value in state.items():
            st.session_state[key] = value

    return _navigate


def sync_query_param_from_state(key: str, query_param: str | None = None) -> None:
    """Mirror a widget's session-state value into ``st.query_params`` if present.

    Switching projects clears non-auth session-state keys (including Streamlit's
    widget key-to-id mapping), so a previously mounted widget's ``on_change``
    callback can execute while its key is absent from ``st.session_state``.
    Reading via ``.get()`` avoids crashing the rerun with ``KeyError``.
    """
    value = st.session_state.get(key)
    if value is not None:
        st.query_params[query_param or key] = value
