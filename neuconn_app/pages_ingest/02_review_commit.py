"""Review converted series, mark bad images, and commit to BIDS."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import streamlit as st

from utils.auth import (
    audit_event,
    can_access_project,
    can_confirm_identity,
    current_account,
    is_admin,
)
from utils.bids_commit import CommitError, commit_job
from utils.bids_history import committed_bids_history
from utils.bids_recovery import RecoveryError, apply_bids_recovery, plan_bids_recovery
from utils.identity_cases import required_identity_cases, validate_review_note
from utils.identity_history import (
    compare_with_history,
    history_path,
    load_identity_history,
    series_identity_facts,
)
from utils.ingest_inventory_cache import (
    get_session_inventory,
    invalidate_session_inventory,
)
from utils.ingest_navigation import go_to_ingest_page
from utils.ingest_summary import COMMITTED_STATUSES, _select_jobs
from utils.review_navigation import (
    ReviewNavigationError,
    attempt_context_label,
    clear_attempt_plan_state,
    current_attempts_for_key,
    current_review_attempts,
    job_matches_key,
    normalize_session_key,
    newer_active_attempts,
    resolve_review_link,
    review_queue_keys,
    select_attempt_for_key,
)
from utils.session_keys import SessionKey
from utils.ingest_validation import (
    IngestValidationError,
    validate_ingest_target,
)
from utils.ingest_jobs import (
    archive_job_source,
    job_paths,
    list_jobs,
    load_job,
    update_job,
)
from utils.paths import PathSafetyError, atomic_write_json, ensure_within
from utils.projects import auth_settings
from utils.subject_admin import (
    ReassignError,
    _refresh_data_checks,
    apply_subject_migration,
    plan_subject_migration,
    reassign_job_subject,
)
from utils.subject_swap import SwapError, apply_subject_swap, plan_subject_swap
from utils.t1_identity import (
    DEFAULT_DUPLICATE_THRESHOLD,
    _session_from_reference,
    evaluate_identity,
    find_existing_t1,
    load_identity_registry,
    save_identity_registry,
)
from utils.within_session_identity import interpret_similarity
from utils import ui_help  # noqa: E402


ACTION_LABELS = {
    "include": "✅ Include",
    "exclude": "🚫 Exclude (bad)",
    "flag_fail": "⚠️ Import + flag Fail",
    "review": "❓ Needs decision",
}
ACTION_VALUES = {label: value for value, label in ACTION_LABELS.items()}


def _load_payload(job_dir: Path) -> Dict[str, Any]:
    path = job_paths(job_dir)["series_json"]
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _save_payload(job_dir: Path, payload: Dict[str, Any]) -> None:
    atomic_write_json(job_paths(job_dir)["series_json"], payload, mode=0o600)


def _status_badge(status: str) -> str:
    return {
        "pass": "✅ Pass",
        "warn": "⚠️ Warn",
        "fail": "❌ Fail",
        "unavailable": "⚠️ Unavailable",
        "not_applicable": "⚪ Not applicable",
    }.get(status, status)


def _identity_key_mismatch(identity: Dict[str, Any]) -> bool:
    code = str(identity.get("code") or "").strip()
    if code:
        return code == "identity_stored_key_mismatch"
    reason = str(identity.get("reason", "")).lower()
    return (
        "identity key" in reason
        or ("identity" in reason and "stored key" in reason)
        or ("patient identifier" in reason and "stored identity" in reason)
    )


def _status_from_score(
    score: Any, pass_threshold: Any, warn_threshold: Any
) -> str:
    try:
        value = float(score)
        pass_value = float(pass_threshold)
        warn_value = float(warn_threshold)
    except (TypeError, ValueError):
        return "fail"
    if not (math.isfinite(value) and math.isfinite(pass_value) and math.isfinite(warn_value)):
        return "fail"
    if value >= pass_value:
        return "pass"
    if value >= warn_value:
        return "warn"
    return "fail"


def _job_data_check_failed(job_dir: Path) -> bool:
    path = job_paths(Path(job_dir))["data_checks_json"]
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return True
    if not isinstance(data, dict):
        return True
    return str(data.get("status") or "").strip().lower() == "fail"


def _resolve_t1_after_key_update(
    identity: Dict[str, Any], target_session: str
) -> tuple[str, str, str]:
    try:
        score = float(identity.get("best_score"))
        pass_value = float(identity.get("threshold_pass", 1.12))
        warn_value = float(identity.get("threshold_warn", 1.08))
    except (TypeError, ValueError):
        return ("fail", "identity_t1_low", "")
    if not (math.isfinite(score) and math.isfinite(pass_value) and math.isfinite(warn_value)):
        return ("fail", "identity_t1_low", "")

    ceiling_pairs = []
    for pair in identity.get("pairs") or []:
        if not isinstance(pair, dict):
            continue
        try:
            pair_score = float(pair.get("score"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(pair_score) and pair_score >= DEFAULT_DUPLICATE_THRESHOLD:
            ceiling_pairs.append((pair_score, pair))
    ceiling_pairs.sort(key=lambda item: item[0], reverse=True)
    if ceiling_pairs:
        for _, pair in ceiling_pairs:
            ref_path = str(pair.get("reference_t1") or "").strip()
            ref_session = _session_from_reference(Path(ref_path)) if ref_path else ""
            if not target_session or not ref_session or ref_session != target_session:
                return ("fail", "identity_duplicate_session", ref_session)
    elif score >= DEFAULT_DUPLICATE_THRESHOLD:
        return ("fail", "identity_duplicate_session", "")

    resolved = _status_from_score(score, pass_value, warn_value)
    if resolved == "pass":
        return ("pass", "", "")
    if resolved == "warn":
        return ("warn", "identity_t1_warn", "")
    return ("fail", "identity_t1_low", "")


def _render_identity(
    identity: Dict[str, Any],
    user: Dict[str, Any],
    project: Any = None,
    job: Optional[Dict[str, Any]] = None,
    job_dir: Optional[Path] = None,
) -> bool:
    st.markdown("### T1 identity check")
    status = str(identity.get("status", "not_applicable"))
    st.markdown(f"**Status:** {_status_badge(status)}")
    if identity.get("best_score") is not None:
        st.caption(
            f"Best NMI: {float(identity['best_score']):.3f} "
            f"(pass ≥ {identity.get('threshold_pass')}, warn ≥ {identity.get('threshold_warn')})"
        )
    if identity.get("reason"):
        st.caption(str(identity["reason"]))

    overlay = ""
    pairs = identity.get("pairs") or []
    if pairs:
        overlay = pairs[0].get("overlay") or ""
    if overlay and Path(overlay).exists():
        st.image(overlay, caption="Reference (top) vs registered new T1w (bottom)")

    if status == "fail":
        st.error(
            "T1 identity failed. Import is blocked unless an administrator or "
            "authorized identity reviewer overrides it."
        )
    elif status == "warn":
        st.warning("T1 identity is in the warning band. Inspect the overlay before importing.")
    elif status == "unavailable":
        st.warning(
            "T1 identity could not be computed. Administrator or authorized "
            "identity reviewer review is required."
        )

    if (
        project is not None
        and job
        and job_dir is not None
        and can_confirm_identity(user)
        and status in ("warn", "fail")
        and _identity_key_mismatch(identity)
    ):
        _render_identity_key_update(project, job, Path(job_dir), identity, user)

    return status in ("pass", "not_applicable")


def _render_identity_key_update(
    project: Any,
    job: Dict[str, Any],
    job_dir: Path,
    identity: Dict[str, Any],
    user: Dict[str, Any],
) -> None:
    """Authorized identity-reviewer action: adopt this job's DICOM identity key.

    Older registry entries used a name-inclusive key, so a legitimate spelling
    change (LIANG vs KIANG) shows up as a key mismatch even when the T1 image
    check passes. An administrator or delegated identity reviewer — a valid,
    enabled account explicitly granted the ``identity_confirm`` capability —
    confirms once per subject and the registry is rewritten; the decision is
    recorded in the job directory. Authorized identity reviewers may also
    update the stored key when T1 failed/duplicated or DICOM ``data_checks``
    failed; duplicate-session and low-NMI failures remain active and an
    explicit audited override is still required to commit.

    The capability is re-checked against a freshly resolved account record
    immediately before the registry write, so a revoked or disabled account
    cannot mutate a stored identity key from a stale session.
    """

    subject = str(job.get("subject", ""))
    job_dir = Path(job_dir)
    payload = _load_payload(job_dir) if job_dir.exists() else {}
    key_suffix = job_dir.name
    hashes = {
        str(entry.get("identity_hash"))
        for entry in payload.get("series", [])
        if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
        and entry.get("identity_hash")
    }

    with st.expander("🔑 Identity reviewer: update the stored identity key"):
        st.caption(
            "Use this only when the DICOM identifiers are correct for this "
            "participant and the T1 images match. The subject's stored identity "
            "key is replaced with the one from this job."
        )
        if len(hashes) != 1:
            st.warning(
                "This job does not have exactly one DICOM patient identity. "
                "Exclude the foreign series first."
            )
            return
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        reason = st.text_area(
            "Reason (required)",
            key=f"identity_key_reason_{key_suffix}",
            placeholder="PatientName spelling differs between sessions; same PatientID and birth date.",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        st.caption(ui_help.inline_guidance("gating.confirm_attestation"))
        confirm = st.checkbox(
            "I confirm these DICOM identifiers belong to this participant",
            key=f"identity_key_confirm_{key_suffix}",
            help=ui_help.resolve_tooltip("gating.confirm_attestation"),
        )
        target_session = str(job.get("session") or "")
        preview_status, preview_code, _ = _resolve_t1_after_key_update(
            identity, target_session
        )
        preview_data_fail = _job_data_check_failed(job_dir)
        preview_needs_override = (
            preview_status not in ("pass", "warn") or preview_data_fail
        )
        if preview_needs_override:
            if preview_code == "identity_duplicate_session":
                st.warning(
                    "This T1w appears to duplicate another session. "
                    "Updating the stored identity key keeps the duplicate-session "
                    "failure active; an explicit audited override is still required to commit."
                )
            elif preview_data_fail:
                st.warning(
                    "DICOM identity/data checks failed. "
                    "Updating the stored identity key does not clear the DICOM check "
                    "failure; an explicit audited override is still required to commit."
                )
            else:
                st.warning(
                    "T1 image identity did not pass. "
                    "Updating the stored identity key keeps the T1 failure active; "
                    "an explicit audited override is still required to commit."
                )
        st.caption(ui_help.inline_guidance("admin.update_identity_key"))
        if st.button(
            "Update identity key",
            disabled=not (confirm and reason.strip()),
            key=f"identity_key_button_{key_suffix}",
            help=ui_help.resolve_tooltip("admin.update_identity_key"),
        ):
            history = load_identity_history(history_path(project.identity_dir, subject))
            ref_names = {
                str(name).strip()
                for record in (history.get("sessions") or {}).values()
                if isinstance(record, dict)
                for name in (record.get("patient_name") or [])
                if str(name or "").strip()
            }
            try:
                validate_review_note(reason, job_dir, extra_names=ref_names)
            except ValueError as exc:
                st.error(str(exc))
                return
            # Re-authorize immediately before the stored identity key changes.
            # Rendering the panel is not proof of authority: the account may
            # have been disabled, deleted, stripped of identity_confirm or
            # removed from this project since this page was drawn.
            account = current_account(
                auth_settings(), str(user.get("username", ""))
            )
            if (
                account is None
                or not can_access_project(account, project.id)
                or not can_confirm_identity(account)
            ):
                st.error(
                    "Your account is no longer authorized to update a stored "
                    "identity key in this project. Sign in again or ask an "
                    "administrator."
                )
                return
            # Session-level guard kept as a second, independent check: the
            # freshly resolved account above is authoritative, and the session
            # record must still carry the capability this panel was drawn with.
            if not can_confirm_identity(user):
                st.error(
                    "Administrator or authorized identity reviewer access is required."
                )
                return
            resolved, resolved_code, dup_ref_session = _resolve_t1_after_key_update(
                identity, target_session
            )
            data_check_fail = _job_data_check_failed(job_dir)
            new_hash = hashes.pop()
            registry_path = Path(project.identity_dir) / f"{subject}.json"
            old_hash = str(
                load_identity_registry(registry_path).get(subject, "")
            )
            try:
                save_identity_registry(
                    registry_path,
                    subject,
                    new_hash,
                    actor=account["username"],
                    project_id=project.id,
                    require_identity_confirm=True,
                )
            except PermissionError as exc:
                st.error(str(exc))
                return
            atomic_write_json(
                job_dir / "identity_key_update.json",
                {
                    "subject": subject,
                    "actor": account["username"],
                    "role": account["role"],
                    "reason": reason.strip(),
                    "old_hash": old_hash,
                    "new_hash": new_hash,
                    "previous_t1_status": str(identity.get("status", "")),
                    "resolved_t1_status": resolved,
                    "resolved_t1_code": resolved_code,
                    "data_check_fail": data_check_fail,
                },
                mode=0o600,
            )
            try:
                audit_event(
                    auth_settings(),
                    "identity_key_updated",
                    username=account["username"],
                    role=account["role"],
                    project=project.id,
                    job_id=job_dir.name,
                    subject=subject,
                    session=target_session,
                    resolved_t1_status=resolved,
                    resolved_t1_code=resolved_code,
                    data_check_fail=data_check_fail,
                    reason=reason.strip(),
                )
            except Exception:
                pass
            identity["status"] = resolved
            identity["code"] = resolved_code
            if resolved_code == "identity_duplicate_session":
                dup_label = dup_ref_session or "another session"
                identity["reason"] = (
                    f"Identity key updated by {account['username']}: {reason.strip()} "
                    f"This T1w appears to duplicate {dup_label} "
                    f"(Best NMI {float(identity.get('best_score') or 0):.3f}); "
                    "duplicate session remains blocked."
                )
            else:
                identity["reason"] = (
                    f"Identity key updated by {account['username']}: "
                    f"{reason.strip()} "
                    f"Best NMI {float(identity.get('best_score') or 0):.3f}."
                )
            atomic_write_json(job_paths(job_dir)["identity_json"], identity, mode=0o600)
            update_job(job_dir, t1_status=resolved, t1_best_score=identity.get("best_score"))
            st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
            st.session_state.pop(f"identity_cases_{project.id}", None)
            st.success(f"Identity key updated. T1 status is now {resolved}.")
            st.rerun()


def _render_within_session_identity(job_dir: Path) -> None:
    path = Path(job_dir) / "within_session_identity.json"
    st.markdown("### Within-session image similarity")
    if not path.exists():
        st.info(
            "Within-session similarity has not been computed for this older job. "
            "New ingest jobs compute it before review."
        )
        return
    data = json.load(open(path, "r", encoding="utf-8"))
    pairs = data.get("pairs") or []
    if not pairs:
        st.info("No eligible within-session comparisons were found.")
        return
    st.caption(
        "Computed before BIDS commit. NMI is supporting evidence; no uncalibrated "
        "cross-modality hard-fail threshold is applied. T1w: ≥1.12 supports same "
        "participant, 1.08–1.12 borderline, <1.08 low, ≥1.98 possible duplicate."
    )
    rows = []
    for index, pair in enumerate(pairs):
        rows.append(
            {
                "Pair": index,
                "Type": pair.get("kind"),
                "Modality": pair.get("modality"),
                "Candidate": f"{pair.get('candidate_series')} · {pair.get('candidate_description')}",
                "Reference": f"{pair.get('reference_series')} · {pair.get('reference_description')}",
                "NMI": pair.get("score") if pair.get("score") is not None else "Not available",
                "Interpretation": interpret_similarity(
                    pair.get("score"),
                    modality=str(pair.get("modality", "")),
                    kind=str(pair.get("kind", "")),
                ),
                "Status": pair.get("status"),
            }
        )
    st.dataframe(rows, use_container_width=True, hide_index=True)
    overlay_options = {
        index: pair for index, pair in enumerate(pairs)
        if pair.get("overlay") and Path(pair["overlay"]).exists()
    }
    if overlay_options:
        selected = st.selectbox(
            "Within-session overlay",
            list(overlay_options),
            format_func=lambda index: (
                f"{pairs[index].get('modality')}: series "
                f"{pairs[index].get('candidate_series')} vs {pairs[index].get('reference_series')}"
            ),
            key=f"within_session_overlay_{job_dir.name}",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        st.image(
            pairs[selected]["overlay"],
            caption="Reference (top) versus registered candidate (bottom)",
        )


def _render_data_checks(checks: Dict[str, Any]) -> None:
    st.markdown("### DICOM data checks")
    if not checks:
        st.info("No DICOM consistency report is available for this job.")
        return
    status = str(checks.get("status", "unknown"))
    st.markdown(f"**Status:** {_status_badge(status)}")
    match = checks.get("subject_id_match")
    if match is True:
        st.caption("PatientID matches the target subject ID.")
    elif match is False:
        st.caption("PatientID does **not** match the target subject ID.")
    for failure in checks.get("failures", []):
        st.error(str(failure))
    for warning in checks.get("warnings", []):
        st.warning(str(warning))
    gaps = checks.get("instance_gaps") or []
    if gaps:
        for gap in gaps:
            numbers = gap.get("missing_numbers") or []
            number_text = (
                f" — missing numbers: {', '.join(str(n) for n in numbers)}"
                if numbers
                else ""
            )
            st.warning(
                f"Series {gap.get('series_number')} "
                f"({gap.get('description', '')}): "
                f"{gap.get('missing_instances')} missing DICOM instance(s)"
                f"{number_text}"
            )


def _job_t1_paths(job_dir: Path) -> List[Path]:
    """Return included T1w NIfTIs from a job, if available."""
    try:
        payload = _load_payload(job_dir)
    except Exception:
        return []
    paths: List[Path] = []
    for entry in payload.get("series", []):
        mapping = entry.get("mapping", {})
        primary = entry.get("primary_output") or mapping.get("primary_output") or {}
        if (
            mapping.get("suffix") == "T1w"
            and mapping.get("action") in ("include", "flag_fail")
            and primary.get("nifti")
        ):
            paths.append(Path(primary["nifti"]))
    return paths


def _matches_protocol_focus(entry: Dict[str, Any], sequence: str) -> bool:
    """Return whether a series matches the dashboard protocol sequence label."""

    sequence = str(sequence or "").strip().lower()
    if not sequence:
        return False
    mapping = entry.get("mapping", {})
    values = [
        mapping.get("label"),
        mapping.get("suffix"),
        mapping.get("target"),
        mapping.get("target_path"),
        entry.get("description"),
    ]
    return any(sequence in str(value or "").lower() for value in values)


def _render_bids_history(project, user) -> None:
    history = committed_bids_history(project)
    history_without_jobs = sum(row["Ingest job"] == "No ingest job" for row in history)
    with st.expander(
        f"📚 Committed BIDS history ({len(history)} sessions; "
        f"{history_without_jobs} without ingest jobs)",
        expanded=False,
    ):
        st.caption(
            "This includes historical committed BIDS sessions that are absent "
            "from the ingest job store. Recovering creates job metadata without "
            "changing BIDS or DICOM sources; subsequent migration/uncommit safeguards "
            "still apply."
        )
        history_filter = st.text_input(
            "Filter committed BIDS history",
            placeholder="e.g. 902 or sub-902 / ses-02",
            key="review_bids_history_filter",
            help=ui_help.resolve_tooltip("control.filter_list"),
).strip().lower()
        filtered_history = [
            row for row in history
            if not history_filter
            or history_filter in f"{row['Subject']} / {row['Session']}".lower()
        ]
        if filtered_history:
            st.dataframe(filtered_history, use_container_width=True, hide_index=True)
        else:
            st.info("No committed BIDS sessions match this filter.")

        recoverable = [
            row for row in filtered_history if row["Ingest job"] == "No ingest job"
        ]
        if not recoverable:
            return
        st.markdown("### Recover a committed session")
        options = {
            f"{row['Subject']} / {row['Session']}": row
            for row in recoverable
        }
        selected_pair = st.selectbox(
            "BIDS-only session to recover",
            list(options),
            key="bids_recovery_pair",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        plan_key = "bids_recovery_plan"
        if st.button("Preview recovery", key="preview_bids_recovery", help=ui_help.resolve_tooltip("control.preview")):
            try:
                row = options[selected_pair]
                st.session_state[plan_key] = plan_bids_recovery(
                    project, row["Subject"], row["Session"]
                )
            except RecoveryError as exc:
                st.error(str(exc))
                st.session_state.pop(plan_key, None)
        plan = st.session_state.get(plan_key)
        if plan:
            planned_pair = f"{plan['subject']} / {plan['session']}"
            if planned_pair != selected_pair:
                st.session_state.pop(plan_key, None)
                plan = None
        if plan:
            columns = st.columns(4)
            columns[0].metric("NIfTI series", plan["nifti_count"])
            columns[1].metric(
                "DICOM source", "Found" if plan.get("dicom_source") else "Not found"
            )
            columns[2].metric("Derivative references", len(plan.get("derivatives") or []))
            columns[3].metric(
                "Active HPC reference", "Yes" if plan.get("workflow_block") else "No"
            )
            if plan.get("dicom_source"):
                st.caption(f"DICOM source: `{plan['dicom_source']}`")
            else:
                st.warning(
                    "No DICOM source was found. Recovery is still possible, but "
                    "identity verification will be limited."
                )
            if plan.get("derivatives") or plan.get("workflow_block"):
                st.warning(
                    "Recovery itself is allowed, but uncommit/migration remains "
                    "blocked until the derivative or active-HPC references are cleared."
                )
            st.caption(
                "Recovery creates staged NIfTI copies and links source DICOMs. "
                "It does not modify BIDS, inbox folders, or archived DICOMs."
            )
            admin = is_admin(user)
            if not admin:
                st.caption("Administrator access is required to apply recovery.")
            confirmation = st.text_input(
                "Type RECOVER to confirm", key="bids_recovery_confirmation",
                help=ui_help.resolve_tooltip("control.type_confirmation"),
            )
            st.caption(ui_help.inline_guidance("side_effect.apply_bids_recovery"))
            if st.button(
                "Apply recovery",
                type="primary",
                disabled=not admin or confirmation.strip() != "RECOVER",
                key="apply_bids_recovery",
                help=ui_help.resolve_tooltip("side_effect.apply_bids_recovery"),
            ):
                try:
                    record = apply_bids_recovery(
                        project,
                        plan,
                        str(user.get("username", "unknown")),
                        is_admin=admin,
                        session_key=SessionKey(
                            project.id, plan["subject"], plan["session"]
                        ),
                    )
                    st.session_state.pop(plan_key, None)
                    recovered_key = SessionKey(
                        project.id, record["subject"], record["session"]
                    )
                    st.session_state["ingest_review_key"] = recovered_key
                    st.session_state["ingest_review_pair"] = recovered_key.pair
                    st.session_state["ingest_review_job"] = record["job_id"]
                    st.query_params["review_job"] = record["job_id"]
                    _write_review_session_query(recovered_key)
                    st.session_state["review_queue_filter"] = "Committed"
                    st.session_state["bids_recovery_success"] = (
                        f"Recovered {planned_pair} into job {record['job_id']}. "
                        "BIDS and DICOM sources were not modified."
                    )
                    invalidate_session_inventory(project)
                    st.rerun()
                except RecoveryError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.exception(exc)


_REVIEW_SESSION_PARAMS = ("review_project", "review_subject", "review_session")
_REVIEW_FOCUS_PARAMS = ("review_code", "review_sequence")


def _clear_review_link_state() -> None:
    for param in (*_REVIEW_SESSION_PARAMS, *_REVIEW_FOCUS_PARAMS, "review_job"):
        st.query_params.pop(param, None)
    for key in ("ingest_review_job", "ingest_review_key", "ingest_review_pair"):
        st.session_state.pop(key, None)


def _requested_review_key(project) -> Optional[SessionKey]:
    values = [
        str(st.query_params.get(param, "") or "").strip()
        for param in _REVIEW_SESSION_PARAMS
    ]
    if not any(values):
        return None
    if not all(values):
        raise ReviewNavigationError(
            "Review session links require review_project, review_subject, and review_session"
        )
    project_id, subject, session = values
    return SessionKey(project_id, subject, session)


def _write_review_session_query(key: SessionKey) -> None:
    st.query_params["review_project"] = key.project_id
    st.query_params["review_subject"] = key.subject
    st.query_params["review_session"] = key.session


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    auth = st.session_state.get("auth_settings") or {}
    admin = is_admin(user)
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header("🔎 Review & Commit")
    if st.session_state.get("review_mapping_notice"):
        st.success(st.session_state.pop("review_mapping_notice"))
    if st.session_state.get("bids_recovery_success"):
        st.success(st.session_state.pop("bids_recovery_success"))

    # Canonical session pairs come from the read-only inventory. Physical BIDS
    # presence determines the Committed queue; jobs supply exact attempt metadata.
    rescan = st.button(
        "🔄 Rescan sessions",
        key="review_rescan_inventory",
        help=ui_help.resolve_tooltip("control.rescan"),
    )
    try:
        inventory = get_session_inventory(project, rescan=rescan)
    except IngestValidationError as exc:
        st.error(str(exc))
        return
    inventory_by_key = {record.key: record for record in inventory}
    all_jobs = current_review_attempts(list_jobs(project, limit=100000))
    queues = review_queue_keys(inventory)
    if not queues["All"]:
        _render_bids_history(project, user)
        st.info("No sessions are ready for review. Upload a DICOM session first.")
        return

    pending_pairs = queues["Needs review"]
    failed_pairs = queues["Failed"]
    committed_pairs = queues["Committed"]

    top = st.columns(3)
    top[0].metric("Pending review", len(pending_pairs))
    top[1].metric("Committed in BIDS", len(committed_pairs))
    top[2].metric("Failed", len(failed_pairs))

    _render_bids_history(project, user)

    default_filter = (
        "Needs review"
        if pending_pairs
        else (
            "Failed"
            if failed_pairs
            else ("Committed" if committed_pairs else "All")
        )
    )
    st.caption(
        "Older pending or failed duplicates are superseded by newer committed data. "
        "Committed counts physical BIDS sessions, including sessions without jobs. "
        "Jobs & History remains available for audit."
    )
    filter_choice = st.radio(
        "Show sessions",
        ["Needs review", "Failed", "Committed", "All"],
        index=["Needs review", "Failed", "Committed", "All"].index(default_filter),
        horizontal=True,
        key="review_queue_filter",
        help=ui_help.resolve_tooltip("control.filter_list"),
    )
    session_keys = list(queues[filter_choice])

    preferred_job_id = str(
        st.query_params.get("review_job")
        or st.session_state.get("ingest_review_job")
        or ""
    )
    try:
        requested_key = _requested_review_key(project)
        preferred_key, preferred_job_id = resolve_review_link(
            project,
            all_jobs,
            requested_key=requested_key,
            job_id=preferred_job_id,
        )
    except ReviewNavigationError as exc:
        st.error(
            f"{exc}. The invalid link was cleared; select a subject/session manually."
        )
        _clear_review_link_state()
        preferred_job_id = ""
        preferred_key = None

    if preferred_key and preferred_key not in session_keys:
        session_keys.append(preferred_key)
        session_keys.sort()
    if not session_keys:
        st.success("Nothing in this queue.")
        return
    try:
        previous_key = normalize_session_key(
            project,
            st.session_state.get("ingest_review_key")
            or st.session_state.get("ingest_review_pair"),
        )
    except ReviewNavigationError:
        _clear_review_link_state()
        previous_key = None
    selected_key_index = (
        session_keys.index(previous_key)
        if previous_key in session_keys
        else (
            session_keys.index(preferred_key)
            if preferred_key in session_keys
            else 0
        )
    )
    selected_key = st.selectbox(
        "Subject / session",
        session_keys,
        index=selected_key_index,
        format_func=lambda key: f"{key.subject} / {key.session}",
        key=f"review_pair_select_{previous_key}",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    if selected_key != previous_key:
        clear_attempt_plan_state()
        for param in _REVIEW_FOCUS_PARAMS:
            st.query_params.pop(param, None)
        if preferred_key is not None and selected_key != preferred_key:
            preferred_job_id = ""
            st.session_state.pop("ingest_review_job", None)
            st.query_params.pop("review_job", None)
    st.session_state["ingest_review_key"] = selected_key
    st.session_state["ingest_review_pair"] = selected_key.pair
    _write_review_session_query(selected_key)

    current_index = session_keys.index(selected_key)
    nav_prev, nav_next, nav_note = st.columns([1, 1, 4])
    if nav_prev.button("◀ Previous", disabled=current_index == 0, use_container_width=True, help=ui_help.resolve_tooltip("control.navigate_queue")):
        target = session_keys[current_index - 1]
        st.session_state["ingest_review_key"] = target
        st.session_state["ingest_review_pair"] = target.pair
        st.session_state.pop("ingest_review_job", None)
        st.query_params.pop("review_job", None)
        for param in _REVIEW_FOCUS_PARAMS:
            st.query_params.pop(param, None)
        st.rerun()
    if nav_next.button(
        "Next ▶",
        disabled=current_index >= len(session_keys) - 1,
        use_container_width=True,
        help=ui_help.resolve_tooltip("control.navigate_queue"),
    ):
        target = session_keys[current_index + 1]
        st.session_state["ingest_review_key"] = target
        st.session_state["ingest_review_pair"] = target.pair
        st.session_state.pop("ingest_review_job", None)
        st.query_params.pop("review_job", None)
        for param in _REVIEW_FOCUS_PARAMS:
            st.query_params.pop(param, None)
        st.rerun()
    nav_note.caption(f"{current_index + 1} of {len(session_keys)} sessions in this queue")

    record = inventory_by_key.get(selected_key)
    attempt_jobs = current_attempts_for_key(all_jobs, selected_key)
    if not attempt_jobs:
        st.session_state.pop("ingest_review_job", None)
        st.query_params.pop("review_job", None)
        if record and record.bids_present:
            st.success("Committed BIDS session is present.")
            st.code(record.bids_path, language="text")
            st.info(
                "This historical session has no ingest-job attempt. Use Committed "
                "BIDS history above to preview guarded recovery into job metadata; "
                "BIDS and DICOM sources are not changed by that preview."
            )
        else:
            st.warning("No visible ingest attempt is available for this session.")
        return
    if filter_choice == "Needs review":
        attempt_jobs.sort(key=lambda job: job.get("status") != "review_ready")
    elif filter_choice == "Failed":
        attempt_jobs.sort(key=lambda job: job.get("status") != "failed")
    elif filter_choice == "Committed":
        attempt_jobs.sort(
            key=lambda job: job.get("status") not in ("committed", "completed")
        )
    labels = {}
    for job in attempt_jobs:
        icon = {
            "review_ready": "🟡",
            "committed": "✅",
            "completed": "✅",
            "failed": "❌",
        }.get(
            job.get("status", ""), "⚪"
        )
        labels[job["job_id"]] = (
            f"{icon} {attempt_context_label(job)} — {job.get('job_id')}"
        )
    attempt_ids = list(labels)
    preferred_attempt = select_attempt_for_key(
        attempt_jobs, selected_key, preferred_job_id
    )
    if preferred_job_id and preferred_attempt is None:
        st.error(
            f"Attempt {preferred_job_id} is not available for "
            f"{selected_key.subject} / {selected_key.session}. The invalid "
            "attempt link was cleared; select an attempt manually."
        )
        st.session_state.pop("ingest_review_job", None)
        st.query_params.pop("review_job", None)
    default_index = (
        attempt_ids.index(preferred_attempt["job_id"]) if preferred_attempt else 0
    )
    previous_attempt = st.session_state.get("ingest_review_job", "")
    selected = st.selectbox(
        "Attempt",
        attempt_ids,
        index=default_index,
        format_func=lambda key: labels[key],
        key="review_job_select",
        help=ui_help.resolve_tooltip("control.select_job"),
    )
    if selected != previous_attempt:
        clear_attempt_plan_state()
        for param in _REVIEW_FOCUS_PARAMS:
            st.query_params.pop(param, None)
    st.session_state["ingest_review_job"] = selected
    st.query_params["review_job"] = selected

    job_dir = project.job_dir(selected)
    job = load_job(job_dir)
    newer_attempts = newer_active_attempts(all_jobs, job)
    if not job_matches_key(job, selected_key):
        st.error(
            "The selected attempt changed or no longer belongs to this "
            "project/subject/session. Reload the session before taking any action."
        )
        _clear_review_link_state()
        return
    if not job_paths(job_dir)["series_json"].exists():
        st.warning("This job has no series summary yet. Check Jobs & History for errors.")
        return

    payload = _load_payload(job_dir)
    series: List[Dict[str, Any]] = payload.get("series", [])
    identity_path = job_paths(job_dir)["identity_json"]
    identity: Dict[str, Any] = {}
    if identity_path.exists():
        with open(identity_path, "r", encoding="utf-8") as handle:
            identity = json.load(handle)

    data_checks_path = job_paths(job_dir)["data_checks_json"]
    data_checks: Dict[str, Any] = {}
    if data_checks_path.exists():
        with open(data_checks_path, "r", encoding="utf-8") as handle:
            data_checks = json.load(handle)

    st.caption(f"Subject: `{job.get('subject')}` · Session: `{job.get('session')}`")
    patient_names = sorted(
        {
            str(entry.get("patient_name", "")).strip()
            for entry in series
            if str(entry.get("patient_name", "")).strip()
        }
    )
    if patient_names:
        st.markdown(
            "**DICOM PatientName for this upload:** "
            + "; ".join(patient_names)
        )
    identity_history = load_identity_history(
        history_path(project.identity_dir, str(job.get("subject", "")))
    )
    other_names = {
        session: record.get("patient_name") or []
        for session, record in (identity_history.get("sessions") or {}).items()
        if session != job.get("session") and record.get("patient_name")
    }
    for other in list_jobs(project, limit=100000):
        if (
            other.get("job_id") == job.get("job_id")
            or other.get("subject") != job.get("subject")
            or other.get("session") == job.get("session")
            or other.get("status") not in (COMMITTED_STATUSES | {"review_ready"})
        ):
            continue
        other_path = Path(other["_job_dir"]) / "series.json"
        if not other_path.exists():
            continue
        try:
            other_payload = json.load(open(other_path, "r", encoding="utf-8"))
        except Exception:
            continue
        names = sorted(
            {
                str(entry.get("patient_name", "")).strip()
                for entry in other_payload.get("series", [])
                if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
                and str(entry.get("patient_name", "")).strip()
            }
        )
        if names:
            other_names[str(other.get("session"))] = sorted(
                set(other_names.get(str(other.get("session")), [])) | set(names)
            )
    if other_names:
        st.caption(
            "PatientName recorded for other sessions: "
            + "; ".join(
                f"{session} = {', '.join(names)}"
                for session, names in sorted(other_names.items())
            )
        )
    if len(patient_names) > 1:
        st.error(
            "This upload contains multiple PatientName values. Verify the study "
            "record and exclude any series belonging to another participant."
        )

    if job.get("status") not in COMMITTED_STATUSES:
        with st.expander("🔀 Reassign this job to a different subject/session", expanded=False):
            st.caption(
                "Use this before commit if the upload was assigned to the wrong "
                "subject. No BIDS files are moved by this action."
            )
            reassign_subject = st.text_input(
                "New subject ID",
                value=str(job.get("subject", "")),
                key=f"reassign_subject_{selected}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
            )
            reassign_session = st.text_input(
                "New session",
                value=str(job.get("session", "")),
                key=f"reassign_session_{selected}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
            )
            st.caption(ui_help.inline_guidance("gating.confirm_attestation"))
            confirm_reassign = st.checkbox(
                "I confirm this job belongs to the new subject/session",
                key=f"reassign_confirm_{selected}",
                help=ui_help.resolve_tooltip("gating.confirm_attestation"),
            )
            st.caption(ui_help.inline_guidance("side_effect.reassign_ingest_job"))
            if st.button(
                "Reassign job",
                disabled=not confirm_reassign,
                key=f"reassign_button_{selected}",
                help=ui_help.resolve_tooltip("side_effect.reassign_ingest_job"),
            ):
                try:
                    result = reassign_job_subject(
                        project,
                        job_dir,
                        reassign_subject,
                        reassign_session,
                        str(user.get("username", "unknown")),
                    )
                    if not result.get("changed"):
                        st.info(result.get("reason", "No change."))
                    else:
                        st.success(
                            f"Reassigned to {result['new_subject']} / "
                            f"{result['new_session']}. Data check: "
                            f"{result['data_check_status']}."
                        )
                        invalidate_session_inventory(project)
                        st.rerun()
                except ReassignError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.exception(exc)

        with st.expander("🔁 Swap subject with another pending job", expanded=False):
            st.caption(
                "Use this when two uncommitted jobs were assigned to the wrong "
                "participants. The jobs exchange subjects but keep their sessions. "
                "BIDS and source DICOMs are not modified. Both jobs are backed up, "
                "and either failure restores both jobs."
            )
            swap_candidates = []
            for other in list_jobs(project, limit=100000):
                if (
                    other.get("job_id") != str(job.get("job_id", selected))
                    and other.get("status") == "review_ready"
                    and other.get("subject") != job.get("subject")
                ):
                    swap_candidates.append(other)
            if not swap_candidates:
                st.info("No other pending job is available for a subject swap.")
            else:
                swap_labels = {
                    str(other["job_id"]): (
                        f"{other['job_id']} — {other.get('subject')} / "
                        f"{other.get('session')}"
                    )
                    for other in swap_candidates
                }
                swap_target = st.selectbox(
                    "Pending job to swap with",
                    list(swap_labels),
                    format_func=lambda value: swap_labels[value],
                    key=f"swap_target_{selected}",
                    help=ui_help.resolve_tooltip("control.select_job"),
                )
                swap_plan_key = f"swap_plan_{selected}"
                if st.button("Preview subject swap", key=f"preview_swap_{selected}", help=ui_help.resolve_tooltip("control.preview")):
                    try:
                        st.session_state[swap_plan_key] = plan_subject_swap(
                            project, str(job.get("job_id", selected)), swap_target
                        )
                    except SwapError as exc:
                        st.error(str(exc))
                        st.session_state.pop(swap_plan_key, None)
                swap_plan = st.session_state.get(swap_plan_key)
                if swap_plan:
                    planned_ids = {
                        item["job_id"] for item in swap_plan.get("jobs", [])
                    }
                    if planned_ids != {str(job.get("job_id", selected)), swap_target}:
                        st.session_state.pop(swap_plan_key, None)
                        swap_plan = None
                if swap_plan:
                    st.warning(
                        "Verify both identities and destinations. Applying exchanges "
                        "the subjects on both jobs and resets their T1 identity checks."
                    )
                    for item in swap_plan["jobs"]:
                        names = ", ".join(item.get("patient_names") or []) or (
                            "PatientName not recorded"
                        )
                        st.markdown(
                            f"**{names}**  \n"
                            f"`{item['subject']} / {item['session']}` → "
                            f"`{item['new_subject']} / {item['new_session']}`"
                        )
                    st.caption(
                        "Preview only: no BIDS files or DICOM sources will be moved."
                    )
                    swap_confirmation = st.text_input(
                        "Type SWAP to confirm",
                        key=f"swap_confirm_{selected}",
                        help=ui_help.resolve_tooltip("control.type_confirmation"),
                    )
                    st.caption(ui_help.inline_guidance("side_effect.apply_subject_swap"))
                    if st.button(
                        "Apply subject swap",
                        type="primary",
                        disabled=swap_confirmation.strip() != "SWAP",
                        key=f"apply_swap_{selected}",
                        help=ui_help.resolve_tooltip("side_effect.apply_subject_swap"),
                    ):
                        try:
                            result = apply_subject_swap(
                                project,
                                swap_plan,
                                str(user.get("username", "unknown")),
                            )
                            st.session_state.pop(swap_plan_key, None)
                            st.success(
                                "Swapped both pending job subjects. Backup: "
                                + result["backup"]
                            )
                            invalidate_session_inventory(project)
                            st.rerun()
                        except SwapError as exc:
                            st.error(str(exc))
                        except Exception as exc:
                            st.exception(exc)

    if job.get("status") in COMMITTED_STATUSES:
        with st.expander("🔀 Migrate committed subject ID", expanded=False):
            st.warning(
                "This rewrites the committed BIDS subject folder, filenames, "
                "participants.tsv, QC keys, and identity registry. A backup is "
                "created first."
            )
            migrate_to = st.text_input(
                "New subject ID",
                placeholder="e.g. sub-913",
                key=f"migrate_to_{selected}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
            )
            if st.button("Preview migration", key=f"preview_migration_{selected}", help=ui_help.resolve_tooltip("control.preview")):
                try:
                    _plan = plan_subject_migration(
                        project, str(job.get("subject")), migrate_to
                    )
                    st.session_state[f"migration_plan_{selected}"] = _plan
                except ReassignError as exc:
                    st.error(str(exc))
                    st.session_state.pop(f"migration_plan_{selected}", None)
            _plan = st.session_state.get(f"migration_plan_{selected}")
            if _plan:
                st.markdown(
                    f"**{_plan['from_sub']} → {_plan['to_sub']}**"
                )
                cols = st.columns(4)
                cols[0].metric("Files", len(_plan["files"]))
                cols[1].metric("QC keys", len(_plan["qc"]["keys"]))
                cols[2].metric(
                    "Participant row",
                    "yes" if _plan["participants"].get("present") else "no",
                )
                cols[3].metric(
                    "Derivative conflicts", len(_plan["derivatives"])
                )
                if _plan["derivatives"]:
                    st.error(
                        "Apply is blocked because derivative files still reference "
                        "the old subject ID. Move or re-run those derivatives first."
                    )
                    for path in _plan["derivatives"][:10]:
                        st.caption(path)
                confirm_migrate = st.text_input(
                    "Type MIGRATE to confirm",
                    key=f"migrate_confirm_{selected}",
                    help=ui_help.resolve_tooltip("control.type_confirmation"),
                )
                st.caption(ui_help.inline_guidance("side_effect.apply_subject_migration"))
                if st.button(
                    "Apply committed migration",
                    type="primary",
                    disabled=bool(_plan["derivatives"])
                    or confirm_migrate.strip() != "MIGRATE",
                    key=f"apply_migration_{selected}",
                    help=ui_help.resolve_tooltip("side_effect.apply_subject_migration"),
                ):
                    try:
                        manifest = apply_subject_migration(
                            project,
                            _plan["from_sub"],
                            _plan["to_sub"],
                            str(user.get("username", "unknown")),
                        )
                        st.success(
                            f"Migrated {manifest['from_sub']} → "
                            f"{manifest['to_sub']}. Backup: {manifest['backup']}"
                        )
                        st.session_state.pop(f"migration_plan_{selected}", None)
                        invalidate_session_inventory(project)
                        st.rerun()
                    except ReassignError as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.exception(exc)

    _render_data_checks(data_checks)
    _render_identity(
        identity, user, project=project, job=job, job_dir=job_dir
    ) if identity else True
    _render_within_session_identity(job_dir)

    # The worker starts a new subject as "not applicable" because there is no
    # committed BIDS reference. Let the reviewer compare against an existing
    # session or another pending job of the same subject.
    references = find_existing_t1(Path(project.bids_dir), str(job.get("subject")))
    reference_options: Dict[str, Any] = {}
    if references:
        reference_options[f"Existing BIDS reference ({len(references)} T1w file(s))"] = None
    for other in list_jobs(project, limit=200):
        if other.get("job_id") == selected or other.get("subject") != job.get("subject"):
            continue
        if other.get("status") not in (COMMITTED_STATUSES | {"review_ready"}):
            continue
        other_paths = _job_t1_paths(Path(project.ingest_dir) / "jobs" / other["job_id"])
        if other_paths:
            reference_options[
                f"{other.get('subject')} / {other.get('session')} ({other.get('status')})"
            ] = other_paths

    candidates = _job_t1_paths(job_dir)
    if reference_options:
        st.markdown("### Longitudinal T1 comparison")
        ref_label = st.selectbox(
            "Compare this session's T1w against",
            list(reference_options),
            key=f"t1_reference_{selected}",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        st.caption(ui_help.inline_guidance("side_effect.run_local_analysis"))
        if st.button("🔁 Run T1 identity check", key=f"run_t1_check_{selected}", help=ui_help.resolve_tooltip("side_effect.run_local_analysis")):
            if not candidates:
                st.error("No included T1w series is available for the check.")
            else:
                config = st.session_state.get("config", {}) or {}
                external = config.get("external_tools", {}) if isinstance(config, dict) else {}
                id_cfg = config.get("ingest", {}).get("t1_identity", {}) if isinstance(config, dict) else {}
                fsl_dir = str(external.get("fsl_dir", "") or "")
                with st.spinner("Registering T1w against the selected reference…"):
                    result = evaluate_identity(
                        candidates,
                        Path(project.bids_dir),
                        str(job["subject"]),
                        job_paths(job_dir)["private"] / "t1_identity_recheck",
                        fsl_dir=fsl_dir,
                        threshold_pass=float(id_cfg.get("pass_threshold", 1.12)),
                        threshold_warn=float(id_cfg.get("warn_threshold", 1.08)),
                        timeout_seconds=int(id_cfg.get("timeout_seconds", 300)),
                        downsample_mm=float(id_cfg.get("downsample_mm", 2.0)),
                        reference_t1s=reference_options[ref_label],
                        target_session=str(job.get("session") or ""),
                        registration_engine=str(id_cfg.get("registration_engine", "flirt")),
                        elastix_python=str(external.get("elastix_python", "")),
                    )
                atomic_write_json(
                    job_paths(job_dir)["identity_json"],
                    result.to_dict(),
                    mode=0o600,
                )
                update_job(
                    job_dir,
                    t1_status=result.status,
                    t1_best_score=result.best_score,
                )
                st.success(f"T1 identity: {result.status}. {result.reason}")
                st.rerun()

    summary = payload.get("mapping_summary", {})
    if summary:
        cols = st.columns(3)
        cols[0].metric("Mapped series", len(series))
        cols[1].metric("Expected checklist", "✅" if summary.get("expected_ok") else "⚠️")
        cols[2].metric("Missing", len(summary.get("missing", {})))
        if summary.get("missing"):
            st.warning("Missing expected series: " + ", ".join(
                f"{key} ×{value}" for key, value in summary["missing"].items()
            ))
        if summary.get("extra"):
            st.info("Extra series: " + ", ".join(
                f"{key} +{value}" for key, value in summary["extra"].items()
            ))

    # Series that carry a different DICOM patient identity than the majority of
    # the job: usually another participant's scan mixed into the export folder.
    identity_weight: Dict[str, int] = {}
    for entry in series:
        identity_hash = str(entry.get("identity_hash") or "")
        if identity_hash:
            identity_weight[identity_hash] = identity_weight.get(identity_hash, 0) + int(
                entry.get("dicom_count") or 1
            )
    dominant_identity = (
        max(identity_weight, key=lambda key: identity_weight[key]) if identity_weight else ""
    )
    foreign_series = {
        idx
        for idx, entry in enumerate(series)
        if dominant_identity
        and str(entry.get("identity_hash") or "") not in ("", dominant_identity)
        and entry.get("mapping", {}).get("action") not in ("exclude", "unsupported")
    }

    focus_sequence = str(st.query_params.get("review_sequence", "") or "")
    focus_code = str(st.query_params.get("review_code", "") or "")
    focus_indices = {
        idx for idx, entry in enumerate(series)
        if _matches_protocol_focus(entry, focus_sequence)
    }
    st.markdown("### Series mapping")
    st.caption(
        "Auto-mapped targets are shown below. Mark bad series as Exclude or "
        "Import + flag Fail; unclear series must be resolved before commit."
    )
    if focus_sequence:
        st.info(
            f"Protocol finding focus: `{focus_sequence}`"
            + (f" (`{focus_code}`)" if focus_code else "")
            + ". Inspect the affected series. Exclude wrong/unsupported data, or "
            "choose Import + flag Fail with a documented reason for an acceptable "
            "protocol deviation. Save mapping decisions before returning to the "
            "Dashboard to recheck the finding."
        )
    if foreign_series:
        st.error(
            "These series belong to a different DICOM patient identity than the rest "
            "of this job: "
            + ", ".join(
                f"series {series[idx].get('series_number')} "
                f"({series[idx].get('description', '')})"
                for idx in sorted(foreign_series)
            )
            + ". Exclude them unless you are certain they belong to this participant."
        )

    show_excluded = st.checkbox(
        "Show excluded / unsupported series (scouts, reports, derived maps)",
        value=bool(focus_indices),
        key=f"show_excluded_{selected}",
        help=ui_help.resolve_tooltip("control.toggle_display"),
    )
    visible_series = [
        (idx, entry)
        for idx, entry in enumerate(series)
        if show_excluded
        or entry.get("mapping", {}).get("action") not in ("exclude", "unsupported")
    ]
    if not visible_series:
        st.info("All series are excluded or unsupported. Enable the toggle above to inspect them.")

    changes: Dict[int, Dict[str, Any]] = {}
    for idx, entry in visible_series:
        mapping = entry.get("mapping", {})
        description = entry.get("description", "")
        number = entry.get("series_number")
        target = mapping.get("target_path", "")
        action = mapping.get("action", "review")
        if action not in ACTION_LABELS:
            action = "review"
        warnings = mapping.get("warnings") or []
        icon = {
            "include": "✅",
            "exclude": "🚫",
            "flag_fail": "⚠️",
            "review": "❓",
            "unsupported": "⚪",
        }.get(action, "❓")
        if idx in foreign_series:
            icon = "🧬"
        title = f"{icon} Series {number}: {description} → {target or '(unmapped)'}"
        with st.expander(
            title,
            expanded=(
                action == "review" or idx in foreign_series or idx in focus_indices
            ),
        ):
            if idx in foreign_series:
                st.error(
                    f"Series {number} ({description}) carries a different DICOM patient "
                    f"identity than the rest of this job ({entry.get('dicom_count', 0)} "
                    "DICOMs). It was most likely mixed in from another participant's "
                    "export folder. Choose **Exclude (bad)** unless you are certain it "
                    "belongs to this participant."
                )
            st.caption(
                f"Modality: `{entry.get('modality', '')}` · "
                f"DICOMs: {entry.get('dicom_count', 0)} · "
                f"Rule: `{mapping.get('rule_id', '')}`"
                + (
                    f" · PatientName: **{entry.get('patient_name')}**"
                    if entry.get("patient_name")
                    else ""
                )
            )
            if warnings:
                for warning in warnings:
                    st.warning(str(warning))
            if entry.get("conversion_error"):
                st.error(entry["conversion_error"])
            selected_label = st.selectbox(
                "Review action",
                list(ACTION_VALUES),
                index=list(ACTION_VALUES).index(ACTION_LABELS[action]),
                key=f"action_{selected}_{idx}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
            )
            new_action = ACTION_VALUES[selected_label]
            st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
            reason = st.text_input(
                "Reason / notes",
                value=str(mapping.get("reason", "") or ""),
                key=f"reason_{selected}_{idx}",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )

            # Mapping correction controls: show the folder and filename
            # separately instead of exposing a raw relative path.
            target_path = Path(str(mapping.get("target_path", "") or ""))
            current_folder = target_path.parent.name if target_path.parts else "anat"
            current_filename = target_path.name if target_path.parts else ""
            if current_folder not in ("anat", "func", "dwi", "fmap"):
                current_folder = "anat"
            st.markdown("**BIDS mapping**")
            st.caption(
                "If the automatic mapping is wrong, change the folder and/or "
                "filename below, then save. The filename should not include "
                "`.nii.gz`."
            )
            if target:
                st.caption(f"Suggested target: `{target}.nii.gz`")
            new_folder = st.selectbox(
                "Modality folder",
                ["anat", "func", "dwi", "fmap"],
                index=["anat", "func", "dwi", "fmap"].index(current_folder),
                key=f"folder_{selected}_{idx}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
            )
            new_filename = st.text_input(
                "Target filename (without .nii.gz)",
                value=current_filename,
                placeholder="sub-913_ses-01_run-01_T1w",
                key=f"target_file_{selected}_{idx}",
                help=ui_help.resolve_tooltip("control.set_mapping"),
).strip()
            if new_filename.endswith(".nii.gz"):
                new_filename = new_filename[: -len(".nii.gz")]
            changes[idx] = {
                "action": new_action,
                "reason": reason,
                "folder": new_folder,
                "filename": new_filename,
            }

    preview_options = {}
    label_counts = {}
    for _, entry in sorted(
        visible_series,
        key=lambda item: item[0] not in focus_indices,
    ):
        base_label = f"{entry.get('series_number')} — {entry.get('description', '')}"
        label_counts[base_label] = label_counts.get(base_label, 0) + 1
        label = base_label
        if label_counts[base_label] > 1:
            label = f"{base_label} · output {label_counts[base_label]}"
        preview_options[label] = entry
    if preview_options:
        st.markdown("### Preview")
        preview_label = st.selectbox(
            "Series to preview",
            list(preview_options),
            key=f"preview_series_{selected}",
            help=ui_help.resolve_tooltip("control.select_subject_session"),
        )
        entry = preview_options[preview_label]
        primary = entry.get("primary_output") or entry.get("mapping", {}).get("primary_output") or {}
        png = primary.get("preview_png", "")
        if png and Path(png).exists():
            # Read current bytes on each rerun instead of retaining a stale
            # path-based media reference after preview regeneration/restart.
            st.image(
                Path(png).read_bytes(),
                caption="Coronal · Sagittal · Axial · radiological orientation (NIfTI affine)",
            )
        elif entry.get("conversion_error"):
            st.error(entry["conversion_error"])
        else:
            st.info("No preview available for this series.")
        preview_nifti = primary.get("preview_nifti", "")
        if preview_nifti and Path(preview_nifti).exists():
            if st.checkbox("Open interactive viewer", key=f"papaya_{selected}", help=ui_help.resolve_tooltip("control.toggle_display")):
                try:
                    from utils.papaya_wrapper import render_papaya_viewer_streamlit

                    render_papaya_viewer_streamlit(
                        brain_map_path=preview_nifti,
                        title="Interactive preview",
                        height=500,
                        key=f"ingest_papaya_{selected}",
                    )
                except Exception as exc:
                    st.warning(f"Interactive viewer unavailable: {exc}")

    st.caption(ui_help.inline_guidance("side_effect.save_review_decision"))
    if st.button("💾 Save mapping decisions", type="primary", help=ui_help.resolve_tooltip("side_effect.save_review_decision")):
        subject_id = str(job.get("subject", ""))
        session_id = str(job.get("session", ""))
        expected_prefix = f"{subject_id}_{session_id}_"
        for idx, change in changes.items():
            mapping = series[idx].setdefault("mapping", {})
            mapping["action"] = change["action"]
            mapping["reason"] = change["reason"]
            if change["action"] not in ("include", "flag_fail"):
                continue
            filename = change["filename"]
            if not filename:
                st.error(
                    f"Series {series[idx].get('series_number')}: enter a target filename."
                )
                return
            if "/" in filename or "\\" in filename or ".." in filename:
                st.error(
                    f"Series {series[idx].get('series_number')}: the filename "
                    "must not contain path separators."
                )
                return
            if not filename.startswith(expected_prefix):
                st.error(
                    f"Series {series[idx].get('series_number')}: the filename "
                    f"must start with `{expected_prefix}`."
                )
                return
            new_target = f"{subject_id}/{session_id}/{change['folder']}/{filename}"
            try:
                ensure_within(project.bids_dir, Path(project.bids_dir) / new_target)
            except PathSafetyError as exc:
                st.error(f"Series {series[idx].get('series_number')}: {exc}")
                return
            mapping["target_path"] = new_target
            mapping["target"] = filename
            mapping["modality_dir"] = change["folder"]
            mapping["suffix"] = filename.rsplit("_", 1)[-1] if "_" in filename else ""
        payload["series"] = series
        _save_payload(job_dir, payload)
        _refresh_data_checks(project, job_dir, subject_id)
        included = [
            entry
            for entry in series
            if (entry.get("mapping") or {}).get("action", "include") in ("include", "flag_fail")
        ]
        comparison = compare_with_history(
            series_identity_facts(included),
            load_identity_history(history_path(project.identity_dir, subject_id)),
            session_id,
        )
        atomic_write_json(
            job_paths(job_dir)["identity_comparison_json"], comparison, mode=0o600
        )
        st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
        st.session_state.pop(f"identity_cases_{project.id}", None)
        st.session_state["review_mapping_notice"] = (
            "Mapping decisions saved. Return to the Dashboard to recheck protocol findings."
        )
        st.rerun()

    st.button(
        "Return to Dashboard",
        key=f"return_dashboard_{selected}",
        on_click=go_to_ingest_page("Dashboard"),
        help=ui_help.resolve_tooltip("control.navigate_to_page"),
    )

    unresolved = [
        entry for entry in series
        if entry.get("mapping", {}).get("action") == "review"
        or (
            entry.get("mapping", {}).get("action") in ("include", "flag_fail")
            and not entry.get("mapping", {}).get("target_path")
        )
    ]
    if unresolved:
        st.warning(f"{len(unresolved)} series still need a decision before commit.")

    st.markdown("---")
    st.markdown("### Commit to BIDS")

    status = str(identity.get("status", "not_applicable")) if identity else "not_applicable"
    can_override_checks = can_confirm_identity(user)
    override_reason = ""
    if status == "fail":
        st.error("T1 identity failed. Commit is blocked.")
        if can_override_checks:
            st.caption(ui_help.inline_guidance("gating.force_enable_session"))
            if st.checkbox(
                "Identity reviewer override: import despite T1 identity failure",
                key=f"t1_fail_override_{selected}",
                help=ui_help.resolve_tooltip("gating.force_enable_session"),
            ):
                st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
                override_reason = st.text_area(
                    "Override reason (required)",
                    key=f"t1_fail_reason_{selected}",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )
        else:
            st.caption(
                "An administrator or authorized identity reviewer must perform the override."
            )
    elif status == "warn":
        st.warning("T1 identity is in the warning band. Confirm that you inspected the overlay.")
        st.checkbox("I inspected the registered T1 overlay", key=f"warn_ack_{selected}", help=ui_help.resolve_tooltip("control.toggle_display"))
    elif status == "unavailable":
        st.warning("T1 identity is unavailable.")
        if can_override_checks:
            st.caption(ui_help.inline_guidance("gating.force_enable_session"))
            if st.checkbox(
                "Identity reviewer override: T1 identity check unavailable",
                key=f"t1_unavail_override_{selected}",
                help=ui_help.resolve_tooltip("gating.force_enable_session"),
            ):
                st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
                override_reason = st.text_area(
                    "Override reason (required)",
                    key=f"t1_unavail_reason_{selected}",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )
        else:
            st.caption(
                "An administrator or authorized identity reviewer must perform the override."
            )

    data_override_reason = ""
    data_check_fail = data_checks.get("status") == "fail"
    if data_check_fail:
        st.error("DICOM identity/data checks failed. Commit is blocked.")
        if can_override_checks:
            st.caption(ui_help.inline_guidance("gating.force_enable_session"))
            if st.checkbox(
                "Identity reviewer override: import despite DICOM data-check failure",
                key=f"data_check_override_{selected}",
                help=ui_help.resolve_tooltip("gating.force_enable_session"),
            ):
                st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
                data_override_reason = st.text_area(
                    "DICOM override reason (required)", key=f"data_override_{selected}",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )
        else:
            st.caption(
                "An administrator or authorized identity reviewer must perform the override."
            )

    st.caption(ui_help.inline_guidance("gating.confirm_destructive_action"))
    allow_replace = st.checkbox(
        "Allow replacing existing BIDS files (backed up first)",
        value=False,
        key=f"review_existing_opt_{selected}",
        help=ui_help.resolve_tooltip("gating.confirm_destructive_action"),
    )
    st.caption(
        "Only files with matching target names are replaced. Other files "
        "already in this session remain. Old files are copied to "
        "`.neuconn/backups/<timestamp>/`."
    )

    target_error = ""
    try:
        validate_ingest_target(
            project, str(job.get("subject")), str(job.get("session"))
        )
    except IngestValidationError as exc:
        target_error = str(exc)

    with st.spinner("Checking identity review status…"):
        open_identity_cases = required_identity_cases(
            project, str(job.get("job_id", selected))
        )
    identity_override_reason = ""
    if open_identity_cases:
        st.error(
            f"{len(open_identity_cases)} identity case(s) still require a decision. "
            "Open **Verify Identity** before committing."
        )
        st.button(
            "Open Identity Review",
            key=f"open_identity_case_{selected}",
            on_click=go_to_ingest_page(
                "Verify Identity",
                identity_requested_job=str(job.get("job_id", selected)),
                identity_requested_subject=str(job.get("subject", "")),
                identity_requested_session=str(job.get("session", "")),
                verify_identity_view_mode="Identity cases",
            ),
                help=ui_help.resolve_tooltip("control.open_record"),
        )
        if admin:
            st.caption(ui_help.inline_guidance("gating.force_enable_session"))
            if st.checkbox(
                "Administrator override: commit despite unresolved identity cases",
                key=f"identity_override_{selected}",
                help=ui_help.resolve_tooltip("gating.force_enable_session"),
            ):
                st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
                identity_override_reason = st.text_area(
                    "Identity-case override reason (required, at least 10 characters)",
                    key=f"identity_override_reason_{selected}",
                    help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
                )

    blocked = bool(unresolved)
    if newer_attempts:
        st.warning(
            f"Newer attempt {newer_attempts[0].get('job_id')} is active for this "
            "session. Review it first or explicitly cancel/supersede it before "
            "committing this older attempt."
        )
        blocked = True
    if open_identity_cases and not (admin and len(identity_override_reason.strip()) >= 10):
        blocked = True
    if target_error:
        st.error(target_error)
        blocked = True
    if status == "fail" and not (can_override_checks and override_reason.strip()):
        blocked = True
    if status == "unavailable" and not (can_override_checks and override_reason.strip()):
        blocked = True
    if status == "warn" and not st.session_state.get(f"warn_ack_{selected}"):
        blocked = True
    if data_check_fail and not (can_override_checks and data_override_reason.strip()):
        blocked = True
    if job.get("status") in COMMITTED_STATUSES:
        blocked = True

    st.caption(ui_help.inline_guidance("side_effect.commit_to_bids"))
    if st.button("Commit to BIDS", type="primary", disabled=blocked, help=ui_help.resolve_tooltip("side_effect.commit_to_bids")):
        account = current_account(
            auth_settings(), str(user.get("username", ""))
        )
        if account is None or not can_access_project(account, project.id):
            st.error(
                "Your account is no longer authorized to commit sessions in this "
                "project. Sign in again or ask an administrator."
            )
            return
        fresh_admin = is_admin(account)
        fresh_can_override = can_confirm_identity(account)
        if (
            status in ("fail", "unavailable") or data_check_fail
        ) and not (fresh_can_override and can_confirm_identity(user)):
            st.error(
                "Your account is no longer authorized to override identity or "
                "DICOM check failures in this project. Sign in again or ask an "
                "administrator."
            )
            return
        if open_identity_cases and not (fresh_admin and is_admin(user)):
            st.error(
                "Administrator access is required to commit despite unresolved identity cases."
            )
            return
        try:
            manifest = commit_job(
                project,
                job_dir,
                subject=str(job["subject"]),
                session=str(job["session"]),
                reviewer=account["username"],
                allow_replace=allow_replace,
                is_admin=fresh_admin,
                t1_identity=identity,
                allow_new_subject=False,
                override_reason=override_reason.strip(),
                identity_override_reason=identity_override_reason,
                session_key=selected_key,
                can_override_identity=fresh_can_override,
                data_override_reason=data_override_reason.strip(),
                verify_account=True,
            )
            update_job(
                job_dir,
                status="committed",
                committed_at=manifest["committed_at"],
                error="",
            )
            invalidate_session_inventory(project)
            try:
                archive_job_source(
                    project, job_dir, str(job["subject"]), str(job["session"])
                )
            except Exception as exc:
                st.warning(f"Committed, but raw DICOM archive could not be moved: {exc}")
            try:
                audit_event(
                    auth or auth_settings(),
                    "ingest_commit",
                    username=account["username"],
                    role=account["role"],
                    project=project.id,
                    job_id=str(job.get("job_id")),
                    subject=str(job.get("subject")),
                    session=str(job.get("session")),
                    files=len(manifest.get("targets", [])),
                    t1_status=status,
                    t1_code=str(identity.get("code") or ""),
                    data_check_status=data_checks.get("status", ""),
                    override_reason=manifest.get("override_reason", ""),
                    t1_override_reason=manifest.get("t1_override_reason", ""),
                    data_override_reason=manifest.get("data_override_reason", ""),
                    identity_override_reason=identity_override_reason.strip(),
                )
            except Exception:
                pass
            st.success(
                f"Committed {len(manifest.get('targets', []))} files for "
                f"{job['subject']} / {job['session']}."
            )
            st.json(manifest)
            next_pending = sorted(
                [
                    item for item in _select_jobs(list_jobs(project, limit=100000))
                    if item.get("status") == "review_ready"
                    and item.get("job_id") != job.get("job_id")
                ],
                key=lambda item: item.get("created_at", ""),
            )
            if next_pending:
                if st.button("▶ Review next pending job", type="primary", help=ui_help.resolve_tooltip("control.open_record")):
                    next_job = next_pending[0]
                    next_key = SessionKey(
                        project.id, next_job["subject"], next_job["session"]
                    )
                    st.session_state["ingest_review_key"] = next_key
                    st.session_state["ingest_review_pair"] = next_key.pair
                    st.session_state["ingest_review_job"] = next_job["job_id"]
                    st.query_params["review_job"] = next_job["job_id"]
                    _write_review_session_query(next_key)
                    st.session_state["review_queue_filter"] = "Needs review"
                    st.rerun()
        except (CommitError, ValueError) as exc:
            st.error(str(exc))
        except Exception as exc:
            st.exception(exc)

    if job.get("status") in COMMITTED_STATUSES:
        manifest_path = job_paths(job_dir)["manifest_json"]
        if manifest_path.exists():
            st.markdown("### Commit manifest")
            with open(manifest_path, "r", encoding="utf-8") as handle:
                st.json(json.load(handle))
