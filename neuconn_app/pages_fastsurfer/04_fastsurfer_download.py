"""FastSurfer download: verified retrieval of one completed task attempt.

A download never writes into the local BIDS tree and never alters the remote
outputs.  Every file is verified against the remote SHA-256 map and the local
``DOWNLOAD_VERIFIED.json`` marker is what later authorises a staging cleanup.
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
    build_run_dag,
    default_local_download_root,
    download_task_outputs,
    evaluate_remote_task_qc,
    load_capability_evidence,
    load_run,
)
from utils.fastsurfer_transfer import find_dag_task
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


def _attempt_ids(run, task_key):
    ids = []
    for record in run.state.submissions:
        if record.task_key == task_key and record.attempt_id not in ids:
            ids.append(record.attempt_id)
    for task in run.state.tasks:
        if task.task_key == task_key and task.attempt_id not in ids:
            ids.append(task.attempt_id)
    current = ui.attempt_id_for_task(run, task_key)
    if current and current not in ids:
        ids.append(current)
    return ids


def _evaluate_qc(project, config, spec_hash, task):
    try:
        with ui.open_hpc_connection(config) as connection:
            report = evaluate_remote_task_qc(
                connection, project, spec_hash, task=task
            )
        return {"ok": True, "report": report, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "report": None, "message": ui.safe_error_text(exc)}


def _preview_download(
    project, config, spec_hash, task_key, attempt_id, auth, username, local_root, stage
):
    try:
        result = download_task_outputs(
            None,
            project,
            config,
            spec_hash,
            task_key=task_key,
            attempt_id=attempt_id,
            auth=auth,
            username=username,
            local_root=local_root or None,
            include_stage_logs=True,
            require_act_hsvs_ready=(stage == "surf"),
            dry_run=True,
            runner=None,
        )
        return {"ok": True, "result": result, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "result": None, "message": ui.safe_error_text(exc)}


def _run_download(
    project,
    config,
    spec_hash,
    task_key,
    attempt_id,
    auth,
    username,
    approval_id,
    reason,
    local_root,
    stage,
):
    try:
        with ui.open_hpc_connection(config) as connection:
            result = download_task_outputs(
                connection,
                project,
                config,
                spec_hash,
                task_key=task_key,
                attempt_id=attempt_id,
                auth=auth,
                username=username,
                approval_id=approval_id,
                reason=reason,
                local_root=local_root or None,
                include_stage_logs=True,
                require_act_hsvs_ready=(stage == "surf"),
                dry_run=False,
                timeout=120,
            )
        return {"ok": True, "result": result, "message": "Download verified."}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "result": None, "message": ui.safe_error_text(exc)}


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render() -> None:
    """Render the FastSurfer download page."""

    st.title("FastSurfer Download")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config, username, auth = _context()
    if project is None:
        st.warning("No active project is selected, so nothing can be downloaded.")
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
        key="fs_tfer_run_sel",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    spec_hash = mapping[selected]
    st.session_state[ui.SESSION_KEY_SPEC_HASH] = spec_hash

    try:
        run = load_run(project, spec_hash)
    except Exception as exc:  # noqa: BLE001 - a broken run is displayed
        st.warning(ui.safe_error_text(exc))
        return

    task_keys = []
    for session in run.spec.sessions:
        task_keys.append(f"{session.session_id}/seg")
        task_keys.append(f"{session.session_id}/surf")
    if not task_keys:
        st.info("This run has no task.")
        return

    task_key = st.selectbox(
        "Select task for download",
        task_keys,
        key="fs_tfer_task_sel",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    attempt_ids = _attempt_ids(run, task_key)
    if not attempt_ids:
        st.info("No attempt is recorded for this task.")
        return
    attempt_id = st.selectbox(
        "Select attempt for download",
        attempt_ids,
        key="fs_tfer_attempt_sel",
        help=ui_help.resolve_tooltip("control.select_job"),
    )

    record = next(
        (
            item
            for item in run.state.tasks
            if item.task_key == task_key and item.attempt_id == attempt_id
        ),
        None,
    )
    if record is not None:
        st.caption(
            f"Local record: status={record.status} "
            f"manifest_verified={'yes' if record.manifest_verified else 'no'} "
            f"job={record.job_id or 'none'}"
        )
    else:
        st.caption("No local task record exists for this attempt.")

    task = None
    dag_error = ""
    try:
        dag = build_run_dag(run, load_capability_evidence(project), intent="plan")
        task = find_dag_task(dag, task_key, attempt_id)
    except Exception as exc:  # noqa: BLE001 - a gate refusal is displayed
        dag_error = ui.safe_error_text(exc)
    if dag_error:
        st.warning(
            "The task graph could not be rebuilt, so QC and transfer stay "
            f"unavailable: {dag_error}"
        )

    stage = task.stage if task is not None else task_key.rsplit("/", 1)[-1]

    if st.button(
        "Evaluate remote task QC",
        key="fs_tfer_qc_btn",
        disabled=task is None,
        help=ui_help.resolve_tooltip("control.validate_inputs"),
    ):
        result = _evaluate_qc(project, config, spec_hash, task)
        if result["ok"]:
            report = result["report"]
            if report.status == "pass":
                st.success(f"QC status: {report.status}")
            elif report.status == "review":
                st.warning(f"QC status: {report.status}")
            else:
                st.error(f"QC status: {report.status}")
            findings = ui.qc_rows(report)
            if findings:
                st.dataframe(findings, hide_index=True)
            st.caption(
                "act_hsvs_ready: " + ("yes" if report.act_hsvs_ready else "no")
            )
            st.caption(
                "CortexVol 200-650 mL and MeanThickness 1.5-3.5 mm are operational "
                "review ranges, not biological cutoffs and never an automatic "
                "exclusion."
            )
        else:
            st.warning(result["message"])

    local_root_override = st.text_input(
        "Local target path",
        key="fs_tfer_local_root",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    if task is not None:
        try:
            default_root = default_local_download_root(
                project, config, task, attempt_id
            )
            st.code(str(default_root), language="text")
            st.caption("Default local target; a download never writes into BIDS.")
        except Exception as exc:  # noqa: BLE001 - a refusal is displayed
            st.warning(ui.safe_error_text(exc))

    if st.button(
        "Preview file transfer plan",
        key="fs_tfer_prev_btn",
        disabled=task is None,
        help=ui_help.resolve_tooltip("control.preview"),
    ):
        result = _preview_download(
            project,
            config,
            spec_hash,
            task_key,
            attempt_id,
            auth,
            username,
            local_root_override,
            stage,
        )
        if result["ok"]:
            preview = result["result"]
            st.caption(f"Planned local root: {preview.local_root}")
            st.caption(f"Planned files: {len(preview.files)}")
            st.caption(f"Expected marker: {preview.verified_path}")
            st.caption(
                "Dry run only — no files transferred and no local files written."
            )
        else:
            st.warning(result["message"])

    transfer_approval = st.text_input(
        "Transfer approval reference",
        key="fs_tfer_approval",
        help=ui_help.resolve_tooltip("control.set_job_option"),
    )
    transfer_reason = st.text_area(
        "Transfer reason",
        key="fs_tfer_reason",
        help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
    )
    if st.button(
        "Download verified outputs from HPC",
        key="fs_tfer_btn",
        disabled=task is None,
        help=ui_help.resolve_tooltip("side_effect.download_from_hpc"),
    ):
        if not _reason_ok(transfer_reason):
            st.warning("A reason of at least ten characters is required.")
        else:
            result = _run_download(
                project,
                config,
                spec_hash,
                task_key,
                attempt_id,
                auth,
                username,
                transfer_approval,
                transfer_reason,
                local_root_override,
                stage,
            )
            if result["ok"]:
                download = result["result"]
                st.success(result["message"])
                st.caption(f"Local root: {download.local_root}")
                st.caption(
                    f"Verified files: {len(download.files)} "
                    f"(stage logs: {len(download.stage_logs)})"
                )
                st.caption(
                    "Verified marker: "
                    f"{download.verified_path} "
                    f"(SHA-256 {ui.short_hash(download.verified_sha256)})"
                )
                st.session_state["fs_last_download_verified_path"] = (
                    download.verified_path
                )
            else:
                st.warning(result["message"])


if __name__ == "__main__":
    render()
