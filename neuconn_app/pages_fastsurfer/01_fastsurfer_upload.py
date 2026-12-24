"""FastSurfer upload and T1 preparation.

This page records the local FastSurfer approval ledger events, plans and
previews the transfer of approved T1w runs into the isolated remote source
copy, and drives the two-phase T1 preparation jobs plus their evidence
verification.

BIDS immutability: the local BIDS tree is only ever read.  Preparation works in
a work copy under ``<work>/fastsurfer/t1prep/<inventory_hash>/`` and never in
the original BIDS tree, locally or remotely.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_APP_DIR = str(Path(__file__).resolve().parents[1])
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import streamlit as st

from utils import fastsurfer_ui_helpers as ui
from utils import ui_help
from utils.fastsurfer_approvals import (
    GEOMETRY_APPROVAL_METHOD,
    MIN_REASON_LENGTH,
    PILOT_OVERRIDE_REASON_CODES,
    approve_geometry_input,
    approve_identity_input,
    approve_pilot_include,
    approve_single_run_exception,
    current_state,
    pilot_includes_for_inventory,
    resolve_approval_actor,
    revoke_approval,
    verify_ledger,
)
from utils.fastsurfer_cohort_view import (
    bids_excluded_session_labels,
    build_local_inventory,
    enumerate_session_t1,
    identity_evidence_for_session,
)
from utils.fastsurfer_spec import T1Input
from utils.fastsurfer_t1_runner import (
    T1EvidenceResult,
    T1PrepReconciliationRequired,
    T1UploadItem,
    collect_and_verify_t1_evidence,
    default_prep_state_path,
    expand_remote_path,
    load_t1_prep_state,
    load_verified_t1_bundle,
    reconcile_t1_prep,
    render_t1_prep_slurm_script,
    save_verified_t1_bundle,
    source_bids_root_for,
    submit_t1_prep,
    t1_prep_job_name,
    upload_t1_sources,
)
from utils.fastsurfer_workflow import ImageMetadata
from utils.projects import auth_settings

_APPROVAL_KINDS = ["geometry", "identity", "single_run", "pilot_include"]
_OVERRIDE_CODES = list(PILOT_OVERRIDE_REASON_CODES)


# ---------------------------------------------------------------------------
# Context and inventory (no widgets in this section)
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


def _session_ids(project):
    """Every session id present in the local BIDS tree, sorted."""

    bids = Path(getattr(project, "bids_dir", ""))
    found = []
    if bids.is_dir():
        for subject_dir in sorted(bids.glob("sub-*")):
            if not subject_dir.is_dir():
                continue
            for session_dir in sorted(subject_dir.glob("ses-*")):
                if session_dir.is_dir():
                    found.append(f"{subject_dir.name}/{session_dir.name}")
    return found


def _build_inventory(project, config):
    try:
        pilot = pilot_includes_for_inventory(
            project,
            identity_evidence_lookup=lambda subject, session: identity_evidence_for_session(
                project, subject, session
            )["identity_evidence_sha256"],
        )
        inventory = build_local_inventory(project, config, pilot_includes=pilot)
        excluded = bids_excluded_session_labels(project, config)
        return {
            "error": "",
            "inventory": inventory,
            "pilot": pilot,
            "rows": ui.dashboard_rows(project, config, inventory, excluded),
            "refusals": ui.refusal_summary_rows(inventory.refusals),
        }
    except Exception as exc:  # noqa: BLE001 - a scan failure is displayed, never raised
        return {
            "error": ui.safe_error_text(exc),
            "inventory": None,
            "pilot": [],
            "rows": [],
            "refusals": [],
        }


def _reason_ok(reason: str) -> bool:
    return len(str(reason or "").strip()) >= MIN_REASON_LENGTH


def _split_session(session_id: str):
    subject, _, session = str(session_id).partition("/")
    return subject, session


# ---------------------------------------------------------------------------
# Approval handlers (service calls only; no widgets)
# ---------------------------------------------------------------------------


def _approve_geometry(project, auth, username, session_id, reason):
    subject, session = _split_session(session_id)
    try:
        runs = enumerate_session_t1(project, subject, session)
        event = approve_geometry_input(
            project,
            subject=subject,
            session=session,
            runs=runs,
            method=GEOMETRY_APPROVAL_METHOD,
            reason=reason,
            auth=auth,
            username=username,
            project_id=project.id,
        )
        return {
            "ok": True,
            "message": "Approval recorded or reused: "
            f"{ui.short_hash(event.get('approval_id'))}",
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _approve_identity(project, auth, username, session_id, reason):
    subject, session = _split_session(session_id)
    try:
        evidence = identity_evidence_for_session(project, subject, session)
        event = approve_identity_input(
            project,
            subject=subject,
            session=session,
            identity_status=evidence["status"],
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
            strong_conflict=bool(evidence.get("strong_conflict")),
            reason=reason,
            auth=auth,
            username=username,
            project_id=project.id,
        )
        return {
            "ok": True,
            "message": "Approval recorded or reused: "
            f"{ui.short_hash(event.get('approval_id'))}",
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _approve_single_run(project, auth, username, session_id, reason):
    subject, session = _split_session(session_id)
    try:
        runs = enumerate_session_t1(project, subject, session)
        if len(runs) != 1:
            return {
                "ok": False,
                "message": "A single-run exception applies only to a session with "
                f"exactly one T1w run; this session has {len(runs)}.",
            }
        event = approve_single_run_exception(
            project,
            subject=subject,
            session=session,
            run=runs[0],
            reason=reason,
            auth=auth,
            username=username,
            project_id=project.id,
        )
        return {
            "ok": True,
            "message": "Approval recorded or reused: "
            f"{ui.short_hash(event.get('approval_id'))}",
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _approve_pilot(project, auth, username, session_id, override_code, reason):
    subject, session = _split_session(session_id)
    try:
        evidence = identity_evidence_for_session(project, subject, session)
        event = approve_pilot_include(
            project,
            subject=subject,
            session=session,
            identity_status=evidence["status"],
            override_reason_code=override_code,
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
            reason=reason,
            auth=auth,
            username=username,
            project_id=project.id,
        )
        return {
            "ok": True,
            "message": "Approval recorded or reused: "
            f"{ui.short_hash(event.get('approval_id'))}",
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _revoke(project, auth, username, target_id, reason):
    try:
        event = revoke_approval(
            project,
            target_approval_id=target_id,
            reason=reason,
            auth=auth,
            username=username,
            project_id=project.id,
        )
        return {
            "ok": True,
            "message": "Revocation recorded for approval "
            f"{ui.short_hash(target_id)} ({event.get('kind', 'revocation')}).",
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _active_approval_options(project):
    """``(label -> approval_id, ordered labels)`` for every active approval."""

    try:
        view = current_state(project)
    except Exception:  # noqa: BLE001 - an unreadable ledger offers nothing
        return {}, []
    revoked = set(view.revoked_approval_ids)
    mapping = {}
    labels = []
    for event in view.events:
        approval_id = str(event.get("approval_id") or "")
        if not approval_id or approval_id in revoked:
            continue
        if event.get("kind") == "revocation":
            continue
        label = (
            f"{event.get('kind', '')} · {event.get('subject', '')}/"
            f"{event.get('session', '')} · {ui.short_hash(approval_id)}"
        )
        mapping[label] = approval_id
        labels.append(label)
    return mapping, labels


# ---------------------------------------------------------------------------
# Transfer and preparation handlers
# ---------------------------------------------------------------------------


def _transfer_paths(project, config, inventory_hash):
    work_root = expand_remote_path(config, config["hpc"]["remote_paths"]["work"])
    source_root = source_bids_root_for(
        work_root=work_root, inventory_hash=inventory_hash
    )
    protected = expand_remote_path(config, config["hpc"]["remote_paths"]["bids"])
    return work_root, source_root, protected


def _transfer_items(project, session_ids):
    items = []
    for session_id in session_ids:
        subject, session = _split_session(session_id)
        runs = tuple(enumerate_session_t1(project, subject, session))
        items.append(T1UploadItem(subject=subject, session=session, runs=runs))
    return items


def _preview_transfer(project, config, inventory_hash, session_ids):
    try:
        work_root, source_root, protected = _transfer_paths(
            project, config, inventory_hash
        )
        report = upload_t1_sources(
            None,
            local_bids_root=project.bids_dir,
            items=_transfer_items(project, session_ids),
            work_root=work_root,
            source_bids_root=source_root,
            protected_bids_root=protected,
            dry_run=True,
        )
        return {"ok": True, "report": report, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "report": None, "message": ui.safe_error_text(exc)}


def _run_transfer(project, config, inventory_hash, session_ids, auth, username, reason):
    try:
        resolve_approval_actor(auth, username, project.id)
        if not _reason_ok(reason):
            return {
                "ok": False,
                "report": None,
                "message": "A reason of at least ten characters is required.",
            }
        work_root, source_root, protected = _transfer_paths(
            project, config, inventory_hash
        )
        with ui.open_hpc_connection(config) as connection:
            report = upload_t1_sources(
                connection,
                local_bids_root=project.bids_dir,
                items=_transfer_items(project, session_ids),
                work_root=work_root,
                source_bids_root=source_root,
                protected_bids_root=protected,
                dry_run=False,
            )
        return {"ok": True, "report": report, "message": "Source transfer completed."}
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "report": None, "message": ui.safe_error_text(exc)}


def _build_plans(project, config, inventory_hash, session_ids, auth):
    plans = {}
    failures = []
    for session_id in session_ids:
        subject, session = _split_session(session_id)
        try:
            plan = ui.build_approved_t1_plan(
                project,
                config,
                subject,
                session,
                inventory_hash=inventory_hash,
                auth=auth,
            )
            plans[session_id] = plan
        except Exception as exc:  # noqa: BLE001 - a refusal is reported per session
            failures.append({"Session": session_id, "Problem": ui.safe_error_text(exc)})
    return plans, failures


def _render_plan_script(config, plan, work_root, attempt_id):
    try:
        return {
            "ok": True,
            "script": render_t1_prep_slurm_script(
                config=config,
                plan=plan,
                work_root=work_root,
                job_name=t1_prep_job_name(plan, attempt_id),
            ),
            "message": "",
        }
    except Exception as exc:  # noqa: BLE001 - an invalid attempt id is displayed
        return {"ok": False, "script": "", "message": ui.safe_error_text(exc)}


def _preview_prep_submission(project, config, inventory_hash, plan, attempt_id, approval_id):
    try:
        if not str(approval_id or "").strip():
            return {"ok": False, "outcome": None, "message": "Enter a prep approval id."}
        work_root = expand_remote_path(config, config["hpc"]["remote_paths"]["work"])
        outcome = submit_t1_prep(
            None,
            state_path=default_prep_state_path(project, inventory_hash),
            plan=plan,
            config=config,
            work_root=work_root,
            inventory_hash=inventory_hash,
            prep_attempt_id=attempt_id,
            approval_id=approval_id,
            dry_run=True,
        )
        return {"ok": True, "outcome": outcome, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _submit_prep(
    project, config, inventory_hash, plan, attempt_id, approval_id, auth, username, reason
):
    try:
        resolve_approval_actor(auth, username, project.id)
        if not str(approval_id or "").strip():
            return {"ok": False, "outcome": None, "message": "Enter a prep approval id."}
        if not _reason_ok(reason):
            return {
                "ok": False,
                "outcome": None,
                "message": "A reason of at least ten characters is required.",
            }
        work_root = expand_remote_path(config, config["hpc"]["remote_paths"]["work"])
        with ui.open_hpc_connection(config) as connection:
            outcome = submit_t1_prep(
                connection,
                state_path=default_prep_state_path(project, inventory_hash),
                plan=plan,
                config=config,
                work_root=work_root,
                inventory_hash=inventory_hash,
                prep_attempt_id=attempt_id,
                approval_id=approval_id,
                dry_run=False,
            )
        return {
            "ok": True,
            "outcome": outcome,
            "message": f"T1 preparation submitted as job {outcome.job_id}.",
        }
    except T1PrepReconciliationRequired as exc:
        return {
            "ok": False,
            "outcome": None,
            "message": ui.safe_error_text(exc),
            "uncertain": True,
        }
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _check_prep_record(project, config, inventory_hash, record_key, auth, username):
    try:
        with ui.open_hpc_connection(config) as connection:
            outcome = reconcile_t1_prep(
                connection,
                state_path=default_prep_state_path(project, inventory_hash),
                record_key=record_key,
                auth=auth,
                username=username,
                project_id=project.id,
                operator_decision="",
            )
        return {"ok": True, "outcome": outcome, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _void_prep_record(
    project, config, inventory_hash, record_key, approval_id, auth, username
):
    try:
        if not str(approval_id or "").strip():
            return {"ok": False, "outcome": None, "message": "Enter a void approval id."}
        with ui.open_hpc_connection(config) as connection:
            outcome = reconcile_t1_prep(
                connection,
                state_path=default_prep_state_path(project, inventory_hash),
                record_key=record_key,
                auth=auth,
                username=username,
                project_id=project.id,
                operator_decision="proven_absent",
                approval_id=approval_id,
            )
        return {"ok": True, "outcome": outcome, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected gate refusal is displayed
        return {"ok": False, "outcome": None, "message": ui.safe_error_text(exc)}


def _prior_results(project, inventory_hash):
    """Verified results already stored for this inventory (local read only)."""

    path = ui.verified_t1_bundle_path(project, inventory_hash)
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if str(document.get("inventory_hash", "")) != inventory_hash:
        return {}
    entries = document.get("entries")
    if not isinstance(entries, dict):
        return {}
    results = {}
    for session_id, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        try:
            results[str(session_id)] = T1EvidenceResult(
                session_id=str(session_id),
                t1_input=T1Input.from_dict(entry.get("t1_input", {})),
                evidence=dict(entry.get("evidence", {})),
                remote_hashes=dict(entry.get("remote_hashes", {})),
                plan_hash=str(entry.get("plan_hash", "")),
            )
        except Exception:  # noqa: BLE001 - a damaged entry is simply not carried
            continue
    return results


def _verify_evidence(project, config, inventory_hash, plans, auth, username):
    """Collect and verify fresh remote evidence for every submitted plan."""

    state_path = default_prep_state_path(project, inventory_hash)
    try:
        state = load_t1_prep_state(state_path)
    except Exception as exc:  # noqa: BLE001 - an unreadable state is displayed
        return {"ok": False, "rows": [], "message": ui.safe_error_text(exc)}

    records = state.get("records", {})
    version = ImageMetadata.from_config(config).image_version
    rows = []
    verified = {}
    try:
        with ui.open_hpc_connection(config) as connection:
            for session_id, plan in sorted(plans.items()):
                record_key = ""
                for key, record in records.items():
                    if not isinstance(record, dict):
                        continue
                    if str(record.get("plan_hash", "")) != plan.plan_hash:
                        continue
                    if str(record.get("phase", "")) != "submitted":
                        continue
                    record_key = key
                if not record_key:
                    rows.append(
                        {
                            "Session": session_id,
                            "Result": "skipped",
                            "Detail": "no submitted preparation record matches this plan",
                        }
                    )
                    continue
                try:
                    result = collect_and_verify_t1_evidence(
                        connection,
                        plan=plan,
                        state=state,
                        record_key=record_key,
                        pipeline_version=version,
                    )
                except Exception as exc:  # noqa: BLE001 - per-session refusal
                    rows.append(
                        {
                            "Session": session_id,
                            "Result": "refused",
                            "Detail": ui.safe_error_text(exc),
                        }
                    )
                    continue
                verified[session_id] = result
                rows.append(
                    {
                        "Session": session_id,
                        "Result": "verified",
                        "Detail": ui.short_hash(result.t1_input.average_sha256),
                    }
                )
    except Exception as exc:  # noqa: BLE001 - a transport failure is displayed
        return {"ok": False, "rows": rows, "message": ui.safe_error_text(exc)}

    if verified:
        merged = _prior_results(project, inventory_hash)
        merged.update(verified)
        try:
            save_verified_t1_bundle(
                ui.verified_t1_bundle_path(project, inventory_hash),
                inventory_hash=inventory_hash,
                results=list(merged.values()),
                replace_bundle=True,
            )
        except Exception as exc:  # noqa: BLE001 - a write refusal is displayed
            return {"ok": False, "rows": rows, "message": ui.safe_error_text(exc)}
        st.session_state["fs_t1_verified_results"] = merged

    return {"ok": True, "rows": rows, "message": ""}


def _check_bundle(project, inventory_hash):
    try:
        loaded = load_verified_t1_bundle(
            ui.verified_t1_bundle_path(project, inventory_hash),
            expected_inventory_hash=inventory_hash,
            local_bids_root=project.bids_dir,
        )
        return {
            "ok": True,
            "rows": [
                {
                    "Session": session_id,
                    "Average": ui.short_hash(value.average_sha256),
                    "Runs": len(value.runs),
                }
                for session_id, value in sorted(loaded.items())
            ],
            "message": "",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "rows": [], "message": ui.safe_error_text(exc)}


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render() -> None:
    """Render the FastSurfer upload and T1 preparation page."""

    st.title("FastSurfer Upload & T1 Prep")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config, username, auth = _context()
    if project is None:
        st.warning("No active project is selected, so no FastSurfer upload can be prepared.")
        return

    try:
        ledger_ok = verify_ledger(project)
    except Exception as exc:  # noqa: BLE001 - an unreadable ledger fails closed
        ledger_ok = False
        st.warning(ui.safe_error_text(exc))
    if ledger_ok:
        st.success("The local FastSurfer approval ledger verifies.")
    else:
        st.error(
            "The local FastSurfer approval ledger does not verify; no approval, "
            "transfer or preparation is offered until it does."
        )

    session_ids = _session_ids(project)

    with st.expander("1. Cohort and approvals", expanded=True):
        if st.button(
            "Rescan cohort inputs",
            key="fs_up_rescan_btn",
            help=ui_help.resolve_tooltip("control.rescan"),
        ):
            st.session_state["fs_up_inventory"] = _build_inventory(project, config)

        state = st.session_state.get("fs_up_inventory")
        if state is None:
            state = _build_inventory(project, config)
            st.session_state["fs_up_inventory"] = state

        if state.get("error"):
            st.error(state["error"])
        inventory = state.get("inventory")
        rows = list(state.get("rows") or [])
        if rows:
            st.dataframe(rows, hide_index=True)
        refusals = list(state.get("refusals") or [])
        if refusals:
            st.dataframe(refusals, hide_index=True)
        pilot = list(state.get("pilot") or [])
        if pilot:
            st.dataframe(pilot, hide_index=True)

        st.caption(
            "Recording a different approval payload supersedes the active one and "
            "invalidates preparation done under the old approval id until it is "
            "re-prepared. An identical payload is reused without appending."
        )

        if not session_ids:
            st.info("No session directory exists in the local BIDS tree.")
        else:
            selected_session = st.selectbox(
                "Select session for approval",
                session_ids,
                key="fs_up_appr_session",
                help=ui_help.resolve_tooltip("control.select_subject_session"),
            )
            kind = st.selectbox(
                "Select approval kind",
                _APPROVAL_KINDS,
                key="fs_up_appr_kind",
                help=ui_help.resolve_tooltip("control.select_decision"),
            )
            override_code = st.selectbox(
                "Select override reason code",
                _OVERRIDE_CODES,
                key="fs_up_appr_code",
                help=ui_help.resolve_tooltip("control.select_decision"),
            )
            reason = st.text_area(
                "Approval reason",
                key="fs_up_appr_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            if kind == "geometry":
                if st.button(
                    "Approve FastSurfer geometry",
                    key="fs_up_appr_geo_btn",
                    help=ui_help.resolve_tooltip("gating.approve_fastsurfer_input"),
                ):
                    result = _approve_geometry(
                        project, auth, username, selected_session, reason
                    )
                    if result["ok"]:
                        st.session_state["fs_up_inventory"] = _build_inventory(
                            project, config
                        )
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])
            elif kind == "identity":
                if st.button(
                    "Approve FastSurfer identity",
                    key="fs_up_appr_id_btn",
                    help=ui_help.resolve_tooltip("gating.approve_fastsurfer_input"),
                ):
                    result = _approve_identity(
                        project, auth, username, selected_session, reason
                    )
                    if result["ok"]:
                        st.session_state["fs_up_inventory"] = _build_inventory(
                            project, config
                        )
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])
            elif kind == "single_run":
                if st.button(
                    "Approve FastSurfer single-run exception",
                    key="fs_up_appr_sre_btn",
                    help=ui_help.resolve_tooltip("gating.approve_fastsurfer_input"),
                ):
                    result = _approve_single_run(
                        project, auth, username, selected_session, reason
                    )
                    if result["ok"]:
                        st.session_state["fs_up_inventory"] = _build_inventory(
                            project, config
                        )
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])
            else:
                st.caption(
                    "Pilot-included sessions are bound to their pilot approval id "
                    "and reason in the spec provenance; the ingest identity "
                    "evidence they overrode remains in the local approval record "
                    "and is not deleted."
                )
                if st.button(
                    "Approve FastSurfer pilot include",
                    key="fs_up_appr_pilot_btn",
                    help=ui_help.resolve_tooltip("gating.approve_fastsurfer_input"),
                ):
                    result = _approve_pilot(
                        project,
                        auth,
                        username,
                        selected_session,
                        override_code,
                        reason,
                    )
                    if result["ok"]:
                        st.session_state["fs_up_inventory"] = _build_inventory(
                            project, config
                        )
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])

        revoke_map, revoke_labels = _active_approval_options(project)
        if revoke_labels:
            revoke_label = st.selectbox(
                "Select active approval to revoke",
                revoke_labels,
                key="fs_up_revoke_sel",
                help=ui_help.resolve_tooltip("control.select_decision"),
            )
            revoke_reason = st.text_area(
                "Revoke reason",
                key="fs_up_revoke_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            if st.button(
                "Revoke FastSurfer approval",
                key="fs_up_revoke_btn",
                help=ui_help.resolve_tooltip("gating.revoke_fastsurfer_approval"),
            ):
                result = _revoke(
                    project,
                    auth,
                    username,
                    revoke_map.get(revoke_label, ""),
                    revoke_reason,
                )
                if result["ok"]:
                    st.session_state["fs_up_inventory"] = _build_inventory(
                        project, config
                    )
                    st.success(result["message"])
                else:
                    st.warning(result["message"])
        else:
            st.info("No active approval exists yet.")

    # Re-read the cached inventory **after** the approval handlers so a recorded
    # approval or revocation is reflected by the transfer and preparation
    # sections in this same rerun, without a manual rescan.
    refreshed = st.session_state.get("fs_up_inventory") or {}
    rows = list(refreshed.get("rows") or [])
    inventory = refreshed.get("inventory")
    inventory_hash = getattr(inventory, "inventory_hash", "") if inventory else ""

    with st.expander("2. Source transfer", expanded=False):
        if not inventory_hash:
            st.info("Rescan the cohort inputs first so an inventory hash exists.")
        else:
            included = [
                f"{row['Subject']}/{row['Session']}"
                for row in rows
                if row.get("Included") == "yes"
            ]
            transfer_sessions = st.multiselect(
                "Select sessions for source transfer",
                included,
                key="fs_up_xfer_sessions",
                help=ui_help.resolve_tooltip("control.select_subject_session"),
            )
            if st.button(
                "Preview source transfer plan",
                key="fs_up_xfer_prev_btn",
                help=ui_help.resolve_tooltip("control.preview"),
            ):
                result = _preview_transfer(
                    project, config, inventory_hash, transfer_sessions
                )
                if result["ok"]:
                    st.dataframe(
                        ui.upload_report_rows(result["report"]), hide_index=True
                    )
                    st.caption("Dry run only: nothing was transferred.")
                else:
                    st.warning(result["message"])

            transfer_reason = st.text_area(
                "Action decision reason",
                key="fs_up_xfer_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            if st.button(
                "Upload T1 runs to HPC",
                key="fs_up_xfer_btn",
                help=ui_help.resolve_tooltip("side_effect.upload_to_hpc"),
            ):
                result = _run_transfer(
                    project,
                    config,
                    inventory_hash,
                    transfer_sessions,
                    auth,
                    username,
                    transfer_reason,
                )
                if result["ok"]:
                    st.success(result["message"])
                    st.dataframe(
                        ui.upload_report_rows(result["report"]), hide_index=True
                    )
                else:
                    st.warning(result["message"])

    with st.expander("3. T1 preparation jobs and evidence", expanded=False):
        if not inventory_hash:
            st.info("Rescan the cohort inputs first so an inventory hash exists.")
        else:
            prep_sessions = st.multiselect(
                "Select sessions for T1 prep",
                session_ids,
                key="fs_up_prep_sessions",
                help=ui_help.resolve_tooltip("control.select_subject_session"),
            )
            if st.button(
                "Build T1 prep plan",
                key="fs_up_prep_build_btn",
                help=ui_help.resolve_tooltip("control.validate_inputs"),
            ):
                plans, failures = _build_plans(
                    project, config, inventory_hash, prep_sessions, auth
                )
                stored = dict(st.session_state.get("fs_t1_plans") or {})
                stored.update(plans)
                st.session_state["fs_t1_plans"] = stored
                st.session_state["fs_t1_plan_failures"] = failures

            plans = dict(st.session_state.get("fs_t1_plans") or {})
            failures = list(st.session_state.get("fs_t1_plan_failures") or [])
            if failures:
                st.dataframe(failures, hide_index=True)
            if plans:
                st.dataframe(ui.t1_plan_rows(list(plans.values())), hide_index=True)

            attempt_id = st.text_input(
                "Prep attempt label",
                value="p01",
                key="fs_up_prep_attempt",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            prep_approval = st.text_input(
                "Prep approval id",
                key="fs_up_prep_approval",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            prep_reason = st.text_area(
                "Prep action reason",
                key="fs_up_prep_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )

            plan_labels = sorted(plans)
            if plan_labels:
                preview_label = st.selectbox(
                    "Select plan to preview",
                    plan_labels,
                    key="fs_up_prep_prev_sel",
                    help=ui_help.resolve_tooltip("control.select_decision"),
                )
                work_root = expand_remote_path(
                    config, config["hpc"]["remote_paths"]["work"]
                )
                rendered = _render_plan_script(
                    config, plans[preview_label], work_root, attempt_id
                )
                with st.expander("Rendered T1 preparation script", expanded=False):
                    if rendered["ok"]:
                        st.code(rendered["script"], language="bash")
                    else:
                        st.warning(rendered["message"])

                job_label = st.selectbox(
                    "Select T1 prep plan for job action",
                    plan_labels,
                    key="fs_up_prep_job_sel",
                    help=ui_help.resolve_tooltip("control.select_job"),
                )
                if st.button(
                    "Preview T1 prep submission",
                    key="fs_up_prep_prev_btn",
                    help=ui_help.resolve_tooltip("control.preview"),
                ):
                    result = _preview_prep_submission(
                        project,
                        config,
                        inventory_hash,
                        plans[job_label],
                        attempt_id,
                        prep_approval,
                    )
                    if result["ok"]:
                        st.code(result["outcome"].script_text, language="bash")
                        st.caption(
                            "Dry run only: no remote call and no local write was made."
                        )
                    else:
                        st.warning(result["message"])

                if st.button(
                    "Submit T1 prep job",
                    key="fs_up_prep_submit_btn",
                    help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
                ):
                    result = _submit_prep(
                        project,
                        config,
                        inventory_hash,
                        plans[job_label],
                        attempt_id,
                        prep_approval,
                        auth,
                        username,
                        prep_reason,
                    )
                    if result["ok"]:
                        st.success(result["message"])
                    elif result.get("uncertain"):
                        st.error(result["message"])
                    else:
                        st.warning(result["message"])
            else:
                st.info("Build a T1 preparation plan first.")

            try:
                prep_state = load_t1_prep_state(
                    default_prep_state_path(project, inventory_hash)
                )
            except Exception as exc:  # noqa: BLE001 - an unreadable state is displayed
                prep_state = {"records": {}}
                st.warning(ui.safe_error_text(exc))
            prep_rows = ui.prep_state_rows(prep_state)
            if prep_rows:
                st.dataframe(prep_rows, hide_index=True)

            record_keys = sorted((prep_state.get("records") or {}).keys())
            if record_keys:
                record_key = st.selectbox(
                    "Select T1 prep record",
                    record_keys,
                    key="fs_up_prep_rec_sel",
                    help=ui_help.resolve_tooltip("control.select_job"),
                )
                if st.button(
                    "Check T1 prep job status",
                    key="fs_up_prep_chk_btn",
                    help=ui_help.resolve_tooltip("side_effect.query_remote_status"),
                ):
                    result = _check_prep_record(
                        project, config, inventory_hash, record_key, auth, username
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
                    "Void approval id",
                    key="fs_up_void_approval",
                    help=ui_help.resolve_tooltip("control.set_job_option"),
                )
                void_reason = st.text_area(
                    "Void reason",
                    key="fs_up_void_reason",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )
                void_confirm = st.checkbox(
                    "I confirm absence was verified in accounting records",
                    key="fs_up_void_confirm",
                    help=ui_help.resolve_tooltip("gating.confirm_attestation"),
                )
                if st.button(
                    "Void absent T1 prep record",
                    key="fs_up_void_btn",
                    help=ui_help.resolve_tooltip("side_effect.void_fastsurfer_unconfirmed"),
                ):
                    if not void_confirm:
                        st.warning("Confirmation checkbox required.")
                    elif not _reason_ok(void_reason):
                        st.warning(
                            "A reason of at least ten characters is required."
                        )
                    else:
                        result = _void_prep_record(
                            project,
                            config,
                            inventory_hash,
                            record_key,
                            void_approval,
                            auth,
                            username,
                        )
                        if result["ok"]:
                            st.success(
                                f"Record reconciled: kind={result['outcome'].kind}"
                            )
                        else:
                            st.warning(result["message"])

            if st.button(
                "Verify T1 prep evidence",
                key="fs_up_ev_verify_btn",
                help=ui_help.resolve_tooltip("control.validate_inputs"),
            ):
                result = _verify_evidence(
                    project, config, inventory_hash, plans, auth, username
                )
                if result["rows"]:
                    st.dataframe(result["rows"], hide_index=True)
                if result["ok"]:
                    st.success("Verified T1 evidence saved for this inventory.")
                else:
                    st.warning(result["message"])

            if st.button(
                "Check saved T1 bundle",
                key="fs_up_ev_bundle_btn",
                help=ui_help.resolve_tooltip("control.validate_inputs"),
            ):
                result = _check_bundle(project, inventory_hash)
                if result["ok"]:
                    st.dataframe(result["rows"], hide_index=True)
                else:
                    st.warning(result["message"])


if __name__ == "__main__":
    render()
