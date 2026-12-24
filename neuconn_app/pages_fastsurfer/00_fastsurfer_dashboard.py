"""FastSurfer dashboard: per-session completion status from a cached local scan.

This page never opens a cluster connection.  Everything it shows comes from a
local scan that is computed once and cached in ``st.session_state``; the
``Rescan dashboard`` button is the only way to recompute it.
"""

from __future__ import annotations

import sys
from pathlib import Path

_APP_DIR = str(Path(__file__).resolve().parents[1])
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import streamlit as st

from utils import fastsurfer_ui_helpers as ui
from utils import ui_help
from utils.fastsurfer_approvals import pilot_includes_for_inventory, utc_now_iso
from utils.fastsurfer_cohort_view import (
    bids_excluded_session_labels,
    build_local_inventory,
    identity_evidence_for_session,
)

_FILTER_OPTIONS = ["All", "Incomplete", "Completed", "Failed", "Excluded"]


def _context():
    """The active project / configuration of this session."""

    return st.session_state.get("active_project_obj"), st.session_state.get("config") or {}


def _scan(project, config):
    """One local scan; never connects and never writes to the project."""

    try:
        pilot = pilot_includes_for_inventory(
            project,
            identity_evidence_lookup=lambda subject, session: identity_evidence_for_session(
                project, subject, session
            )["identity_evidence_sha256"],
        )
        inventory = build_local_inventory(project, config, pilot_includes=pilot)
        excluded = bids_excluded_session_labels(project, config)
        statuses = ui.local_session_status_map(project)
        rows = ui.dashboard_rows(
            project, config, inventory, excluded, local_session_status=statuses
        )
        return {
            "error": "",
            "rows": rows,
            "refusals": ui.refusal_summary_rows(inventory.refusals),
            "inventory_hash": inventory.inventory_hash,
            "computed_at": utc_now_iso(),
            "runs": ui.run_summary_rows(project),
        }
    except Exception as exc:  # noqa: BLE001 - a scan failure is displayed, never raised
        return {
            "error": ui.safe_error_text(exc),
            "rows": [],
            "refusals": [],
            "inventory_hash": "",
            "computed_at": utc_now_iso(),
            "runs": ui.run_summary_rows(project),
        }


def _filter_rows(rows, choice):
    if choice == "All":
        return list(rows)
    selected = []
    for row in rows:
        status = str(row.get("Status", ""))
        if choice == "Excluded":
            if "Excluded" in status:
                selected.append(row)
        elif choice == "Completed":
            if "completed" in status:
                selected.append(row)
        elif choice == "Failed":
            if "failed" in status:
                selected.append(row)
        elif choice == "Incomplete":
            if "Excluded" not in status and "completed" not in status:
                selected.append(row)
    return selected


def _count(rows, predicate) -> int:
    return sum(1 for row in rows if predicate(row))


def render() -> None:
    """Render the FastSurfer dashboard."""

    st.title("FastSurfer Dashboard")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config = _context()
    if project is None:
        st.warning("No active project is selected, so no FastSurfer dashboard can be built.")
        return

    cache_key = f"fs_dash_cache_{project.id}"
    if st.button(
        "Rescan dashboard",
        key="fs_dash_rescan_btn",
        help=ui_help.resolve_tooltip("control.rescan"),
    ):
        st.session_state[cache_key] = _scan(project, config)

    cached = st.session_state.get(cache_key)
    if cached is None:
        cached = _scan(project, config)
        st.session_state[cache_key] = cached

    if cached.get("error"):
        st.error(cached["error"])

    rows = list(cached.get("rows") or [])
    st.caption(
        "Cached local scan at "
        f"{cached.get('computed_at', '')} (no HPC queries run on this page)"
    )

    cols = st.columns(4)
    cols[0].metric("Total sessions", len(rows))
    cols[1].metric(
        "Included sessions", _count(rows, lambda row: row.get("Included") == "yes")
    )
    cols[2].metric(
        "Completed (verified surf)",
        _count(rows, lambda row: "completed" in str(row.get("Status", ""))),
    )
    cols[3].metric(
        "Excluded / review",
        _count(
            rows,
            lambda row: "Excluded" in str(row.get("Status", ""))
            or row.get("Identity") == "review required",
        ),
    )

    choice = st.selectbox(
        "Filter by completion status",
        _FILTER_OPTIONS,
        key="fs_dash_filter",
        help=ui_help.resolve_tooltip("control.filter_list"),
    )
    filtered = _filter_rows(rows, choice)
    st.dataframe(filtered, hide_index=True)

    refusals = list(cached.get("refusals") or [])
    if refusals:
        st.subheader("Cohort refusals")
        st.dataframe(refusals, hide_index=True)

    st.subheader("Local FastSurfer runs")
    runs = list(cached.get("runs") or [])
    if runs:
        st.dataframe(runs, hide_index=True)
    else:
        st.info("No local FastSurfer run exists yet.")
    st.caption(
        "Select a run on the Processing, Monitoring, Download or Cleanup page to "
        "work on it."
    )


if __name__ == "__main__":
    render()
