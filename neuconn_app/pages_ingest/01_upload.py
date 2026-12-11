"""Upload / inbox import page."""

from __future__ import annotations

from pathlib import Path
import time

import streamlit as st

from utils.auth import audit_event, is_admin
from utils.identity_history import history_path, load_identity_history
from utils.ingest_navigation import go_to_ingest_page
from utils.ingest_jobs import (
    create_job,
    list_jobs,
    load_job,
    save_uploaded_files,
    scan_inbox,
    stage_inbox_item,
    start_worker,
)
from utils.ingest_inventory_cache import (
    get_session_inventory_by_key,
    invalidate_session_inventory,
)
from utils.ingest_validation import (
    IngestValidationError,
    configured_sessions,
    registered_subjects,
)
from utils.session_keys import SessionKey
from utils.upload_status import session_stage_icons
from utils.uploader_auth import create_token
from utils import ui_help  # noqa: E402


def _fmt_bytes(value: int) -> str:
    value = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


@st.fragment(run_every=2)
def _job_status_fragment(job_dir_str: str) -> None:
    try:
        job = load_job(Path(job_dir_str))
    except Exception as exc:
        st.error(f"Could not read job status: {exc}")
        return
    status = job.get("status", "unknown")
    st.markdown(f"**Job `{job.get('job_id')}` — {status}**")
    if job.get("error"):
        st.error(job["error"])
    if status == "review_ready":
        st.success("Conversion and mapping are ready for review.")
        ready_key = f"ingest_ready_seen_{job.get('job_id')}"
        if not st.session_state.get(ready_key):
            st.session_state[ready_key] = True
            # Move from fragment-local polling to one full in-app rerun. This
            # preserves authentication and renders the navigation action outside
            # the repeatedly refreshed fragment.
            invalidate_session_inventory()
            st.rerun()
    elif status == "committed":
        st.success("This job has been committed.")
    elif status == "failed":
        st.error("The worker failed. Open Jobs & History to inspect the log.")
    elif status in ("created", "queued", "extracting", "mapping"):
        st.info("Worker is running. This panel refreshes automatically.")



def _batch_upload_url(project, user) -> str:
    """Return a fresh, project-scoped batch uploader link."""
    now = time.time()
    url_key = f"batch_upload_url_{project.id}"
    time_key = f"batch_upload_url_at_{project.id}"
    url = st.session_state.get(url_key)
    created = float(st.session_state.get(time_key, 0) or 0)
    if not url or now - created > 3600:
        token = create_token(
            project,
            str(user.get("username", "unknown")),
            batch=True,
            ttl_seconds=7200,
        )
        try:
            host = str(st.context.headers.get("host", "")).split(":")[0]
        except Exception:
            host = ""
        host = host or "localhost"
        url = f"http://{host}:8502/#token={token}"
        st.session_state[url_key] = url
        st.session_state[time_key] = now
    return url


def _session_choices(subject_dir: Path, project) -> list[str]:
    """Return only sessions predefined for the active project."""

    return list(configured_sessions(project))


def _render_pair_grid(
    subject_options,
    project,
    bids_dir,
    selected_subject,
    selected_session,
    key_prefix,
    stage_icons,
    inventory,
):
    """Render compact subject panels, five per row on the desktop layout."""

    sessions = _session_choices(bids_dir, project)
    subjects_per_row = 5
    for start in range(0, len(subject_options), subjects_per_row):
        columns = st.columns(subjects_per_row)
        row_subjects = subject_options[start:start + subjects_per_row]
        for offset, subject in enumerate(row_subjects):
            with columns[offset]:
                with st.container(border=True):
                    st.markdown(f"**{subject}**")
                    # Two session buttons per line remain readable inside the
                    # narrower subject panel, including projects with >2 sessions.
                    for session_start in range(0, len(sessions), 2):
                        session_group = sessions[session_start:session_start + 2]
                        session_columns = st.columns(len(session_group))
                        for session_offset, session in enumerate(session_group):
                            record = inventory.get(
                                SessionKey(project.id, subject, session)
                            )
                            uploaded = bool(record and record.bids_present)
                            not_expected = bool(record and record.override_status)
                            icon = stage_icons.get(
                                (subject, session), "✅" if uploaded else "🔳"
                            )
                            label = f"{session} {icon}"
                            is_selected = (
                                subject == selected_subject
                                and session == selected_session
                                and not not_expected
                            )
                            if not_expected:
                                session_columns[session_offset].caption(
                                    f"Marked {record.override_status}: "
                                    f"{record.override_notes}. An administrator must "
                                    "restore it on the dashboard before upload."
                                )
                            if session_columns[session_offset].button(
                                label,
                                key=f"{key_prefix}_{subject}_{session}",
                                type="primary" if is_selected else "secondary",
                                width="stretch",
                                disabled=not_expected,
                                help=ui_help.resolve_tooltip(
                                    "control.select_subject_session"
                                ),
                            ):
                                st.session_state["ingest_subject"] = subject
                                st.session_state["ingest_session"] = session
                                st.rerun()


def _known_subjects(project, bids_dir: Path) -> list[str]:
    """Return preregistered participants, never inferred upload/BIDS folders."""

    return registered_subjects(project)


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header("📤 Upload DICOM")
    st.caption(
        "Choose a preregistered participant and a session predefined for this "
        "project, then upload a session ZIP or individual DICOM files, or select "
        "a folder from the project's shared DICOM inbox."
    )

    st.subheader("📦 Large batch upload — recommended")
    st.caption(
        "Upload full DICOM folders without a VM account. Every subject/session "
        "must already be registered for this project. One ingest job is created "
        "per valid subject/session; unregistered targets are rejected together "
        "before any jobs are created."
    )
    st.code(
        "sub-961/ses-01/...\n"
        "sub-961/ses-02/...\n"
        "sub-962 dicom/ses-01/...\n"
        "sub-962 dicom/ses-02/...",
        language="text",
    )
    st.link_button(
        "Open batch uploader",
        _batch_upload_url(project, user),
        use_container_width=True,
        help=ui_help.resolve_tooltip("control.navigate_to_page"),
    )
    if st.button("Refresh batch upload link", key="refresh_batch_link", help=ui_help.resolve_tooltip("control.refresh")):
        st.session_state.pop(f"batch_upload_url_{project.id}", None)
        st.session_state.pop(f"batch_upload_url_at_{project.id}", None)
        st.rerun()
    st.caption(
        "The link is valid for 2 hours and is scoped to your account and this "
        "project. After upload, open Jobs & History to review each job."
    )

    st.markdown("---")
    st.subheader("Small upload / single session")

    bids_dir = Path(project.bids_dir)

    try:
        sessions = configured_sessions(project)
        registered = set(registered_subjects(project))
    except IngestValidationError as exc:
        st.error(str(exc))
        return

    rescan = st.button(
        "🔄 Rescan session status",
        key="upload_rescan_inventory",
        help=ui_help.resolve_tooltip("control.rescan"),
    )
    try:
        inventory = get_session_inventory_by_key(project, rescan=rescan)
    except IngestValidationError as exc:
        st.error(str(exc))
        return
    default_subject = st.session_state.get("ingest_subject", "")
    default_session = st.session_state.get("ingest_session", "")
    if default_subject not in registered:
        st.session_state.pop("ingest_subject", None)
        default_subject = ""
    if default_session not in sessions:
        st.session_state.pop("ingest_session", None)
        default_session = ""
    selected_record = (
        inventory.get(SessionKey(project.id, default_subject, default_session))
        if default_subject and default_session
        else None
    )
    if selected_record and selected_record.override_status:
        st.warning(
            f"{default_subject} / {default_session} is marked "
            f"{selected_record.override_status} and cannot be uploaded. "
            "An administrator can restore it from the ingest dashboard."
        )
        st.session_state.pop("ingest_session", None)
        default_session = ""

    subject_options = sorted(registered)
    if not subject_options:
        st.warning(
            "No participants are registered. Add participants before uploading DICOMs."
        )
        st.button(
            "Open Participants",
            type="primary",
            on_click=go_to_ingest_page("Participants"),
            help=ui_help.resolve_tooltip("control.navigate_to_page"),
        )
        return

    stage_icons = session_stage_icons(project, inventory)
    with st.expander("ℹ️ Session status legend", expanded=True):
        legend_columns = st.columns(3)
        legend_columns[0].markdown(
            "🔳 **Not uploaded**\n\n"
            "🔄 **Processing** — conversion or checks are running"
        )
        legend_columns[1].markdown(
            "🟡 **Awaiting Review & Commit** — staged, not committed\n\n"
            "✅ **Committed in BIDS**"
        )
        legend_columns[2].markdown(
            "❌ **Latest attempt failed**\n\n"
            "➖ **Not expected / withdrawn** — upload disabled\n\n"
            "⚠️ **BIDS session missing** despite a committed job record"
        )
        st.caption(
            "Combined icons show both states: ✅🟡 = committed data plus a newer "
            "re-upload awaiting review; ✅🔄 = committed data plus a re-upload "
            "being processed; ✅❌ = committed data plus a failed newer attempt."
        )
        st.caption(
            "The highlighted button is the selected upload target. Uploading "
            "stages data only; nothing is committed to BIDS automatically."
        )
    filter_text = st.text_input(
        "Filter subjects", key="upload_subject_filter", placeholder="e.g. 035",
        help=ui_help.resolve_tooltip("control.filter_list"),
).strip().lower()
    if filter_text:
        subject_options = [
            value for value in subject_options if filter_text in value.lower()
        ]
    if not subject_options:
        st.info("No registered subjects match the current filter.")
    else:
        missing_subjects = [
            value for value in subject_options
            if any(
                not (
                    inventory.get(SessionKey(project.id, value, session))
                    and (
                        inventory[SessionKey(project.id, value, session)].bids_present
                        or inventory[SessionKey(project.id, value, session)].override_status
                    )
                )
                for session in sessions
            )
        ]
        completed_subjects = [
            value for value in subject_options if value not in missing_subjects
        ]
        if missing_subjects:
            _render_pair_grid(
                missing_subjects, project, bids_dir, default_subject, default_session,
                "upload_pair_missing", stage_icons, inventory,
            )
        else:
            st.info(
                "Every registered subject has committed BIDS or an explicit "
                "not-expected override for each configured session."
            )
        with st.expander(f"Completed / not-expected subjects ({len(completed_subjects)})"):
            if completed_subjects:
                _render_pair_grid(
                    completed_subjects, project, bids_dir, default_subject,
                    default_session, "upload_pair_completed", stage_icons, inventory,
                )
            else:
                st.caption("No completed subjects.")

    subject = st.session_state.get("ingest_subject", "")
    session = st.session_state.get("ingest_session", "")
    if subject not in registered:
        subject = ""
    if session not in sessions:
        session = ""
    if subject and session:
        st.success(
            f"Selected {subject} / {session}. Next, choose the DICOM data source below."
        )
    if subject:
        st.caption(f"Registered participant: `{subject}`")
        recorded = load_identity_history(
            history_path(project.identity_dir, subject)
        )
        recorded_names = sorted(
            {
                name
                for record in (recorded.get("sessions") or {}).values()
                for name in (record.get("patient_name") or [])
                if name
            }
        )
        if recorded_names:
            st.info("Recorded DICOM PatientName: " + ", ".join(recorded_names))
    if session:
        st.caption(f"Configured session: `{session}`")
    elif subject:
        st.info("Choose one of the predefined sessions above.")

    st.markdown("### Data source")
    st.caption(
        "After selecting a subject/session above, drag one session ZIP or the "
        "individual DICOM files to the small-upload box. To drag a whole DICOM "
        "folder, use the dedicated large batch uploader above instead; browser "
        "folder handling is not consistent in the small upload box."
    )
    source = st.radio(
        "Where is the data?",
        ["Browser upload (ZIP or DICOM files)", "Shared DICOM inbox"],
        horizontal=True,
        help=ui_help.resolve_tooltip("control.select_view"),
    )

    uploaded_files = []
    inbox_item = None
    browser_source = source.startswith("Browser")
    if browser_source:
        uploaded_files = st.file_uploader(
            "Drag one session ZIP or DICOM files here",
            accept_multiple_files=True,
            help=(
                ui_help.resolve_tooltip("control.select_input_files")
            ),
        ) or []
        total_size = sum(int(getattr(item, "size", 0) or 0) for item in uploaded_files)
        if uploaded_files:
            st.caption(
                f"Selected {len(uploaded_files)} file(s), "
                f"{total_size / 1024**2:.1f} MB total."
            )
            if len(uploaded_files) > 100 or total_size > 300 * 1024**2:
                st.warning(
                    "Large browser upload detected. For full sessions, use the "
                    "shared DICOM inbox; the browser may time out or fail."
                )
        max_mb = 500
        if total_size > max_mb * 1024**2:
            st.error(
                f"Browser uploads are limited to {max_mb} MB total. "
                "Use the shared DICOM inbox for full sessions."
            )
            uploaded_files = []
    else:
        inbox_items = scan_inbox(project, include_names=is_admin(user))
        if not inbox_items:
            st.info(f"No items found in `{project.dicom_dir}`.")
        else:
            labels = {
                item["item_id"]: (
                    f"{item['display_name']} — {item['file_count']} files — "
                    f"{_fmt_bytes(item['size_bytes'])}"
                )
                for item in inbox_items
            }
            choice = st.selectbox(
                "Inbox item",
                list(labels),
                format_func=lambda key: labels[key],
                help=ui_help.resolve_tooltip("control.select_job"),
            )
            inbox_item = next(item for item in inbox_items if item["item_id"] == choice)

    st.markdown("---")
    selected_record = (
        inventory.get(SessionKey(project.id, subject, session))
        if subject and session
        else None
    )
    target_not_expected = bool(selected_record and selected_record.override_status)
    if target_not_expected:
        st.error(
            f"{subject} / {session} is marked {selected_record.override_status}; "
            "upload is disabled until an administrator restores the session."
        )
    can_start = bool(subject and session) and not target_not_expected
    if browser_source and not uploaded_files:
        can_start = False
    if not browser_source and inbox_item is None:
        can_start = False

    st.caption(ui_help.inline_guidance("side_effect.start_local_ingest"))
    if st.button("Start ingest", type="primary", disabled=not can_start, help=ui_help.resolve_tooltip("side_effect.start_local_ingest")):
        try:
            job_dir = create_job(
                project,
                subject=subject,
                session=session,
                created_by=user.get("username", "unknown"),
                source_kind="browser" if browser_source else "inbox",
            )
        except IngestValidationError as exc:
            # Revalidate at start: an override or registration change may have
            # been written after this page was rendered.
            st.error(str(exc))
            return
        invalidate_session_inventory(project)
        if browser_source and uploaded_files:
            save_uploaded_files(uploaded_files, job_dir)
        elif inbox_item is not None:
            stage_inbox_item(Path(inbox_item["path"]), job_dir)
        start_worker(job_dir)
        try:
            audit_event(
                st.session_state.get("auth_settings") or {},
                "ingest_job_created",
                username=user.get("username", "unknown"),
                project=project.id,
                job_id=job_dir.name,
                subject=subject,
                session=session,
                source=source,
            )
        except Exception:
            pass
        st.session_state["ingest_job_dir"] = str(job_dir)
        st.session_state["ingest_job_id"] = job_dir.name
        st.session_state["ingest_subject"] = subject
        st.rerun()

    job_dir_str = st.session_state.get("ingest_job_dir")
    if job_dir_str and Path(job_dir_str).exists():
        st.markdown("---")
        _job_status_fragment(job_dir_str)
        try:
            current_job = load_job(Path(job_dir_str))
        except Exception:
            current_job = {}
        if current_job.get("status") == "review_ready":
            st.button(
                "Open Review & Commit",
                type="primary",
                key="open_review_from_upload",
                on_click=go_to_ingest_page(
                    "Review & Commit",
                    ingest_review_job=current_job.get("job_id"),
                ),
                    help=ui_help.resolve_tooltip("control.navigate_to_page"),
            )

    # Show recent project jobs if no active job is selected.
    if not job_dir_str:
        jobs = list_jobs(project, limit=10)
        if jobs:
            st.markdown("---")
            st.caption("Latest jobs")
            for job in jobs[:5]:
                st.caption(
                    f"`{job.get('job_id')}` — {job.get('subject')} / "
                    f"{job.get('session')} — {job.get('status')}"
                )
