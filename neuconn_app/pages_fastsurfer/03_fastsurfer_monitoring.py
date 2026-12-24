"""FastSurfer monitoring: read-only polling, reconciliation and new attempts.

Polling merges observations only; it never submits anything.  An unconfirmed
submission is reconciled explicitly, and a retry always needs a new attempt id
plus a fresh approval reference — nothing is ever resubmitted automatically.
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
    load_capability_evidence,
    load_run,
    poll_run,
    read_remote_lock_owner,
    reconcile_run_submission,
    register_retry_attempt,
    release_run_remote_lock,
)
from utils.projects import auth_settings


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


def _refresh(project, config, spec_hash, username):
    try:
        with ui.open_hpc_connection(config) as connection:
            result = poll_run(
                connection,
                project,
                spec_hash,
                persist=True,
                username=username,
            )
        return {"ok": True, "result": result, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "result": None, "message": ui.safe_error_text(exc)}


def _check_submission(project, config, spec_hash, submission_key, auth, username):
    try:
        with ui.open_hpc_connection(config) as connection:
            outcome = reconcile_run_submission(
                connection,
                project,
                spec_hash,
                submission_key=submission_key,
                auth=auth,
                username=username,
                operator_decision="",
            )
        return {"ok": True, "outcome": outcome, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _void_submission(
    project, config, spec_hash, submission_key, approval_id, reason, auth, username
):
    try:
        with ui.open_hpc_connection(config) as connection:
            outcome = reconcile_run_submission(
                connection,
                project,
                spec_hash,
                submission_key=submission_key,
                auth=auth,
                username=username,
                operator_decision="proven_absent",
                reason=reason,
                approval_id=approval_id,
            )
        return {"ok": True, "outcome": outcome, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _register_attempt(
    project, spec_hash, task_key, new_attempt_id, approval_id, reason, auth, username
):
    try:
        payload = register_retry_attempt(
            project,
            spec_hash,
            task_key=task_key,
            new_attempt_id=new_attempt_id,
            reason=reason,
            approval_id=approval_id,
            auth=auth,
            username=username,
        )
        return {
            "ok": True,
            "message": "New attempt registered: "
            f"{payload['attempt'].get('attempt_id', '')} for {task_key}.",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _read_lock(project, config, spec_hash):
    try:
        with ui.open_hpc_connection(config) as connection:
            owner = read_remote_lock_owner(connection, project, spec_hash)
        return {"ok": True, "owner": owner, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "owner": None, "message": ui.safe_error_text(exc)}


def _release_lock(project, config, spec_hash, token, approval_id, reason, auth, username):
    try:
        with ui.open_hpc_connection(config) as connection:
            payload = release_run_remote_lock(
                connection,
                project,
                spec_hash,
                expected_owner_token=token,
                approval_id=approval_id,
                reason=reason,
                auth=auth,
                username=username,
            )
        return {"ok": True, "payload": payload, "message": "Stale remote lock released."}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "payload": None, "message": ui.safe_error_text(exc)}


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render() -> None:
    """Render the FastSurfer monitoring page."""

    st.title("FastSurfer Monitoring")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config, username, auth = _context()
    if project is None:
        st.warning("No active project is selected, so nothing can be monitored.")
        return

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
        key="fs_mon_run_sel",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    spec_hash = mapping[selected]
    st.session_state[ui.SESSION_KEY_SPEC_HASH] = spec_hash

    try:
        run = load_run(project, spec_hash)
    except Exception as exc:  # noqa: BLE001 - a broken run is displayed
        st.warning(ui.safe_error_text(exc))
        return

    try:
        evidence_records = tuple(load_capability_evidence(project).records)
    except Exception as exc:  # noqa: BLE001 - a corrupt store is displayed
        evidence_records = ()
        st.warning(ui.safe_error_text(exc))

    st.dataframe(ui.task_status_rows(run), hide_index=True)
    st.caption(
        "Local state only. Refreshing reads the scheduler and merges observations; "
        "it never submits a job."
    )

    if st.button(
        "Refresh job status",
        key="fs_mon_refresh_btn",
        disabled=not evidence_records,
        help=ui_help.resolve_tooltip("side_effect.query_remote_status"),
    ):
        result = _refresh(project, config, spec_hash, username)
        if result["ok"]:
            poll = result["result"]
            st.success("State updated (persisted); no job was submitted.")
            st.dataframe(ui.action_rows(poll.decision), hide_index=True)
            blocked = ui.blocked_rows(poll.decision)
            if blocked:
                st.dataframe(blocked, hide_index=True)
            try:
                run = load_run(project, spec_hash)
                st.dataframe(ui.task_status_rows(run), hide_index=True)
            except Exception as exc:  # noqa: BLE001 - a reload failure is displayed
                st.warning(ui.safe_error_text(exc))
        else:
            st.warning(result["message"])
    if not evidence_records:
        st.info(
            "Capability evidence is required to rebuild the task graph for polling; "
            "record it on the Processing page first."
        )

    with st.expander("Submission reconciliation", expanded=False):
        unconfirmed = ui.unconfirmed_rows(run)
        if unconfirmed:
            st.dataframe(unconfirmed, hide_index=True)
        else:
            st.info("No planned or uncertain submission record exists.")

        submission_keys = [row["Submission key"] for row in unconfirmed]
        if submission_keys:
            submission_key = st.selectbox(
                "Select submission key",
                submission_keys,
                key="fs_mon_sub_sel",
                help=ui_help.resolve_tooltip("control.select_job"),
            )
            if st.button(
                "Check submission job status",
                key="fs_mon_chk_btn",
                help=ui_help.resolve_tooltip("side_effect.query_remote_status"),
            ):
                result = _check_submission(
                    project, config, spec_hash, submission_key, auth, username
                )
                if result["ok"]:
                    outcome = result["outcome"]
                    st.success(
                        f"kind={outcome.kind} phase={outcome.phase} "
                        f"job={outcome.job_id or 'none'}"
                    )
                else:
                    st.warning(result["message"])

            void_approval = st.text_input(
                "Void approval reference",
                key="fs_mon_void_approval",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            void_reason = st.text_area(
                "Void decision reason",
                key="fs_mon_void_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            void_confirm = st.checkbox(
                "I confirm accounting absence was checked",
                key="fs_mon_void_confirm",
                help=ui_help.resolve_tooltip("gating.confirm_attestation"),
            )
            if st.button(
                "Void unconfirmed submission record",
                key="fs_mon_void_btn",
                help=ui_help.resolve_tooltip("side_effect.void_fastsurfer_unconfirmed"),
            ):
                if not void_confirm:
                    st.warning("Confirmation checkbox required.")
                elif not _reason_ok(void_reason):
                    st.warning("A reason of at least ten characters is required.")
                elif not str(void_approval or "").strip():
                    st.warning("An approval reference is required.")
                else:
                    result = _void_submission(
                        project,
                        config,
                        spec_hash,
                        submission_key,
                        void_approval,
                        void_reason,
                        auth,
                        username,
                    )
                    if result["ok"]:
                        outcome = result["outcome"]
                        st.success(
                            f"Record reconciled: kind={outcome.kind} "
                            f"phase={outcome.phase}"
                        )
                        st.caption(
                            "A retry needs a new attempt id and a fresh approval; "
                            "nothing was resubmitted."
                        )
                    else:
                        st.warning(result["message"])

    with st.expander("New attempt registration", expanded=False):
        task_keys = []
        for session in run.spec.sessions:
            task_keys.append(f"{session.session_id}/seg")
            task_keys.append(f"{session.session_id}/surf")
        if task_keys:
            task_key = st.selectbox(
                "Select task for new attempt",
                task_keys,
                key="fs_mon_task_sel",
                help=ui_help.resolve_tooltip("control.select_job"),
            )
            new_attempt = st.text_input(
                "New attempt label",
                key="fs_mon_new_attempt",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            retry_approval = st.text_input(
                "Retry approval reference",
                key="fs_mon_retry_approval",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            retry_reason = st.text_area(
                "Retry decision reason",
                key="fs_mon_retry_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            if st.button(
                "Register new FastSurfer attempt",
                key="fs_mon_retry_btn",
                help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
            ):
                result = _register_attempt(
                    project,
                    spec_hash,
                    task_key,
                    new_attempt,
                    retry_approval,
                    retry_reason,
                    auth,
                    username,
                )
                if result["ok"]:
                    st.success(result["message"])
                    st.caption(
                        "Registering an attempt never submits it; submit from the "
                        "Processing page."
                    )
                else:
                    st.warning(result["message"])
        else:
            st.info("This run has no task.")

    with st.expander("Remote run lock", expanded=False):
        if st.button(
            "Read remote run lock owner",
            key="fs_mon_lock_read_btn",
            help=ui_help.resolve_tooltip("side_effect.query_remote_status"),
        ):
            result = _read_lock(project, config, spec_hash)
            if result["ok"]:
                st.json(result["owner"] or {"present": False})
            else:
                st.warning(result["message"])

        lock_token = st.text_input(
            "Lock token value",
            key="fs_mon_lock_token",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        lock_approval = st.text_input(
            "Lock approval reference",
            key="fs_mon_lock_approval",
            help=ui_help.resolve_tooltip("control.set_job_option"),
        )
        lock_reason = st.text_area(
            "Lock release reason",
            key="fs_mon_lock_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Release stale FastSurfer lock",
            key="fs_mon_lock_btn",
            help=ui_help.resolve_tooltip("side_effect.release_fastsurfer_remote_lock"),
        ):
            result = _release_lock(
                project,
                config,
                spec_hash,
                lock_token,
                lock_approval,
                lock_reason,
                auth,
                username,
            )
            if result["ok"]:
                st.success(result["message"])
            else:
                st.warning(result["message"])


if __name__ == "__main__":
    render()
