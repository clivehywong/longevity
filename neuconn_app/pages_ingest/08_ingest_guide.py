"""Authenticated launcher for the standalone DICOM ingest guide.

The guide itself is a **static file**: Streamlit serves
``neuconn_app/static/ingest_guide.xml`` at ``/app/static/ingest_guide.xml``.
This page does not embed it and does not regenerate it. It only links to it,
so the RA reads the guide as a full-height standalone document in a separate
browser tab instead of inside a fixed-height iframe.

Nothing is generated, written or uploaded at runtime: the Markdown sources
under ``docs/user/workflows/`` are converted offline by
``script/build_ingest_guide_html.py``, and the app only links to the result.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from utils import ui_help  # noqa: E402

#: The tracked artifact produced by script/build_ingest_guide_html.py.
GUIDE_PATH = Path(__file__).resolve().parents[1] / "static" / "ingest_guide.xml"

#: The Streamlit static-serving route the artifact is published on. Streamlit
#: prefixes this with any configured ``baseUrlPath``.
STATIC_ROUTE = "/app/static/ingest_guide.xml"


def _guide_url() -> str:
    """Absolute URL of the static guide, robust to a configured baseUrlPath.

    ``st.context.url`` is the URL the browser is using, with the query string
    and fragment removed, so appending :data:`STATIC_ROUTE` keeps any
    ``baseUrlPath`` prefix intact. The relative fallback only applies when the
    runtime cannot report a URL at all.
    """

    base = st.context.url or ""
    if not base:
        return STATIC_ROUTE.lstrip("/")
    return base.rstrip("/") + STATIC_ROUTE


def render() -> None:
    """Main entry point called by app.py dynamic loader."""

    project = st.session_state.get("active_project_obj")
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    if not GUIDE_PATH.is_file():
        st.error(
            "The generated ingest guide is missing. Ask an administrator to run "
            "the documented guide build and reload this page."
        )
        return

    st.subheader("DICOM ingest guide")
    st.caption(
        "The guide opens as a full-height document in a separate browser tab. "
        "It is read-only documentation and never changes project data."
    )

    st.link_button(
        "Open guide in new tab",
        _guide_url(),
        type="primary",
        help=ui_help.resolve_tooltip("control.open_guide_in_new_tab"),
    )

    st.caption(
        "The guide is published as a static file on this server. It contains "
        "only synthetic documentation and screenshots, so it is safe to open "
        "without signing in again."
    )
    st.caption(f"Guide address: {_guide_url()}")


if __name__ == "__main__":
    render()
