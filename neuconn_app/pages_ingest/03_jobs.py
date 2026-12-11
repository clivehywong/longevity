"""Ingest job history and logs."""

from __future__ import annotations

import json
from pathlib import Path

import streamlit as st

from utils.auth import is_admin
from utils.ingest_inventory_cache import invalidate_session_inventory
from utils.ingest_navigation import go_to_ingest_page
from utils.ingest_jobs import (
    cancel_job,
    job_paths,
    list_jobs,
    refresh_orphan,
    start_worker,
)
from utils import ui_help  # noqa: E402

BADGES = {
    "created": "⚪",
    "queued": "🔄",
    "extracting": "🔄",
    "mapping": "🔄",
    "review_ready": "🟡",
    "committed": "✅",
    "completed": "✅",
    "failed": "❌",
    "cancelled": "⚪",
}


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header("🗂️ Ingest Jobs")

    jobs = list_jobs(project, limit=200)
    if not jobs:
        st.info("No ingest jobs yet.")
        return

    # Refresh stale states without mutating any BIDS data.
    for job in jobs:
        job_dir = Path(job["_job_dir"])
        try:
            refreshed = refresh_orphan(job_dir)
            if refreshed.get("status") != job.get("status"):
                job.update(refreshed)
                invalidate_session_inventory(project)
        except Exception:
            pass

    labels = {
        job["job_id"]: (
            f"{BADGES.get(job.get('status', ''), '❔')} {job.get('job_id')} — "
            f"{job.get('subject')} / {job.get('session')} — {job.get('status')}"
        )
        for job in jobs
    }
    requested = st.session_state.get("ingest_history_job")
    selected_index = list(labels).index(requested) if requested in labels else 0
    selected = st.selectbox(
        "Job",
        list(labels),
        index=selected_index,
        format_func=lambda key: labels[key],
        key="ingest_history_job",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    job = next(item for item in jobs if item["job_id"] == selected)
    job_dir = Path(job["_job_dir"])
    paths = job_paths(job_dir)

    cols = st.columns(4)
    cols[0].metric("Status", job.get("status", "unknown"))
    cols[1].metric("Series", job.get("series_count", 0))
    cols[2].metric("T1", job.get("t1_status", "—"))
    cols[3].metric("Created by", job.get("created_by", "—"))

    if job.get("error"):
        st.error(job["error"])

    if job.get("status") == "review_ready":
        st.button(
            "Open Review & Commit",
            type="primary",
            on_click=go_to_ingest_page(
                "Review & Commit", ingest_review_job=job["job_id"]
            ),
                help=ui_help.resolve_tooltip("control.navigate_to_page"),
        )

    if job.get("status") == "failed" and is_admin(user):
        if st.button("Retry conversion worker", help=ui_help.resolve_tooltip("control.retry")):
            start_worker(job_dir)
            invalidate_session_inventory(project)
            st.rerun()

    if job.get("status") in ("queued", "extracting", "mapping") and is_admin(user):
        st.caption(ui_help.inline_guidance("destructive.cancel_job"))
        if st.button("Cancel job", help=ui_help.resolve_tooltip("destructive.cancel_job")):
            cancel_job(job_dir)
            invalidate_session_inventory(project)
            st.rerun()

    st.markdown("### Job log")
    log_path = paths["logs"] / "worker.log"
    if log_path.exists():
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        st.code("\n".join(lines[-200:]), language="text")
    else:
        st.info("No log yet.")

    manifest_path = paths["manifest_json"]
    if manifest_path.exists():
        st.markdown("### Commit manifest")
        with open(manifest_path, "r", encoding="utf-8") as handle:
            st.json(json.load(handle))

    st.caption(f"Job directory: `{job_dir}`")
