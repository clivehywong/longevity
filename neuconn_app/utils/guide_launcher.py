"""Shared read-only launcher for the generated standalone task guides.

A guide is a **static file**: Streamlit serves
``neuconn_app/static/<artifact>`` at ``/app/static/<artifact>``. This module
never embeds a guide, never regenerates one and never reads project data. It
only resolves a **registered** guide id to its artifact, its static route and a
browser link, so the reader opens the guide as a full-height standalone
document in a separate browser tab instead of inside a fixed-height iframe.

The registry below is the only place a title, an artifact filename or a static
route may come from. A caller passes a guide **id**; it can never pass a path,
a query parameter or a session value, so a crafted request cannot make the app
link to an arbitrary file.

Nothing is generated, written or uploaded at runtime: the Markdown sources under
``docs/user/workflows/`` are converted offline by
``script/build_ingest_guide_html.py`` (see
``docs/developer/task-guide-architecture.md``), and the app only links to the
result.

The DICOM ingest launcher (``neuconn_app/pages_ingest/08_ingest_guide.py``)
keeps its own tracked, self-contained implementation and is deliberately not
routed through this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import streamlit as st

from utils import ui_help  # noqa: E402

#: The published static directory. Everything under it is served **without
#: authentication**, so the published set stays an exact allowlist (see
#: ``tests/test_ingest_guide_html.py``).
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"

#: The prefix Streamlit publishes :data:`STATIC_DIR` on. Streamlit itself
#: prefixes this with any configured ``baseUrlPath``.
STATIC_ROUTE_PREFIX = "/app/static"


@dataclass(frozen=True)
class GuideSpec:
    """One published guide, fully described.

    Attributes
    ----------
    guide_id:
        Stable registry identifier. This is the only value a caller may pass.
    title:
        The heading rendered above the launcher control.
    artifact:
        Filename **inside** :data:`STATIC_DIR`; never a path.
    static_route:
        The served route for :attr:`artifact`, starting with
        :data:`STATIC_ROUTE_PREFIX`.
    """

    guide_id: str
    title: str
    artifact: str
    static_route: str

    def artifact_path(self) -> Path:
        """The tracked artifact path, derived from :data:`STATIC_DIR`."""

        return STATIC_DIR / self.artifact


#: The exact set of guides this launcher serves. Keys are guide ids; a lookup
#: for anything else fails closed.
GUIDES: Mapping[str, GuideSpec] = {
    spec.guide_id: spec
    for spec in (
        GuideSpec(
            guide_id="functional_preprocessing",
            title="Functional preprocessing guide",
            artifact="functional_preprocessing_guide.xml",
            static_route=f"{STATIC_ROUTE_PREFIX}/functional_preprocessing_guide.xml",
        ),
        GuideSpec(
            guide_id="functional_analysis",
            title="Functional analysis guide",
            artifact="functional_analysis_guide.xml",
            static_route=f"{STATIC_ROUTE_PREFIX}/functional_analysis_guide.xml",
        ),
    )
}


def get_guide(guide_id: str) -> GuideSpec:
    """Return the registered spec for *guide_id*, or fail closed."""

    try:
        return GUIDES[guide_id]
    except KeyError:
        known = ", ".join(sorted(GUIDES))
        raise KeyError(
            f"unknown guide id: {guide_id!r} (known guide ids: {known})"
        ) from None


def artifact_path(guide_id: str) -> Path:
    """The tracked artifact path for *guide_id*."""

    return get_guide(guide_id).artifact_path()


def guide_url(guide_id: str) -> str:
    """Absolute URL of the static guide, robust to a configured baseUrlPath.

    ``st.context.url`` is the URL the browser is using, with the query string
    and fragment removed, so appending the registered static route keeps any
    ``baseUrlPath`` prefix intact. The relative fallback only applies when the
    runtime cannot report a URL at all.
    """

    route = get_guide(guide_id).static_route
    base = st.context.url or ""
    if not base:
        return route.lstrip("/")
    return base.rstrip("/") + route


def render_launcher(guide_id: str) -> None:
    """Render the read-only launcher for *guide_id*.

    Renders exactly one actionable control: the link that opens the published
    guide in a new browser tab. It never embeds the guide, never reads project
    data and never writes anything.
    """

    spec = get_guide(guide_id)

    with st.expander("About this helper", expanded=False):
        st.caption(ui_help.resolve_documentation("page.shared_helper"))

    if not spec.artifact_path().is_file():
        st.error(
            f"The generated {spec.title.lower()} is missing. Ask an administrator "
            "to run the documented guide build and reload this page."
        )
        return

    st.subheader(spec.title)
    st.caption(
        "The guide opens as a full-height document in a separate browser tab. "
        "It is read-only documentation and never changes project data."
    )

    st.link_button(
        "Open guide in new tab",
        guide_url(guide_id),
        type="primary",
        help=ui_help.resolve_tooltip("control.open_guide_in_new_tab"),
    )

    st.caption(
        "The guide is published as a static file on this server. It contains "
        "only synthetic documentation and screenshots, so it is safe to open "
        "without signing in again."
    )
    st.caption(f"Guide address: {guide_url(guide_id)}")
