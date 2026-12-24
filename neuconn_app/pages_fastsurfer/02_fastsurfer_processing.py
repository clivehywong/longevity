"""FastSurfer processing: image and pool gates, run creation and submission.

Nothing on this page connects to the cluster while it renders.  Every remote
call happens inside an explicit button handler, and a real submission is only
ever attempted against an ``intent="execute"`` DAG, so synthetic capability
evidence can never authorise a job.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

_APP_DIR = str(Path(__file__).resolve().parents[1])
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import streamlit as st

from utils import fastsurfer_ui_helpers as ui
from utils import ui_help
from utils.fastsurfer_approvals import (
    MIN_REASON_LENGTH,
    pilot_includes_for_inventory,
)
from utils.fastsurfer_cohort_view import (
    build_local_inventory,
    identity_evidence_for_session,
)
from utils.fastsurfer_hpc_adapter import (
    ConnectionOps,
    build_scheduler_snapshot,
    discover_inventory,
)
from utils.fastsurfer_run_service import (
    build_run_dag,
    build_run_spec,
    clear_stuck_cleaning_flag,
    create_run,
    load_capability_evidence,
    load_image_target,
    load_pool_inventory,
    load_pool_inventory_models,
    load_run,
    preview_action_script,
    record_capability_evidence,
    record_image_target,
    record_pool_inventory,
    submit_approved_action,
)
from utils.fastsurfer_scheduler import plan_submissions
from utils.fastsurfer_slurm import (
    STAGE_SEG,
    STAGE_SURF,
    AttemptRecord,
    build_stage_dag,
    resolve_task_output_root,
)
from utils.fastsurfer_spec import (
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    ImageCapabilityEvidence,
)
from utils.fastsurfer_t1_runner import load_verified_t1_bundle
from utils.fastsurfer_workflow import ImageMetadata, roster_session_keys
from utils.projects import auth_settings


# ---------------------------------------------------------------------------
# Context and small helpers (no widgets)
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


def _expected_image_sha(config):
    """The manifest digest hex the capability store requires."""

    try:
        metadata = ImageMetadata.from_config(config)
        return metadata.digest("manifest").split(":", 1)[1].lower()
    except Exception:  # noqa: BLE001 - an unreadable pin blocks the form
        return ""


def _build_inventory(project, config):
    pilot = pilot_includes_for_inventory(
        project,
        identity_evidence_lookup=lambda subject, session: identity_evidence_for_session(
            project, subject, session
        )["identity_evidence_sha256"],
    )
    return build_local_inventory(project, config, pilot_includes=pilot)


def _record_target(project, config, auth, username, sif_path, sif_sha, reason):
    try:
        payload = record_image_target(
            project,
            sif_path=sif_path,
            sif_sha256=sif_sha,
            reason=reason,
            auth=auth,
            username=username,
            config=config,
        )
        return {
            "ok": True,
            "message": "Image target recorded: "
            f"{ui.short_hash(payload.get('sif_sha256'))}",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _record_evidence(project, config, auth, username, values):
    try:
        evidence = ImageCapabilityEvidence(
            image_version=ImageMetadata.from_config(config).image_version,
            image_sha256=values["image_sha256"],
            sif_sha256=values["sif_sha256"],
            device=values["device"],
            supports_nv=bool(values["supports_nv"]),
            surfaces_supported=bool(values["surfaces_supported"]),
            verification_evidence_hash=values["verification_evidence_hash"],
            evidence_kind=values["evidence_kind"],
            verified_at=values["verified_at"],
            notes=("recorded through the FastSurfer processing page",),
        )
        record_capability_evidence(
            project,
            evidence=evidence,
            reason=values["reason"],
            auth=auth,
            username=username,
            config=config,
        )
        return {"ok": True, "message": "Capability evidence recorded."}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}


def _scan_pools(project, config, auth, username, node_map_text, gres_map_text, cap, reason):
    try:
        node_map = json.loads(node_map_text or "{}")
        gres_map = json.loads(gres_map_text or "{}")
    except (TypeError, ValueError) as exc:
        return {
            "ok": False,
            "pools": (),
            "limits": None,
            "message": f"Invalid JSON: {exc}",
        }
    if not isinstance(node_map, dict) or not isinstance(gres_map, dict):
        return {
            "ok": False,
            "pools": (),
            "limits": None,
            "message": "Both mappings must be JSON objects.",
        }
    try:
        partitions = tuple(
            (config.get("hpc", {}).get("resources", {}) or {}).get(
                "allowed_partitions"
            )
            or ()
        )
        with ui.open_hpc_connection(config) as connection:
            snapshot = discover_inventory(
                connection,
                verified_node_models=node_map,
                pool_gres=gres_map,
                user=str((config.get("hpc", {}) or {}).get("user") or ""),
                partitions=partitions,
                configured_global_cap=int(cap),
                timeout=30,
            )
        record_pool_inventory(
            project,
            snapshot,
            reason=reason,
            auth=auth,
            username=username,
            config=config,
        )
        return {"ok": True, "pools": snapshot.pools, "limits": snapshot.limits, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "pools": (), "limits": None, "message": ui.safe_error_text(exc)}


def _build_spec(project, config, auth, intent):
    try:
        inventory = _build_inventory(project, config)
        bundle = load_verified_t1_bundle(
            ui.verified_t1_bundle_path(project, inventory.inventory_hash),
            expected_inventory_hash=inventory.inventory_hash,
            local_bids_root=project.bids_dir,
        )
        target = load_image_target(project)
        if target is None:
            return {
                "ok": False,
                "spec": None,
                "inventory": inventory,
                "message": "Record an image target with its SIF SHA-256 first.",
            }
        spec = build_run_spec(
            project,
            config,
            inventory=inventory,
            t1_inputs=bundle,
            sif_path=str(target.get("sif_path", "")),
            sif_sha256=str(target.get("sif_sha256", "")),
            intent=intent,
            auth=auth,
        )
        return {"ok": True, "spec": spec, "inventory": inventory, "message": ""}
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "spec": None, "inventory": None, "message": ui.safe_error_text(exc)}


def _preview_spec(project, config, auth, attempt_id):
    """Build a plan-intent spec and report the execute DAG gate."""

    result = _build_spec(project, config, auth, "plan")
    if not result["ok"]:
        return result
    spec = result["spec"]
    try:
        pools, _limits = load_pool_inventory_models(project)
        dag = build_stage_dag(
            spec=spec,
            pools=pools,
            evidence=load_capability_evidence(project),
            attempts={},
            default_attempt=AttemptRecord(attempt_id=attempt_id, reason="initial"),
            intent="execute",
        )
        result["dag_ok"] = True
        result["dag_message"] = (
            f"Execute DAG gate passed with {len(dag.tasks)} tasks."
        )
    except Exception as exc:  # noqa: BLE001 - a gate refusal is displayed
        result["dag_ok"] = False
        result["dag_message"] = "Execute DAG gate blocked: " + ui.safe_error_text(exc)
    result["roster"] = list(roster_session_keys(spec))
    result["prep_bids_root"] = spec.remote.bids_root
    result["output_root"] = spec.remote.output_root
    return result


def _probe_existing_roots(project, config, spec, attempt_id):
    """Read-only probe of the task output roots this run would create."""

    wanted = []
    for session in spec.sessions:
        for stage in (STAGE_SEG, STAGE_SURF):
            wanted.append(resolve_task_output_root(spec, session, attempt_id, stage))
    roots = []
    try:
        with ui.open_hpc_connection(config) as connection:
            ops = ConnectionOps(connection, timeout=60)
            for path in wanted:
                result = ops.execute("test -d " + shlex.quote(path))
                if result.ok:
                    roots.append(path)
    except Exception as exc:  # noqa: BLE001 - a probe failure never creates a run
        return None, ui.safe_error_text(exc)
    return roots, ""


def _create_run(project, config, auth, username, attempt_id, reason):
    built = _build_spec(project, config, auth, "execute")
    if not built["ok"]:
        return {"ok": False, "message": built["message"]}
    spec = built["spec"]
    inventory = built["inventory"]
    roots, error = _probe_existing_roots(project, config, spec, attempt_id)
    if roots is None:
        return {"ok": False, "message": f"Pre-run root probe failed: {error}"}
    try:
        pools, _limits = load_pool_inventory_models(project)
        if not pools:
            return {
                "ok": False,
                "message": "Record a pool inventory before creating a run record.",
            }
        stored = load_pool_inventory(project) or {}
        limits_caps = stored.get("limits_caps") or {}
        create_run(
            project,
            spec=spec,
            inventory_hash=inventory.inventory_hash,
            attempts={},
            default_attempt=AttemptRecord(attempt_id=attempt_id, reason="initial"),
            pools=pools,
            limits_caps=limits_caps,
            pre_run_existing_roots=roots,
            reason=reason,
            auth=auth,
            username=username,
        )
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "message": ui.safe_error_text(exc)}

    try:
        run = load_run(project, spec.spec_hash)
        build_run_dag(run, load_capability_evidence(project), intent="plan")
    except Exception as exc:  # noqa: BLE001 - a collision is reported, never deleted
        return {
            "ok": False,
            "message": "The run record was created but its plan-intent DAG is "
            f"blocked: {ui.safe_error_text(exc)}. Register a new attempt or clear "
            "the pre-existing roots manually; nothing was removed.",
        }
    return {
        "ok": True,
        "message": f"Run record created for spec {ui.short_hash(spec.spec_hash)}.",
        "spec_hash": spec.spec_hash,
    }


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


def _plan_submissions(project, config, spec_hash):
    try:
        run = load_run(project, spec_hash)
        dag = build_run_dag(run, load_capability_evidence(project), intent="plan")
        pools = ui.run_pools(run)
        limits = ui.run_limits(run)
        sequence = ui.next_snapshot_sequence(run)
        with ui.open_hpc_connection(config) as connection:
            snapshot = build_scheduler_snapshot(
                connection,
                spec=run.spec,
                dag=dag,
                state=run.state,
                pools=pools,
                sequence=sequence,
                limits=limits,
                timeout=60,
            )
        decision = plan_submissions(snapshot=snapshot, dag=dag, state=run.state)
        return {
            "ok": True,
            "snapshot": snapshot,
            "decision": decision,
            "message": "",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "snapshot": None, "decision": None, "message": ui.safe_error_text(exc)}


def _render_script(project, spec_hash, action):
    try:
        return {
            "ok": True,
            "script": preview_action_script(project, spec_hash, action=action),
            "message": "",
        }
    except Exception as exc:  # noqa: BLE001 - an expected refusal is displayed
        return {"ok": False, "script": "", "message": ui.safe_error_text(exc)}


def _submit_actions(project, config, spec_hash, action_keys, auth, username, approval_id, reason):
    """Submit each selected action, stopping at the first refusal."""

    submitted = []
    try:
        run = load_run(project, spec_hash)
        build_run_dag(run, load_capability_evidence(project), intent="execute")
    except Exception as exc:  # noqa: BLE001 - the gate runs before any submission
        return {
            "ok": False,
            "rows": submitted,
            "message": "Execution gate blocked: " + ui.safe_error_text(exc),
        }

    with ui.open_hpc_connection(config) as connection:
        for index, action_key in enumerate(action_keys):
            try:
                current = load_run(project, spec_hash)
                dag = build_run_dag(
                    current, load_capability_evidence(project), intent="execute"
                )
                pools = ui.run_pools(current)
                limits = ui.run_limits(current)
                snapshot = build_scheduler_snapshot(
                    connection,
                    spec=current.spec,
                    dag=dag,
                    state=current.state,
                    pools=pools,
                    sequence=ui.next_snapshot_sequence(current),
                    limits=limits,
                    timeout=60,
                )
                decision = plan_submissions(
                    snapshot=snapshot, dag=dag, state=current.state
                )
                action = next(
                    (
                        item
                        for item in decision.actions
                        if item.action_key == action_key
                    ),
                    None,
                )
                if action is None:
                    return {
                        "ok": False,
                        "rows": submitted,
                        "message": f"{action_key} is no longer recommended; nothing "
                        f"further was submitted. Remaining: "
                        f"{', '.join(action_keys[index:])}",
                    }
                outcome = submit_approved_action(
                    connection,
                    project,
                    config,
                    spec_hash,
                    snapshot=snapshot,
                    action=action,
                    reason=reason,
                    auth=auth,
                    username=username,
                    approval_id=approval_id,
                    timeout=60,
                    dry_run=False,
                )
                submitted.append(
                    {
                        "Action": action_key,
                        "Job ID": outcome.job_id,
                        "Phase": outcome.phase,
                        "Script": ui.short_hash(outcome.script_sha256),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - stop the batch, report honestly
                return {
                    "ok": False,
                    "rows": submitted,
                    "message": ui.safe_error_text(exc)
                    + f" Remaining unattempted: {', '.join(action_keys[index:])}",
                }
    return {"ok": True, "rows": submitted, "message": "Selected actions submitted."}


# ---------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------


def render() -> None:
    """Render the FastSurfer processing page."""

    st.title("FastSurfer Processing")
    st.caption(ui_help.resolve_documentation("page.fastsurfer"))

    project, config, username, auth = _context()
    if project is None:
        st.warning("No active project is selected, so no FastSurfer run can be prepared.")
        return

    mapping, labels = ui.run_selector_labels(project)
    spec_hash = ""
    if labels:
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
            key="fs_pr_run_sel",
            help=ui_help.resolve_tooltip("control.select_job"),
        )
        spec_hash = mapping[selected]
        st.session_state[ui.SESSION_KEY_SPEC_HASH] = spec_hash
    else:
        st.info("No local FastSurfer run exists yet; create one below.")

    with st.expander("Image and pool gates", expanded=True):
        try:
            metadata = ImageMetadata.from_config(config)
            st.caption(
                "Configured target pin: version "
                f"{metadata.image_version}, reference {metadata.reference}."
            )
            st.caption(
                "The capability store requires this image SHA-256: "
                f"{_expected_image_sha(config)}"
            )
        except Exception as exc:  # noqa: BLE001 - an unreadable pin blocks execution
            st.warning(ui.safe_error_text(exc))

        sif_path = st.text_input(
            "Remote SIF path",
            key="fs_pr_sif_path",
            help=ui_help.resolve_tooltip("control.enter_path"),
        )
        sif_sha = st.text_input(
            "SIF digest value",
            key="fs_pr_sif_sha",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        image_reason = st.text_area(
            "Image target reason",
            key="fs_pr_img_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Record FastSurfer image target",
            key="fs_pr_img_btn",
            help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
        ):
            result = _record_target(
                project, config, auth, username, sif_path, sif_sha, image_reason
            )
            if result["ok"]:
                st.success(result["message"])
            else:
                st.warning(result["message"])

        evidence_image = st.text_input(
            "Evidence image digest",
            key="fs_pr_ev_img",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        evidence_sif = st.text_input(
            "Evidence SIF digest",
            key="fs_pr_ev_sif",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        evidence_device = st.selectbox(
            "Select capability device",
            ["cuda", "cpu"],
            key="fs_pr_ev_device",
            help=ui_help.resolve_tooltip("control.select_execution_target"),
        )
        evidence_kind = st.selectbox(
            "Select evidence kind",
            [EVIDENCE_RECORDED, EVIDENCE_SYNTHETIC],
            key="fs_pr_ev_kind",
            help=ui_help.resolve_tooltip("control.select_decision"),
        )
        evidence_nv = st.checkbox(
            "NV container support verified",
            key="fs_pr_ev_nv",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        evidence_surf = st.checkbox(
            "Surface support verified",
            key="fs_pr_ev_surf",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        evidence_hash = st.text_input(
            "Verification bundle digest",
            key="fs_pr_ev_hash",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        evidence_time = st.text_input(
            "Verification timestamp",
            key="fs_pr_ev_time",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        evidence_reason = st.text_area(
            "Capability reason",
            key="fs_pr_ev_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Record FastSurfer capability evidence",
            key="fs_pr_ev_btn",
            help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
        ):
            result = _record_evidence(
                project,
                config,
                auth,
                username,
                {
                    "image_sha256": evidence_image,
                    "sif_sha256": evidence_sif,
                    "device": evidence_device,
                    "supports_nv": evidence_nv,
                    "surfaces_supported": evidence_surf,
                    "verification_evidence_hash": evidence_hash,
                    "evidence_kind": evidence_kind,
                    "verified_at": evidence_time,
                    "reason": evidence_reason,
                },
            )
            if result["ok"]:
                st.success(result["message"])
            else:
                st.warning(result["message"])

        try:
            target = load_image_target(project)
        except Exception as exc:  # noqa: BLE001 - a corrupt store is displayed
            target = None
            st.warning(ui.safe_error_text(exc))
        if target is None:
            st.info("No image target is recorded yet.")
        else:
            st.caption(
                "Recorded SIF target: "
                f"{target.get('sif_path', '')} (SHA-256 "
                f"{ui.short_hash(target.get('sif_sha256'))})"
            )

        try:
            evidence_set = load_capability_evidence(project)
        except Exception as exc:  # noqa: BLE001 - a corrupt store is displayed
            evidence_set = None
            st.warning(ui.safe_error_text(exc))

        if evidence_set is not None:
            rows = ui.capability_rows(evidence_set)
            if rows:
                st.dataframe(rows, hide_index=True)
            gate = ui.execute_capability_gate(project, config, evidence_set)
            if gate["ready"]:
                st.success("Recorded capability evidence authorises real execution.")
            else:
                st.warning(
                    "Real execution is blocked: "
                    + "; ".join(gate["messages"])
                    + ". A 2.6.1 target pin is never capability evidence."
                )
            if gate["synthetic_present"]:
                st.warning(
                    "Synthetic capability evidence is present — real execution stays "
                    "blocked."
                )

        try:
            pools, _limits = load_pool_inventory_models(project)
        except Exception as exc:  # noqa: BLE001 - a corrupt store is displayed
            pools = ()
            st.warning(ui.safe_error_text(exc))
        pool_table = ui.pool_rows(pools)
        if pool_table:
            st.dataframe(pool_table, hide_index=True)
            unverified = [
                row["Partition"] for row in pool_table if row["Verified"] == "no"
            ]
            if unverified:
                st.warning(
                    "Unverified pools cannot be used for execution: "
                    + ", ".join(unverified)
                )
        else:
            st.info("No pool inventory is recorded yet.")

        st.caption(
            "sinfo describes what a partition offers; the --gres request comes only "
            "from the explicit pool GRES mapping below."
        )
        node_map_text = st.text_area(
            "Node model mapping JSON",
            value="{}",
            key="fs_pr_node_map",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        gres_map_text = st.text_area(
            "Pool GRES mapping JSON",
            value="{}",
            key="fs_pr_gres_map",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        cap_value = st.number_input(
            "Global job cap input",
            min_value=1,
            value=8,
            key="fs_pr_cap",
            help=ui_help.resolve_tooltip("control.enter_number"),
        )
        pool_reason = st.text_area(
            "Pool reason",
            key="fs_pr_pool_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Scan HPC resources",
            key="fs_pr_scan_btn",
            help=ui_help.resolve_tooltip("side_effect.scan_hpc"),
        ):
            result = _scan_pools(
                project,
                config,
                auth,
                username,
                node_map_text,
                gres_map_text,
                cap_value,
                pool_reason,
            )
            if result["ok"]:
                st.success("Pool inventory recorded.")
                st.dataframe(ui.pool_rows(result["pools"]), hide_index=True)
            else:
                st.warning(result["message"])

    with st.expander("Run specification and attempts", expanded=True):
        attempt_id = st.text_input(
            "Initial attempt label",
            value="a01",
            key="fs_pr_attempt",
            help=ui_help.resolve_tooltip("control.set_job_option"),
        )
        run_reason = st.text_area(
            "Run reason",
            key="fs_pr_run_reason",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        if st.button(
            "Build specification preview",
            key="fs_pr_spec_prev_btn",
            help=ui_help.resolve_tooltip("control.preview"),
        ):
            result = _preview_spec(project, config, auth, attempt_id)
            st.session_state["fs_preview_spec"] = result

        preview = st.session_state.get("fs_preview_spec") or {}
        if preview:
            if preview.get("ok"):
                if preview.get("dag_ok"):
                    st.success(preview.get("dag_message", ""))
                else:
                    st.warning(preview.get("dag_message", ""))
                st.caption("Roster: " + ", ".join(preview.get("roster") or []))
                st.caption(
                    "Preparation BIDS root: " + str(preview.get("prep_bids_root", ""))
                )
                st.caption("Output root: " + str(preview.get("output_root", "")))
                st.warning(
                    "Roster immutability: the session roster is fixed for this spec. "
                    "Adding sessions later requires a new spec and a new run state; "
                    "existing session roots never move."
                )
            else:
                st.warning(preview.get("message", ""))

        if st.button(
            "Create FastSurfer run record",
            key="fs_pr_create_btn",
            help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
        ):
            if not _reason_ok(run_reason):
                st.warning("A reason of at least ten characters is required.")
            else:
                result = _create_run(
                    project, config, auth, username, attempt_id, run_reason
                )
                if result["ok"]:
                    st.success(result["message"])
                    st.session_state[ui.SESSION_KEY_SPEC_HASH] = result["spec_hash"]
                else:
                    st.warning(result["message"])

        if spec_hash:
            try:
                run = load_run(project, spec_hash)
            except Exception as exc:  # noqa: BLE001 - a broken run is displayed
                run = None
                st.warning(ui.safe_error_text(exc))
            if run is not None:
                st.caption(
                    "Run "
                    f"{ui.short_hash(run.spec.spec_hash)} created by "
                    f"{run.meta.get('created_by', '')} at "
                    f"{run.meta.get('created_at', '')}"
                )
                st.dataframe(ui.task_status_rows(run), hide_index=True)
                attempt_table = ui.attempt_rows(run)
                if attempt_table:
                    st.dataframe(attempt_table, hide_index=True)
                if run.meta.get("cleaning"):
                    st.warning("A staging cleanup is recorded as in progress for this run.")

                reset_approval = st.text_input(
                    "Cleaning reset approval",
                    key="fs_pr_clr_approval",
                    help=ui_help.resolve_tooltip("control.set_job_option"),
                )
                reset_reason = st.text_area(
                    "Cleaning reset reason",
                    key="fs_pr_clr_reason",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )
                if st.button(
                    "Reset stuck cleaning flag",
                    key="fs_pr_clr_btn",
                    help=ui_help.resolve_tooltip("side_effect.write_fastsurfer_local_state"),
                ):
                    result = _reset_cleaning(
                        project,
                        spec_hash,
                        auth,
                        username,
                        reset_approval,
                        reset_reason,
                    )
                    if result["ok"]:
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])

    with st.expander("Adaptive submission planning", expanded=False):
        if not spec_hash:
            st.info("Select or create a run first.")
        else:
            plan_key = f"fs_last_plan_{spec_hash}"
            if st.button(
                "Preview submission plan",
                key="fs_pr_plan_prev_btn",
                help=ui_help.resolve_tooltip("control.preview"),
            ):
                result = _plan_submissions(project, config, spec_hash)
                st.session_state[plan_key] = result

            plan = st.session_state.get(plan_key) or {}
            if plan:
                if plan.get("ok"):
                    decision = plan["decision"]
                    st.dataframe(ui.action_rows(decision), hide_index=True)
                    blocked = ui.blocked_rows(decision)
                    if blocked:
                        st.dataframe(blocked, hide_index=True)
                    st.caption(
                        "Preview only: nothing was written and no job was submitted."
                    )
                else:
                    st.warning(plan.get("message", ""))

            decision = plan.get("decision") if plan.get("ok") else None
            action_keys = [
                action.action_key for action in tuple(getattr(decision, "actions", ()) or ())
            ]
            selected_actions = st.multiselect(
                "Select ready actions to submit",
                action_keys,
                key="fs_pr_actions",
                help=ui_help.resolve_tooltip("control.select_action_scope"),
            )
            if action_keys:
                render_key = st.selectbox(
                    "Select action to render",
                    action_keys,
                    key="fs_pr_render_sel",
                    help=ui_help.resolve_tooltip("control.select_action_scope"),
                )
                if st.button(
                    "Render script preview",
                    key="fs_pr_render_btn",
                    help=ui_help.resolve_tooltip("control.preview"),
                ):
                    action = next(
                        (
                            item
                            for item in decision.actions
                            if item.action_key == render_key
                        ),
                        None,
                    )
                    if action is None:
                        st.warning("The selected action is no longer available.")
                    else:
                        rendered = _render_script(project, spec_hash, action)
                        if rendered["ok"]:
                            with st.expander("Script preview (plan intent only)"):
                                st.code(rendered["script"], language="bash")
                            st.caption(
                                "Preview script only. Real submission uses an "
                                "execute-verified DAG and verified manifests."
                            )
                        else:
                            st.warning(rendered["message"])

            action_approval = st.text_input(
                "Action approval reference",
                key="fs_pr_act_approval",
                help=ui_help.resolve_tooltip("control.set_job_option"),
            )
            action_reason = st.text_area(
                "Action decision reason",
                key="fs_pr_act_reason",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            if st.button(
                "Submit selected FastSurfer actions",
                key="fs_pr_submit_btn",
                help=ui_help.resolve_tooltip("side_effect.submit_hpc_job"),
            ):
                if not selected_actions:
                    st.warning("Select at least one ready action first.")
                elif not _reason_ok(action_reason):
                    st.warning("A reason of at least ten characters is required.")
                else:
                    result = _submit_actions(
                        project,
                        config,
                        spec_hash,
                        selected_actions,
                        auth,
                        username,
                        action_approval,
                        action_reason,
                    )
                    if result["rows"]:
                        st.dataframe(result["rows"], hide_index=True)
                    if result["ok"]:
                        st.success(result["message"])
                    else:
                        st.warning(result["message"])


if __name__ == "__main__":
    render()
