"""Ingest dashboard and categorized exception work queue."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Dict, Iterable, List
from urllib.parse import urlencode

import streamlit as st

from utils.auth import can_access_project, is_admin, user_role
from utils.dashboard_cache import get_dashboard_snapshot
from utils.dashboard_refresh import metadata_refresh_in_progress
from utils.identity_cases import filter_unresolved_issues
from utils.ingest_inventory_cache import invalidate_session_inventory
from utils.ingest_navigation import go_to_ingest_page, sync_query_param_from_state
from utils.ingest_summary import ACTIVE_STATUSES, COMMITTED_STATUSES
from utils.ingest_validation import IngestValidationError
from utils.ingest_jobs import job_paths, start_worker
from utils.protocol_exceptions import ProtocolExceptionError, accept_protocol_missing
from utils.session_keys import SessionKey
from utils.session_status import (
    SessionStatusError,
    clear_session_override,
    session_overrides,
    set_session_override,
)
from utils.uncommit import UncommitError, apply_uncommit, plan_uncommit
from utils import ui_help  # noqa: E402


CATEGORY_LABELS = {
    "identity": "Identity mismatch",
    "protocol": "Protocol mismatch",
    "integrity": "Data integrity",
    "coverage": "Missing sessions",
}
STATUS_LABELS = {
    "committed": "✅ Committed",
    "review_ready": "🟡 Pending review",
    "created": "⚪ Created",
    "queued": "🔄 Queued",
    "extracting": "🔄 Converting",
    "mapping": "🔄 Mapping",
    "failed": "❌ Failed",
    "inbox": "📥 In inbox",
    "missing": "⚪ Missing",
    "missing_bids": "⚠️ Committed job; BIDS missing",
    "not_expected": "➖ Not expected",
}


def _cache_key(project) -> str:
    return f"ingest_dashboard_summary_{project.id}"


def _severity_label(value: str) -> str:
    return {"fail": "🔴 Fail", "warn": "🟠 Review"}.get(value, value)


def _scope_match(issue: Dict[str, Any], scope: str) -> bool:
    status = str(issue.get("job_status", ""))
    if scope == "Committed":
        return status in COMMITTED_STATUSES
    if scope == "Pending and active":
        return (
            status in ACTIVE_STATUSES
            or status == "failed"
            or issue.get("category") == "coverage"
        )
    return True


def _open_identity_case_from_issue(issue: Dict[str, Any]) -> None:
    """Carry the dashboard's exact identity case into Verify Identity."""

    for param in ("identity_case", "identity_project", "identity_subject", "identity_session"):
        st.query_params.pop(param, None)
    st.session_state.pop("identity_selected_case", None)
    st.session_state["identity_requested_job"] = str(issue.get("job_id") or "")
    st.session_state["identity_requested_subject"] = str(issue.get("subject") or "")
    st.session_state["identity_requested_session"] = str(issue.get("session") or "")
    st.session_state["identity_requested_code"] = str(issue.get("code") or "")
    st.session_state["verify_identity_view_mode"] = "Identity cases"
    go_to_ingest_page("Verify Identity")()


def _request_not_expected(subject: str, session: str) -> None:
    st.session_state["not_expected_pair"] = (subject, session)


def _render_not_expected_panel(project, user) -> None:
    pair = st.session_state.get("not_expected_pair")
    if not pair:
        return
    subject, session = pair
    with st.container(border=True):
        st.markdown(f"#### Mark {subject} / {session} as not expected")
        st.caption(
            "Use this for dropouts or sessions that should not be recovered. "
            "BIDS and DICOM files are not changed. A backup and audit record are written."
        )
        st.info(
            "Clicked this by accident? Choose Cancel before applying. After an "
            "override is applied, only an administrator can undo it. Ask an "
            "administrator to use Dashboard → Not expected / withdrawn sessions → "
            "Restore expected."
        )
        if not is_admin(user):
            st.error("Administrator access is required to change session expectations.")
            st.session_state.pop("not_expected_pair", None)
            return
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        status = st.selectbox(
            "Reason category",
            ["withdrawn", "not_expected", "not_applicable"],
            key="not_expected_status",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        notes = st.text_area(
            "Reason (required)",
            key="not_expected_notes",
            placeholder="Example: Participant dropped out after baseline; no follow-up acquisition is planned.",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        cols = st.columns(2)
        st.caption(ui_help.inline_guidance("gating.accept_not_acquired"))
        if cols[0].button(
            "Apply not-expected status",
            type="primary",
            disabled=not notes.strip(),
            help=ui_help.resolve_tooltip("gating.accept_not_acquired"),
        ):
            try:
                result = set_session_override(
                    project,
                    subject,
                    session,
                    status,
                    notes,
                    str(user.get("username", "unknown")),
                    is_admin=is_admin(user),
                )
                st.session_state["not_expected_notice"] = (
                    f"{subject} / {session} is now {status}. Backup: {result['backup']}"
                )
                st.session_state.pop("not_expected_pair", None)
                st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
                invalidate_session_inventory(project)
                st.rerun()
            except SessionStatusError as exc:
                st.error(str(exc))
        if cols[1].button("Cancel", key="cancel_not_expected", help=ui_help.resolve_tooltip("control.cancel")):
            st.session_state.pop("not_expected_pair", None)
            st.rerun()


def _render_not_expected_restore(project, user) -> None:
    try:
        overrides = session_overrides(project)
    except SessionStatusError as exc:
        st.error(str(exc))
        return
    if not overrides:
        return
    with st.expander(f"Not expected / withdrawn sessions ({len(overrides)})"):
        st.caption(
            "These sessions are excluded from the current missing-session worklist. "
            "Restore only if a new acquisition is actually planned."
        )
        for (subject, session), row in sorted(overrides.items()):
            info, action = st.columns([4, 1])
            info.write(
                f"**{subject} / {session}** — {row['status']}: {row['notes']}"
            )
            st.caption(ui_help.inline_guidance("gating.restore_expected"))
            if action.button(
                "Restore expected",
                key=f"restore_expected_{subject}_{session}",
                disabled=not is_admin(user),
                help=ui_help.resolve_tooltip("gating.restore_expected"),
            ):
                try:
                    result = clear_session_override(
                        project,
                        subject,
                        session,
                        str(user.get("username", "unknown")),
                        is_admin=is_admin(user),
                    )
                    st.session_state["not_expected_notice"] = (
                        f"{subject} / {session} is expected again. "
                        f"Backup: {result['backup']}"
                    )
                    st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
                    invalidate_session_inventory(project)
                    st.rerun()
                except SessionStatusError as exc:
                    st.error(str(exc))


def _request_uncommit(job_id: str) -> None:
    st.session_state["uncommit_job_id"] = job_id
    st.session_state.pop("uncommit_plan", None)


def _render_uncommit_panel(project, user) -> None:
    job_id = str(st.session_state.get("uncommit_job_id", "") or "")
    if not job_id:
        return
    with st.container(border=True):
        st.markdown("#### Uncommit session")
        st.caption(
            "Available to project-authorized RAs, analysts and admins. The session "
            "returns to pending review only after the backup and safety checks below. "
            "Your account and project assignment are re-checked when you apply."
        )
        if not st.session_state.get("uncommit_plan"):
            try:
                st.session_state["uncommit_plan"] = plan_uncommit(project, job_id)
            except UncommitError as exc:
                st.error(str(exc))
                if st.button("Close uncommit panel", help=ui_help.resolve_tooltip("control.close_panel")):
                    st.session_state.pop("uncommit_job_id", None)
                    st.rerun()
                return
        plan = st.session_state["uncommit_plan"]
        st.write(
            f"**{plan['subject']} / {plan['session']}** will return to pending review."
        )
        st.caption(
            f"{plan['file_count']} BIDS files will be moved to a timestamped backup. "
            "The original DICOMs and participant row are preserved."
        )
        st.code(plan["backup_session"], language="text")
        if plan.get("derivatives"):
            st.error(
                "Uncommit is blocked because derivatives reference this session. "
                "Invalidate or review them first."
            )
            for path in plan["derivatives"][:8]:
                st.caption(path)
        if plan.get("workflow_block"):
            st.error("Uncommit is blocked by an active HPC workflow reference.")
        if not plan.get("can_apply"):
            if st.button("Close uncommit panel", help=ui_help.resolve_tooltip("control.close_panel")):
                st.session_state.pop("uncommit_job_id", None)
                st.session_state.pop("uncommit_plan", None)
                st.rerun()
            return
        confirmation = st.text_input(
            "Type UNCOMMIT to confirm", key="uncommit_confirmation",
            help=ui_help.resolve_tooltip("control.type_confirmation"),
        )
        st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
        if st.button(
            "Uncommit to pending review",
            type="primary",
            disabled=confirmation.strip() != "UNCOMMIT",
            help=ui_help.resolve_tooltip("destructive.uncommit_to_review"),
        ):
            try:
                result = apply_uncommit(
                    project,
                    plan,
                    str(user.get("username", "")),
                )
                st.session_state["uncommit_notice"] = (
                    f"Uncommitted {plan['subject']} / {plan['session']}. "
                    f"Backup: {result['backup']}"
                )
                st.session_state.pop("uncommit_job_id", None)
                st.session_state.pop("uncommit_plan", None)
                st.session_state.pop("uncommit_confirmation", None)
                st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
                st.session_state.pop(f"identity_cases_{project.id}", None)
                invalidate_session_inventory(project)
                st.rerun()
            except (UncommitError, OSError) as exc:
                st.error(str(exc))


def _request_remove_upload(job_id: str) -> None:
    st.session_state["remove_upload_job_id"] = job_id
    st.session_state.pop("remove_upload_plan", None)
    st.session_state.pop("remove_upload_error", None)


def _finish_remove_upload(subject: str, session: str, project_id: str) -> None:
    st.session_state.pop("remove_upload_job_id", None)
    st.session_state.pop("remove_upload_plan", None)
    st.session_state.pop("remove_upload_confirmation", None)
    st.session_state.pop(f"ingest_dashboard_summary_{project_id}", None)
    st.session_state.pop(f"identity_cases_{project_id}", None)
    invalidate_session_inventory()
    go_to_ingest_page(
        "Upload DICOM", ingest_subject=subject, ingest_session=session
    )()


def _apply_pending_remove_upload(project, job_dir: Path) -> None:
    from utils.ingest_jobs import cancel_job, load_job

    job = load_job(job_dir)
    cancel_job(job_dir)
    _finish_remove_upload(str(job["subject"]), str(job["session"]), project.id)


def _apply_committed_remove_upload(project, plan: Dict[str, Any], user) -> None:
    from utils.ingest_jobs import update_job

    try:
        apply_uncommit(
            project,
            plan,
            str(user.get("username", "")),
        )
        update_job(
            Path(plan["job_dir"]),
            status="cancelled",
            error="Superseded: remove and upload again.",
        )
    except (UncommitError, OSError) as exc:
        st.session_state["remove_upload_error"] = str(exc)
        return
    _finish_remove_upload(str(plan["subject"]), str(plan["session"]), project.id)


def _render_remove_upload_panel(project, user) -> None:
    job_id = str(st.session_state.get("remove_upload_job_id", "") or "")
    if not job_id:
        return
    from utils.ingest_jobs import list_jobs

    job = next(
        (item for item in list_jobs(project, limit=100000) if item.get("job_id") == job_id),
        None,
    )
    if not job:
        st.error("The selected ingest job no longer exists.")
        st.session_state.pop("remove_upload_job_id", None)
        return
    status = str(job.get("status", ""))
    committed = status in COMMITTED_STATUSES
    with st.container(border=True):
        st.markdown("#### Remove and upload again")
        st.write(f"**{job.get('subject')} / {job.get('session')}**")
        if st.session_state.get("remove_upload_error"):
            st.error(st.session_state.pop("remove_upload_error"))
        plan = None
        can_apply = True
        if committed:
            if not st.session_state.get("remove_upload_plan"):
                try:
                    st.session_state["remove_upload_plan"] = plan_uncommit(project, job_id)
                except UncommitError as exc:
                    st.error(str(exc))
                    can_apply = False
            plan = st.session_state.get("remove_upload_plan")
            if plan:
                st.caption(
                    f"{plan['file_count']} BIDS files will be moved to backup before upload."
                )
                st.code(plan["backup_session"], language="text")
                can_apply = bool(plan.get("can_apply"))
                if plan.get("derivatives"):
                    st.error("Replacement is blocked because derivatives reference this session.")
                if plan.get("workflow_block"):
                    st.error("Replacement is blocked by an active HPC workflow.")
        else:
            st.caption(
                "The pending job will be cancelled. No BIDS files are changed, and the original DICOMs are preserved."
            )
        if can_apply and (not committed or plan):
            confirmation = st.text_input(
                "Type UPLOAD to confirm", key="remove_upload_confirmation",
                help=ui_help.resolve_tooltip("control.type_confirmation"),
            )
            callback = (
                _apply_committed_remove_upload
                if committed
                else _apply_pending_remove_upload
            )
            args = (project, plan, user) if committed else (project, Path(job["_job_dir"]))
            st.caption(ui_help.inline_guidance("destructive.remove_upload"))
            st.button(
                "Remove and prepare new upload",
                type="primary",
                disabled=confirmation.strip() != "UPLOAD",
                on_click=callback,
                args=args,
                help=ui_help.resolve_tooltip("destructive.remove_upload"),
            )
        if st.button("Cancel replacement", key="cancel_remove_upload", help=ui_help.resolve_tooltip("control.cancel")):
            st.session_state.pop("remove_upload_job_id", None)
            st.session_state.pop("remove_upload_plan", None)
            st.rerun()


def _request_protocol_exception(issue: Dict[str, Any]) -> None:
    st.session_state["protocol_exception_issue"] = dict(issue)
    st.session_state.pop("protocol_exception_reason", None)
    st.session_state.pop("protocol_exception_confirmation", None)


def _render_protocol_exception_panel(project, user) -> None:
    issue = st.session_state.get("protocol_exception_issue")
    if not issue:
        return
    if not can_access_project(user, project.id):
        st.session_state.pop("protocol_exception_issue", None)
        st.error("You are not authorized to review protocol deviations in this project.")
        return
    with st.container(border=True):
        st.markdown("#### Accept missing sequence")
        st.write(
            f"**{issue.get('subject')} / {issue.get('session')} · "
            f"{issue.get('sequence')}**"
        )
        st.caption(
            f"Expected {issue.get('expected')}; observed {issue.get('observed')}. "
            "Accept only when the missing acquisition is genuinely unavailable or "
            "intentionally absent. BIDS, DICOMs, and global protocol rules are not changed."
        )
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        st.text_area(
            "Reason (required)",
            key="protocol_exception_reason",
            placeholder="e.g. Second T1w was not acquired during the scan session",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        confirmation = st.text_input(
            "Type ACCEPT to confirm", key="protocol_exception_confirmation",
            help=ui_help.resolve_tooltip("control.type_confirmation"),
        )
        reason = str(st.session_state.get("protocol_exception_reason", "")).strip()
        columns = st.columns(2)
        st.caption(ui_help.inline_guidance("gating.accept_protocol_deviation"))
        if columns[0].button(
            "Accept documented deviation",
            type="primary",
            disabled=not reason or confirmation.strip() != "ACCEPT",
            help=ui_help.resolve_tooltip("gating.accept_protocol_deviation"),
        ):
            try:
                result = accept_protocol_missing(
                    project,
                    issue,
                    reason,
                    str(user.get("username", "") or ""),
                    user_role(user),
                )
                st.session_state["protocol_exception_notice"] = (
                    f"Accepted {result['subject']} / {result['session']} "
                    f"{result['sequence']} as a documented missing acquisition."
                )
                st.session_state.pop("protocol_exception_issue", None)
                st.session_state.pop("protocol_exception_reason", None)
                st.session_state.pop("protocol_exception_confirmation", None)
                st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
                invalidate_session_inventory(project)
                st.rerun()
            except ProtocolExceptionError as exc:
                st.error(str(exc))
        if columns[1].button("Cancel protocol acceptance", help=ui_help.resolve_tooltip("control.cancel")):
            st.session_state.pop("protocol_exception_issue", None)
            st.rerun()


def _source_available(job_dir: Path) -> bool:
    paths = job_paths(Path(job_dir))
    return (paths["source"] / "inbox").exists() or (paths["source"] / "upload.zip").exists()


def _retry_ingest_job(project, job_dir: Path) -> None:
    job_id = job_dir.name
    try:
        start_worker(job_dir)
    except Exception as exc:
        st.session_state["retry_notice"] = f"Re-ingest could not start: {exc}"
        return
    st.session_state["retry_notice"] = f"Re-ingest started for {job_id}."
    invalidate_session_inventory(project)
    go_to_ingest_page("Jobs & History", ingest_history_job=job_id)()


def _open_identity_compare(issue: Dict[str, Any]) -> None:
    subject = str(issue.get("subject", ""))
    job_id = str(issue.get("job_id", "") or "")
    st.session_state["identity_compare_subject"] = subject
    st.session_state["identity_compare_session"] = str(issue.get("session", ""))
    st.session_state["identity_compare_job_id"] = job_id
    st.session_state["identity_compare_reset_pending"] = True
    st.session_state["verify_identity_view_mode"] = "Interactive series comparison"
    source_kind = "Ingest job" if job_id else "BIDS"
    st.session_state["verify_A_kind"] = source_kind
    st.session_state["verify_B_kind"] = source_kind
    go_to_ingest_page("Verify Identity")()


def _open_resolved_identity_history() -> None:
    for param in ("identity_case", "identity_project", "identity_subject", "identity_session"):
        st.query_params.pop(param, None)
    st.session_state.pop("identity_selected_case", None)
    st.session_state["verify_identity_view_mode"] = "Identity cases"
    st.session_state["identity_case_status_filter"] = "Resolved"
    go_to_ingest_page("Verify Identity")()


def _open_next_issue(issue: Dict[str, Any]) -> None:
    """Open the safest relevant workspace for the first filtered issue."""

    category = str(issue.get("category", ""))
    job_id = str(issue.get("job_id", "") or "")
    status = str(issue.get("job_status", ""))
    if category == "identity":
        _open_identity_case_from_issue(issue)
    elif category == "coverage":
        go_to_ingest_page(
            "Upload DICOM",
            ingest_subject=str(issue.get("subject", "")),
            ingest_session=str(issue.get("session", "")),
        )()
    elif category == "protocol":
        _open_protocol_review(issue)
    elif job_id and status in COMMITTED_STATUSES | ACTIVE_STATUSES:
        go_to_ingest_page("Review & Commit", ingest_review_job=job_id)()
    elif job_id:
        go_to_ingest_page("Jobs & History", ingest_history_job=job_id)()
    else:
        go_to_ingest_page("Jobs & History")()


def _cancel_recent_job(project, job_dir: Path) -> None:
    from utils.ingest_jobs import cancel_job

    cancel_job(job_dir)
    invalidate_session_inventory(project)
    st.session_state["retry_notice"] = f"Cancelled {job_dir.name}."
    st.session_state["dashboard_section"] = "Recent jobs"
    st.query_params["dashboard_section"] = "Recent jobs"


def _download_job_log(job_dir: Path, key_suffix: str) -> None:
    log_path = job_paths(Path(job_dir))["logs"] / "worker.log"
    if not log_path.exists():
        return
    job_dir = Path(job_dir)
    st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
    st.download_button(
        "Download log",
        data=log_path.read_bytes(),
        file_name=f"{job_dir.name}_worker.log",
        mime="text/plain",
        key=f"dashboard_download_log_{key_suffix}",
        use_container_width=True,
        help=ui_help.resolve_tooltip("side_effect.download_to_local"),
    )


def _copy_session_link(issue: Dict[str, Any], key_suffix: str) -> None:
    """Reveal a project-scoped session/finding URL that is always copyable."""

    if issue.get("category") == "coverage":
        return
    params = {
        "ingest_page": (
            "Verify Identity"
            if issue.get("category") == "identity"
            else "Review & Commit"
        )
    }
    if issue.get("category") == "identity":
        params.update(
            {
                "identity_project": str(issue.get("project_id", "")),
                "identity_subject": str(issue.get("subject", "")),
                "identity_session": str(issue.get("session", "")),
            }
        )
    else:
        params.update(
            {
                "review_project": str(issue.get("project_id", "")),
                "review_subject": str(issue.get("subject", "")),
                "review_session": str(issue.get("session", "")),
            }
        )
        if issue.get("job_id"):
            params["review_job"] = str(issue["job_id"])
        if issue.get("category") == "protocol":
            params["review_code"] = str(issue.get("code", ""))
            params["review_sequence"] = str(issue.get("sequence", ""))
    relative_url = "/?" + urlencode(params)
    origin = ""
    try:
        headers = st.context.headers
        origin = str(headers.get("origin", "") or "").rstrip("/")
        host = str(headers.get("host", "") or "")
        scheme = str(
            headers.get("x-forwarded-proto", "")
            or headers.get("x-forwarded-protocol", "")
            or "http"
        ).split(",")[0].strip()
        if not origin and host:
            origin = f"{scheme}://{host}"
    except Exception:
        origin = ""
    url = origin + relative_url if origin else relative_url
    with st.popover("Copy session link", use_container_width=True):
        st.text_input(
            "Select and copy this session/finding link",
            value=url,
            key=f"copy_session_url_{key_suffix}",
            help=ui_help.resolve_tooltip("control.copy_link"),
        )
        st.caption("Use Ctrl+C or the browser's copy action. No imaging data is copied.")


def _open_protocol_review(issue: Dict[str, Any]) -> None:
    """Open the exact protocol session with its finding and sequence in focus."""

    project_id = str(issue.get("project_id", ""))
    key = SessionKey(
        project_id,
        str(issue.get("subject", "")),
        str(issue.get("session", "")),
    )
    job_id = str(issue.get("job_id", "") or "")
    if job_id:
        go_to_ingest_page("Review & Commit", ingest_review_job=job_id)()
    else:
        st.session_state.pop("ingest_review_job", None)
        st.query_params.pop("review_job", None)
        go_to_ingest_page("Review & Commit")()
    st.session_state["ingest_review_key"] = key
    st.session_state["ingest_review_pair"] = key.pair
    st.query_params["review_project"] = key.project_id
    st.query_params["review_subject"] = key.subject
    st.query_params["review_session"] = key.session
    st.query_params["review_code"] = str(issue.get("code", ""))
    st.query_params["review_sequence"] = str(issue.get("sequence", ""))


def _open_issue(project, issue: Dict[str, Any], key_suffix: str) -> None:
    subject = issue.get("subject", "")
    session = issue.get("session", "")
    job_id = str(issue.get("job_id", "") or "")
    status = str(issue.get("job_status", ""))
    if job_id and status in COMMITTED_STATUSES | ACTIVE_STATUSES:
        st.button(
            (
                "Review & resolve protocol"
                if issue.get("category") == "protocol"
                else "Open Review & Commit"
            ),
            key=f"dashboard_review_{key_suffix}",
            use_container_width=True,
            on_click=(
                _open_protocol_review
                if issue.get("category") == "protocol"
                else go_to_ingest_page(
                    "Review & Commit", ingest_review_job=job_id
                )
            ),
            args=(issue,) if issue.get("category") == "protocol" else (),
            help=ui_help.resolve_tooltip("control.open_record"),
        )
    elif issue.get("category") == "protocol" and not job_id:
        st.button(
            "Review & resolve protocol",
            key=f"dashboard_review_{key_suffix}",
            use_container_width=True,
            on_click=_open_protocol_review,
            args=(issue,),
            help=ui_help.resolve_tooltip("control.open_record"),
        )
    elif job_id and status == "failed":
        st.button(
            "Open job log",
            key=f"dashboard_log_{key_suffix}",
            use_container_width=True,
            on_click=go_to_ingest_page(
                "Jobs & History", ingest_history_job=job_id
            ),
                help=ui_help.resolve_tooltip("control.open_record"),
        )
        user = st.session_state.get("current_user") or {}
        source_ok = bool(issue.get("job_dir")) and _source_available(Path(issue["job_dir"]))
        st.button(
            "Re-ingest" if is_admin(user) else "Re-ingest (admin required)",
            key=f"dashboard_retry_{key_suffix}",
            use_container_width=True,
            disabled=(not is_admin(user)) or (not source_ok),
            on_click=_retry_ingest_job,
            args=(project, Path(issue["job_dir"])),
            help=ui_help.resolve_tooltip("control.retry"),
        )
        if not source_ok:
            st.caption("Source unavailable; use Remove & upload again instead.")
        if issue.get("job_dir"):
            _download_job_log(Path(issue["job_dir"]), key_suffix)
    elif issue.get("category") == "coverage":
        if status == "missing":
            st.button(
                "Prepare upload",
                key=f"dashboard_upload_{key_suffix}",
                use_container_width=True,
                on_click=go_to_ingest_page(
                    "Upload DICOM", ingest_subject=subject, ingest_session=session
                ),
                    help=ui_help.resolve_tooltip("control.navigate_to_page"),
            )
            st.caption(ui_help.inline_guidance("gating.accept_not_acquired"))
            st.button(
                "Not expected (dropout)",
                key=f"dashboard_not_expected_{key_suffix}",
                use_container_width=True,
                help=ui_help.resolve_tooltip("gating.accept_not_acquired"),
                on_click=_request_not_expected,
                args=(subject, session),
            )
        else:
            st.button(
                "Prepare upload",
                key=f"dashboard_upload_{key_suffix}",
                use_container_width=True,
                on_click=go_to_ingest_page(
                    "Upload DICOM", ingest_subject=subject, ingest_session=session
                ),
                    help=ui_help.resolve_tooltip("control.navigate_to_page"),
            )
    if issue.get("category") == "protocol":
        st.button(
            "Open Protocol Rules",
            key=f"dashboard_protocol_rules_{key_suffix}",
            use_container_width=True,
            on_click=go_to_ingest_page("MRI Protocol"),
            help=ui_help.resolve_tooltip("control.open_record"),
        )
        if (
            issue.get("code") == "protocol_series_missing"
            and (
                status in COMMITTED_STATUSES
                or any(
                    related in COMMITTED_STATUSES
                    for related in issue.get("related_statuses", [])
                )
            )
            and (Path(project.bids_dir) / str(subject) / str(session)).is_dir()
        ):
            st.caption(ui_help.inline_guidance("gating.accept_not_acquired"))
            st.button(
                "Accept as not acquired",
                key=f"dashboard_accept_protocol_{key_suffix}",
                use_container_width=True,
                on_click=_request_protocol_exception,
                args=(issue,),
                help=ui_help.resolve_tooltip("gating.accept_not_acquired"),
            )
    if (
        issue.get("category") == "identity"
        and status in COMMITTED_STATUSES
        and job_id
    ):
        user = st.session_state.get("current_user") or {}
        st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
        st.button(
            "Uncommit",
            key=f"dashboard_uncommit_{key_suffix}",
            use_container_width=True,
            on_click=_request_uncommit,
            args=(job_id,),
            help=ui_help.resolve_tooltip("destructive.uncommit_to_review"),
        )
    if (
        issue.get("category") in ("identity", "integrity")
        and job_id
        and (status in COMMITTED_STATUSES or status in ACTIVE_STATUSES or status == "failed")
    ):
        st.caption(ui_help.inline_guidance("destructive.remove_upload"))
        st.button(
            "Remove & upload again",
            key=f"dashboard_replace_{key_suffix}",
            use_container_width=True,
            on_click=_request_remove_upload,
            args=(job_id,),
            help=ui_help.resolve_tooltip("destructive.remove_upload"),
        )
    if issue.get("category") == "identity":
        st.button(
            "Open Identity Review",
            key=f"dashboard_identity_review_{key_suffix}",
            use_container_width=True,
            on_click=_open_identity_case_from_issue,
            args=(issue,),
            help=ui_help.resolve_tooltip("control.open_record"),
        )
        st.button(
            "Compare T1w",
            key=f"dashboard_compare_t1_{key_suffix}",
            use_container_width=True,
            on_click=_open_identity_compare,
            args=(issue,),
            help=ui_help.resolve_tooltip("control.open_record"),
        )
    _copy_session_link(issue, key_suffix)


def _render_issue(project, issue: Dict[str, Any], key_suffix: str) -> None:
    with st.container(border=True):
        content, action = st.columns([5, 1])
        with content:
            sequence = f" · `{issue['sequence']}`" if issue.get("sequence") else ""
            st.markdown(
                f"**{issue.get('subject')} / {issue.get('session')}**{sequence}  \n"
                f"{_severity_label(str(issue.get('severity', '')))} · "
                f"`{issue.get('code')}` · {STATUS_LABELS.get(issue.get('job_status'), issue.get('job_status'))}"
            )
            st.write(str(issue.get("message", "")))
            if len(issue.get("related_statuses") or []) > 1:
                st.caption(
                    "Sources: "
                    + " + ".join(
                        STATUS_LABELS.get(status, status)
                        for status in issue["related_statuses"]
                    )
                )
            patient_name_sessions = dict(issue.get("reference_patient_names") or {})
            if issue.get("patient_names"):
                patient_name_sessions[str(issue.get("session", ""))] = list(
                    issue["patient_names"]
                )
            patient_name_sessions = {
                name_session: names
                for name_session, names in patient_name_sessions.items()
                if names
            }
            if patient_name_sessions:
                st.markdown("**DICOM PatientName by session**")
                for name_session, names in sorted(patient_name_sessions.items()):
                    st.markdown(f"- **{name_session}**: {', '.join(names)}")
            details = []
            if issue.get("expected") not in (None, ""):
                details.append(f"Expected: `{issue['expected']}`")
            if issue.get("observed") not in (None, ""):
                details.append(f"Observed: `{issue['observed']}`")
            if issue.get("target"):
                details.append(f"Target: `{issue['target']}`")
            if details:
                st.caption(" · ".join(details))
        with action:
            _open_issue(project, issue, key_suffix)


def _render_category(
    project,
    issues: List[Dict[str, Any]],
    category: str,
    group_by_sequence: bool = False,
) -> None:
    selected = [issue for issue in issues if issue.get("category") == category]
    if not selected:
        st.success("No items in this category for the current filters.")
        return
    st.caption(
        f"{len(selected)} issue(s) affecting "
        f"{len({(i['subject'], i['session']) for i in selected})} session(s)."
    )
    if group_by_sequence:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for issue in selected:
            groups.setdefault(issue.get("sequence") or "Series completeness", []).append(issue)
        for sequence, items in sorted(groups.items()):
            st.markdown(f"#### {sequence}")
            for index, issue in enumerate(items):
                _render_issue(project, issue, f"{category}_{sequence}_{index}")
    else:
        for index, issue in enumerate(selected):
            _render_issue(project, issue, f"{category}_{index}")


def _coverage_table(rows: Iterable[Dict[str, Any]], show_all: bool) -> None:
    display = []
    for row in rows:
        if not show_all and row.get("status") in ("committed", "not_expected"):
            continue
        display.append(
            {
                "Subject": row.get("subject"),
                "Session": row.get("session"),
                "Status": STATUS_LABELS.get(row.get("status"), row.get("status")),
                "Inbox files": str(row.get("inbox_files") or ""),
                "Notes": row.get("notes") or "",
            }
        )
    if not display:
        st.success("No session-coverage items for the current view.")
    else:
        st.dataframe(display, use_container_width=True, hide_index=True)


def _csv_export(issues: List[Dict[str, Any]]) -> bytes:
    output = io.StringIO()
    fields = [
        "project_id", "subject", "session", "category", "severity", "code",
        "sequence", "job_status", "job_id", "message", "expected", "observed",
        "target",
    ]
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for issue in issues:
        writer.writerow({key: issue.get(key, "") for key in fields})
    return output.getvalue().encode("utf-8")


def _render_recent_job(project, job: Dict[str, Any], index: int) -> None:
    status = str(job.get("status", "unknown"))
    job_id = str(job.get("job_id", ""))
    job_dir = Path(job["_job_dir"])
    icon = {
        "review_ready": "🟡",
        "committed": "✅",
        "completed": "✅",
        "failed": "❌",
        "cancelled": "⚪",
    }.get(status, "🔄")
    with st.container(border=True):
        info, action = st.columns([4, 2])
        with info:
            st.markdown(
                f"{icon} **{job_id}** — `{job.get('subject')}` / "
                f"`{job.get('session')}` — {status}"
            )
            if job.get("error"):
                st.caption(str(job["error"])[:300])
        with action:
            if status in COMMITTED_STATUSES | {"review_ready"}:
                st.button(
                    "Open Review & Commit",
                    key=f"recent_review_{index}_{job_id}",
                    use_container_width=True,
                    on_click=go_to_ingest_page(
                        "Review & Commit", ingest_review_job=job_id
                    ),
                        help=ui_help.resolve_tooltip("control.navigate_to_page"),
                )
            if status == "failed":
                st.button(
                    "Open job log",
                    key=f"recent_log_{index}_{job_id}",
                    use_container_width=True,
                    on_click=go_to_ingest_page(
                        "Jobs & History", ingest_history_job=job_id
                    ),
                        help=ui_help.resolve_tooltip("control.open_record"),
                )
                user = st.session_state.get("current_user") or {}
                source_ok = _source_available(job_dir)
                st.button(
                    "Re-ingest" if is_admin(user) else "Re-ingest (admin required)",
                    key=f"recent_retry_{index}_{job_id}",
                    use_container_width=True,
                    disabled=(not is_admin(user)) or (not source_ok),
                    on_click=_retry_ingest_job,
                    args=(project, job_dir),
                    help=ui_help.resolve_tooltip("control.retry"),
                )
            if status in ("created", "queued", "extracting", "mapping"):
                user = st.session_state.get("current_user") or {}
                st.caption(ui_help.inline_guidance("destructive.cancel_job"))
                st.button(
                    "Cancel job" if is_admin(user) else "Cancel job (admin required)",
                    key=f"recent_cancel_{index}_{job_id}",
                    use_container_width=True,
                    disabled=not is_admin(user),
                    on_click=_cancel_recent_job,
                    args=(project, job_dir),
                    help=ui_help.resolve_tooltip("destructive.cancel_job"),
                )
            _download_job_log(job_dir, f"recent_{index}_{job_id}")


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header(f"📥 DICOM Ingest — {project.label}")
    st.caption(
        "Upload scanner DICOMs, review the automatic BIDS mapping, inspect image "
        "previews, and resolve identity, protocol, and session-coverage issues."
    )

    cache_key = _cache_key(project)
    rescan = st.button(
        "🔄 Rescan all checks",
        help=(
            ui_help.resolve_tooltip("control.rescan")
        ),
    )
    try:
        if rescan or cache_key not in st.session_state:
            with st.spinner("Building the ingest exception summary…"):
                inventory, summary = get_dashboard_snapshot(project, rescan=rescan)
        else:
            inventory, summary = get_dashboard_snapshot(project)
        st.session_state[cache_key] = summary
    except (IngestValidationError, ProtocolExceptionError) as exc:
        st.error(str(exc))
        return

    bids_records = [record for record in inventory if record.bids_present]
    subjects = {record.subject for record in bids_records}
    active = [
        record.representative_live
        for record in inventory
        if record.representative_live is not None
        and record.representative_live.status in ACTIVE_STATUSES
    ]
    inbox_count = int(summary.get("inbox_count", 0))
    jobs = summary.get("recent_jobs", [])

    cols = st.columns(4)
    cols[0].metric("Subjects with BIDS", len(subjects))
    cols[1].metric("BIDS sessions", len(bids_records))
    cols[2].metric("Inbox items", inbox_count)
    cols[3].metric("Active sessions", len(active))

    st.markdown("### Checks requiring attention")
    st.caption(
        f"Last scan: {summary.get('generated_at', 'unknown')}. "
        "Protocol issues are review findings; existing commit gates are unchanged."
    )
    if not summary.get("input_signature_stable", True):
        st.warning(
            "Project metadata changed during this scan. The findings are usable, "
            "but reload or Rescan to reconcile the latest changes."
        )
    if summary.get("rescan_pending"):
        st.warning(
            "A metadata refresh is already running. The current snapshot remains "
            "usable; try Rescan again shortly."
        )
    if summary.get("index_rebuilt"):
        st.success("The disposable metadata index was rebuilt successfully.")
    if metadata_refresh_in_progress(project):
        st.caption(
            "A background metadata refresh is running; the current snapshot remains usable."
        )
    if st.session_state.get("uncommit_notice"):
        st.success(st.session_state.pop("uncommit_notice"))
    if st.session_state.get("retry_notice"):
        st.info(st.session_state.pop("retry_notice"))
    if st.session_state.get("not_expected_notice"):
        st.success(st.session_state.pop("not_expected_notice"))
    if st.session_state.get("protocol_exception_notice"):
        st.success(st.session_state.pop("protocol_exception_notice"))
    _render_uncommit_panel(project, user)
    _render_remove_upload_panel(project, user)
    _render_not_expected_panel(project, user)
    _render_not_expected_restore(project, user)
    _render_protocol_exception_panel(project, user)

    filter_cols = st.columns([2, 2, 3])
    scope = filter_cols[0].selectbox(
        "Scope", ["All issues", "Pending and active", "Committed"], index=0,
        help=ui_help.resolve_tooltip("control.filter_list"),
    )
    severities = filter_cols[1].multiselect(
        "Severity", ["fail", "warn"], default=["fail", "warn"],
        format_func=lambda value: _severity_label(value),
        help=ui_help.resolve_tooltip("control.filter_list"),
    )
    query = filter_cols[2].text_input("Subject/session search", placeholder="e.g. 017 or ses-02", help=ui_help.resolve_tooltip("control.filter_list"))

    current_issues = filter_unresolved_issues(
        project, summary.get("issues", []), summary=summary
    )
    issues = [
        issue for issue in current_issues
        if _scope_match(issue, scope)
        and issue.get("severity") in severities
        and (
            not query.strip()
            or query.strip().lower() in f"{issue.get('subject')} {issue.get('session')}".lower()
        )
    ]

    metric_cols = st.columns(5)
    metric_cols[0].metric(
        "Affected sessions",
        len({(issue["subject"], issue["session"]) for issue in issues}),
    )
    for column, category in zip(metric_cols[1:], ("coverage", "identity", "protocol", "integrity")):
        selected = [issue for issue in issues if issue.get("category") == category]
        column.metric(CATEGORY_LABELS[category], len(selected))

    if is_admin(user):
        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
        st.download_button(
            "Export current issues as CSV",
            data=_csv_export(issues),
            file_name=f"{project.id}_ingest_issues.csv",
            mime="text/csv",
            help=ui_help.resolve_tooltip("side_effect.download_to_local"),
        )
        st.caption(
            "The CSV contains current findings only. Accepted missing sequences "
            "remain available under Protocol mismatch history."
        )

    section_options = [
        "Missing sessions", "Identity mismatch", "Protocol mismatch", "Data integrity",
        "Recent jobs",
    ]
    requested_section = st.query_params.get("dashboard_section", "")
    if requested_section in section_options:
        st.session_state["dashboard_section"] = requested_section
    if st.session_state.get("dashboard_section") not in section_options:
        st.session_state["dashboard_section"] = "Missing sessions"
    section = st.radio(
        "Dashboard section",
        section_options,
        horizontal=True,
        key="dashboard_section",
        on_change=_sync_dashboard_section_query,
            help=ui_help.resolve_tooltip("control.select_view"),
    )
    if section in CATEGORY_LABELS.values():
        next_issue = next(
            (
                issue for issue in issues
                if CATEGORY_LABELS.get(issue.get("category")) == section
            ),
            None,
        )
        if next_issue:
            st.button(
                "Open next pending review →",
                key=f"dashboard_next_issue_{section}",
                type="primary",
                on_click=_open_next_issue,
                args=(next_issue,),
                help=ui_help.resolve_tooltip("control.open_record"),
            )
    if section == "Identity mismatch":
        st.button(
            "Resolved history",
            key="dashboard_resolved_identity_history",
            on_click=_open_resolved_identity_history,
            help=ui_help.resolve_tooltip("control.toggle_display"),
        )
    if section == "Missing sessions":
        st.caption(
            "Missing means the session is expected but has no DICOM inbox item, active job, "
            "or committed BIDS directory. Withdrawn/not-expected sessions are configured in "
            "derivatives/qc/session_status.tsv."
        )
        _render_category(project, issues, "coverage")
        with st.expander("Full subject/session coverage"):
            show_all = st.checkbox("Include committed and not-expected sessions", value=False, help=ui_help.resolve_tooltip("control.toggle_display"))
            _coverage_table(summary.get("coverage", []), show_all)
        source_rows = summary.get("missing_dicom_sources", [])
        with st.expander(f"BIDS sessions without a DICOM source ({len(source_rows)})"):
            if source_rows:
                st.dataframe(source_rows, use_container_width=True, hide_index=True)
            else:
                st.success("Every committed BIDS session has an available DICOM source.")
    elif section == "Identity mismatch":
        _render_category(project, issues, "identity")
    elif section == "Protocol mismatch":
        _render_category(project, issues, "protocol", group_by_sequence=True)
        protocol_history = summary.get("protocol_exceptions", [])
        with st.expander(f"Accepted missing sequences ({len(protocol_history)})"):
            st.caption(
                "Accepted deviations are not deleted findings. They apply only to "
                "the recorded sequence and expected/observed values; changed evidence "
                "reopens the current finding."
            )
            if protocol_history:
                state_labels = {
                    "accepted": "Accepted",
                    "evidence_changed": "Evidence changed — review again",
                    "not_current": "No current finding",
                }
                st.dataframe(
                    [
                        {
                            "Subject": row["participant_id"],
                            "Session": row["session_id"],
                            "Sequence": row["sequence"],
                            "Expected": row["expected"],
                            "Observed": row["observed"],
                            "Reason": row["reason"],
                            "Actor": row["actor"],
                            "Role": row["role"],
                            "Updated": row["updated_at"],
                            "State": state_labels.get(row["state"], row["state"]),
                        }
                        for row in protocol_history
                    ],
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.info("No protocol deviations have been accepted.")
    elif section == "Data integrity":
        _render_category(project, issues, "integrity")
    elif section == "Recent jobs":
        st.markdown("### Recent jobs")
        if not jobs:
            st.info("No ingest jobs yet.")
        else:
            for index, job in enumerate(jobs[:10]):
                _render_recent_job(project, job, index)

    with st.expander("Configured paths"):
        st.code(
            "\n".join(
                [
                    f"BIDS:     {project.bids_dir}",
                    f"DICOM:    {project.dicom_dir}",
                    f"Staging:  {project.ingest_dir}",
                    f"Rules:    {project.rules_path}",
                ]
            ),
            language="text",
        )


def _sync_dashboard_section_query() -> None:
    sync_query_param_from_state("dashboard_section")
