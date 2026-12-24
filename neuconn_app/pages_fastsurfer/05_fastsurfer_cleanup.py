"""FastSurfer cleanup: staging-only removal after a verified download.

Only two remote shapes are ever removable: the run staging directory
``<work>/fastsurfer/staging/<spec_hash>`` and a per-session preparation
directory ``.fastsurfer_t1_prep``.  The original BIDS tree, the remote
FastSurfer subject outputs and the local verified downloads are never touched.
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
from utils.fastsurfer_approvals import MIN_REASON_LENGTH
from utils.fastsurfer_run_service import (
    clear_stuck_cleaning_flag,
    execute_cleanup,
    load_run,
    preview_cleanup,
)
from utils.fastsurfer_workflow import roster_session_keys
from utils.projects import auth_settings

_TARGET_KINDS = ["staging", "t1prep"]
_STAGES = ["surf", "seg"]


# ---------------------------------------------------------------------------
# Context and handlers (no widgets)
# ---------------------------------------------------------------------------


def _context():
    project = st.session_state.get("active_project_obj")
    config = st.session_state.get("config") or {}
    user = st.session_state.get("current_user")
    username = ui.session_username(user)
    try:
        auth = auth_settings()
    except Exception:  # noqa: BLE001 - an unreadable registry denies every action
        auth = {}
    return project, config, username, auth


def _reason_ok(reason: str) -> bool:
    return len(str(reason or "").strip()) >= MIN_REASON_LENGTH


def _attempt_ids(run, session_id):
    ids = []
    for record in run.state.submissions:
        if record.task_key.startswith(f"{session_id}/") and record.attempt_id not in ids:
            ids.append(record.attempt_id)
    for task in run.state.tasks:
        if task.task_key.startswith(f"{session_id}/") and task.attempt_id not in ids:
            ids.append(task.attempt_id)
    default = run.meta.get("default_attempt")
    if isinstance(default, dict):
        attempt_id = str(default.get("attempt_id") or "")
        if attempt_id and attempt_id not in ids:
            ids.append(attempt_id)
    if not ids:
        ids.append("a01")
    return ids


def _default_marker(project, config, spec_hash, session_id, attempt_id, stage):
    try:
        return ui.find_download_verified_path(
            project, config, spec_hash, f"{session_id}/{stage}", attempt_id
        )
    except Exception:  # noqa: BLE001 - an unknown run yields no default path
        return ""


def _preview(project, config, spec_hash, values, auth, username):
    try:
        result = preview_cleanup(
            project,
            config,
            spec_hash,
            target_kind=values["target_kind"],
            session_id=values["session_id"],
            attempt_id=values["attempt_id"],
            download_verified_path=values["download_verified_path"],
            cleanup_id=values["cleanup_id"],
            token=values["token"],
            approval_id=values["approval_id"],
            reason=values["reason"],
            auth=auth,
            username=username,
        )
        return {"ok": True, "result": result, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "result": None, "message": ui.safe_error_text(exc)}


def _execute(project, config, spec_hash, values, auth, username):
    try:
        with ui.open_hpc_connection(config) as connection:
            result = execute_cleanup(
                connection,
                project,
                config,
                spec_hash,
                target_kind=values["target_kind"],
                session_id=values["session_id"],
                attempt_id=values["attempt_id"],
                download_verified_path=values["download_verified_path"],
                cleanup_id=values["cleanup_id"],
                token=values["token"],
                approval_id=values["approval_id"],
                reason=values["reason"],
                auth=auth,
                username=username,
            )
        return {"ok": True, "result": result, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "result": None, "message": ui.safe_error_text(exc)}


def _reset_cleaning(project, spec_hash, auth, username, approval_id, reason):
    try:
        payload = clear_stuck_cleaning_flag(
            project,
            spec_hash,
            reason=reason,
            approval_id=approval_id,
            auth=auth,
            username=username,
        )
        return {
            "ok": True,
            "message": "Cleaning flag cleared."
            if payload.get("cleared")
            else "No stuck cleaning flag was set.",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render() -> None:
    """Render the FastSurfer cleanup page."""

    st.title("FastSurfer Cleanup")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config, username, auth = _context()
    if project is None:
        st.warning("No active project is selected, so no cleanup can be offered.")
        return

    st.markdown(
        "What a cleanup removes: only the remote run staging directory "
        "`<work>/fastsurfer/staging/<spec_hash>` or one per-session preparation "
        "directory `.fastsurfer_t1_prep`.\n\n"
        "What it never removes: the original BIDS tree, the remote FastSurfer "
        "subject outputs and the local verified downloads.\n\n"
        "A verified `DOWNLOAD_VERIFIED.json` marker for the exact session and "
        "attempt is required first, the remote lock and the preparation lock are "
        "probed, and execution is administrator-only. A T1 preparation cleanup "
        "means the T1 average must be prepared again before the next run."
    )

    mapping, labels = ui.run_selector_labels(project)
    if not labels:
        st.info("No local FastSurfer run exists yet.")
        return

    current = st.session_state.get(ui.SESSION_KEY_SPEC_HASH)
    index = 0
    for position, label in enumerate(labels):
        if mapping[label] == current:
            index = position
            break
    selected = st.selectbox(
        "Select run for workflow pages",
        labels,
        index=index,
        key="fs_cl_run_sel",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    spec_hash = mapping[selected]
    st.session_state[ui.SESSION_KEY_SPEC_HASH] = spec_hash

    try:
        run = load_run(project, spec_hash)
    except Exception as exc:  # noqa: BLE001 - a broken run is displayed
        st.warning(ui.safe_error_text(exc))
        return

    if run.meta.get("cleaning"):
        st.warning(
            "A staging cleanup is recorded as in progress for this run; no new "
            "cleanup is started until it is cleared."
        )

    sessions = list(roster_session_keys(run.spec))
    if not sessions:
        st.info("This run has no session.")
        return

    target_kind = st.selectbox(
        "Select target kind",
        _TARGET_KINDS,
        key="fs_cl_kind",
        help=ui_help.resolve_tooltip("control.select_action_scope"),
    )
    session_id = st.selectbox(
        "Select session for removal",
        sessions,
        key="fs_cl_session",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    attempt_id = st.selectbox(
        "Select attempt for removal",
        _attempt_ids(run, session_id),
        key="fs_cl_attempt",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    stage = st.selectbox(
        "Select stage for marker path",
        _STAGES,
        key="fs_cl_stage",
        help=ui_help.resolve_tooltip("control.select_action_scope"),
    )

    if st.session_state.get("fs_cl_ref_kind") != target_kind or not st.session_state.get(
        "fs_cl_ref"
    ):
        st.session_state["fs_cl_ref"] = ui.new_cleanup_id(target_kind)
        st.session_state["fs_cl_ref_kind"] = target_kind

    if st.button(
        "Generate new reference id",
        key="fs_cl_ref_btn",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    ):
        st.session_state["fs_cl_ref"] = ui.new_cleanup_id(target_kind)

    cleanup_id = st.text_input(
        "Removal reference id",
        key="fs_cl_ref",
        help=ui_help.resolve_tooltip("control.set_job_option"),
    )
    st.code(f"CLEANUP {cleanup_id}", language="text")

    if st.button(
        "Use default marker path",
        key="fs_cl_marker_btn",
        help=ui_help.resolve_tooltip("control.display_derived_path"),
    ):
        st.session_state["fs_cl_marker"] = _default_marker(
            project, config, spec_hash, session_id, attempt_id, stage
        )

    marker_path = st.text_input(
        "Marker file path",
        key="fs_cl_marker",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    approval_id = st.text_input(
        "Approval reference value",
        key="fs_cl_approval",
        help=ui_help.resolve_tooltip("control.set_job_option"),
    )
    reason = st.text_area(
        "Action decision reason",
        key="fs_cl_reason",
        help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
    )
    token = st.text_input(
        "Confirmation text",
        key="fs_cl_token",
        help=ui_help.resolve_tooltip("control.enter_pattern"),
    )

    values = {
        "target_kind": target_kind,
        "session_id": session_id,
        "attempt_id": attempt_id,
        "download_verified_path": marker_path,
        "cleanup_id": cleanup_id,
        "token": token,
        "approval_id": approval_id,
        "reason": reason,
    }
    st.caption(
        "Cleanup preview and execution are administrator-only and require a "
        "cleanup approval id and a reason of at least 10 characters."
    )

    signature = ui.cleanup_preview_signature(spec_hash=spec_hash, **values)

    if st.button(
        "Preview staging removal plan",
        key="fs_cl_prev_btn",
        help=ui_help.resolve_tooltip("control.preview"),
    ):
        result = _preview(project, config, spec_hash, values, auth, username)
        if result["ok"]:
            st.session_state["fs_cleanup_preview_ok"] = signature
            st.success("Local checks passed (preview only — no remote command ran).")
            st.code(result["result"].command, language="bash")
        else:
            st.session_state["fs_cleanup_preview_ok"] = None
            st.warning(result["message"])

    # Re-read after the preview handler so a successful preview enables the
    # execute control within the same rerun.
    preview_ok = st.session_state.get("fs_cleanup_preview_ok") == signature

    if st.button(
        "Clean up HPC work files",
        key="fs_cl_exec_btn",
        disabled=not preview_ok,
        help=ui_help.resolve_tooltip("destructive.remove_remote_files"),
    ):
        if not _reason_ok(reason):
            st.warning("A reason of at least ten characters is required.")
        else:
            result = _execute(project, config, spec_hash, values, auth, username)
            if result["ok"]:
                st.session_state["fs_cleanup_preview_ok"] = None
                st.success("Remote staging cleanup completed and recorded.")
                st.caption(f"Local audit marker: {result['result'].marker_path}")
                st.caption(
                    "Local verified downloads and the remote subject outputs are "
                    "untouched. Generate a new reference id before the next cleanup."
                )
            else:
                st.warning(result["message"])

    with st.expander("Stuck state recovery", expanded=False):
        reset_approval = st.text_input(
            "Cleaning reset approval",
            key="fs_cl_clr_approval",
            help=ui_help.resolve_tooltip("control.set_job_option"),
        )
        reset_reason = st.text_area(
            "Cleaning reset reason",
            key="fs_cl_clr_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Reset stuck cleaning flag",
            key="fs_cl_clr_btn",
            help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
        ):
            result = _reset_cleaning(
                project, spec_hash, auth, username, reset_approval, reset_reason
            )
            if result["ok"]:
                st.success(result["message"])
            else:
                st.warning(result["message"])


if __name__ == "__main__":
    render()
