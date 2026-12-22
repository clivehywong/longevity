"""Authenticated launcher for the standalone functional preprocessing guide.

The guide itself is a **static file**: Streamlit serves
``neuconn_app/static/functional_preprocessing_guide.xml`` at
``/app/static/functional_preprocessing_guide.xml``. This page does not embed
it and does not regenerate it. It only links to it, so an analyst reads the
guide as a full-height standalone document in a separate browser tab instead of
inside a fixed-height iframe.

Nothing is generated, written or uploaded at runtime: the Markdown sources
under ``docs/user/workflows/`` are converted offline by
``script/build_ingest_guide_html.py``, and the app only links to the result.

The page is reached through the existing fMRI Analysis category, so the
existing analyst/administrator role guard applies unchanged and an RA cannot reach
it. It stays readable while the preprocessing gates are unapproved: reading
documentation never approves or bypasses a gate.
"""

from __future__ import annotations

import streamlit as st

from utils import guide_launcher, ui_help  # noqa: E402

#: The registered guide id served by this page (see ``utils.guide_launcher``).
GUIDE_ID = "functional_preprocessing"


def render() -> None:
    """Main entry point called by app.py dynamic loader."""

    project = st.session_state.get("active_project_obj")
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.preprocessing"))

    guide_launcher.render_launcher(GUIDE_ID)


if __name__ == "__main__":
    render()
