"""Interactive metadata and image verification for two imaging series."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import streamlit as st

from utils.auth import can_access_project, can_confirm_identity, current_account
from utils.projects import auth_settings
from utils.cross_session_identity import evaluate_cross_session_t1
from utils.dicom_ingest import montage_png
from utils.identity_cases import (
    IdentityCaseNavigationError,
    build_identity_cases,
    record_case_decision,
    select_identity_case,
    session_key_for_case,
)
from utils.identity_timeline import timeline_for_case
from utils.ingest_jobs import list_jobs
from utils.ingest_navigation import go_to_ingest_page
from utils.ingest_summary import COMMITTED_STATUSES
from utils.interactive_identity import prepare_brain_overlay
from utils.papaya_wrapper import render_papaya_viewer_streamlit
from utils.paths import atomic_write_json, file_lock
from utils.review_navigation import attempt_context_label, job_matches_key
from utils.session_keys import SessionKey
from utils.series_verification import (
    metadata_for_bids_series,
    metadata_for_job_series,
    prepare_verification_volume,
    verification_work_dir,
)
from utils.t1_identity import compare_t1
from utils.within_session_identity import (
    evaluate_within_session_similarity,
    interpret_similarity,
    series_from_bids_session,
)
from utils import ui_help  # noqa: E402


def _preferred_session(project, label: str) -> str:
    sessions = tuple(project.expected_sessions)
    if not sessions:
        return "ses-01" if label == "A" else "ses-02"
    index = 0 if label == "A" else min(1, len(sessions) - 1)
    return str(sessions[index])


def _comparison_sessions(project) -> tuple[str, str]:
    """Put a requested case in A and its configured counterpart in B."""

    requested = str(st.session_state.get("identity_compare_session", ""))
    first = _preferred_session(project, "A")
    second = _preferred_session(project, "B")
    if requested and not requested.startswith("ses-"):
        requested = ""  # Dashboard scope labels such as "all" are not sessions.
    if not requested:
        return first, second
    counterpart = next(
        (
            str(session)
            for session in tuple(project.expected_sessions)
            if str(session) != requested
        ),
        second if second != requested else "",
    )
    return requested, counterpart


def _default_compare_subject(project) -> str:
    """Prefer a subject with T1w images in both default comparison sessions."""

    subjects = sorted(
        path.name for path in Path(project.bids_dir).glob("sub-*") if path.is_dir()
    )
    requested_subject = str(st.session_state.get("identity_compare_subject", ""))
    if requested_subject in subjects:
        return requested_subject
    if requested_subject and any(
        job.get("subject") == requested_subject
        for job in list_jobs(project, limit=100000)
    ):
        return requested_subject
    first, second = _comparison_sessions(project)
    selected_case_id = st.session_state.get("identity_selected_case", "")
    cases = st.session_state.get(f"identity_cases_{project.id}", []) or []
    selected_case = next(
        (case for case in cases if case.get("case_id") == selected_case_id),
        None,
    )
    selected_subject = str((selected_case or {}).get("subject") or "")
    if selected_subject and (
        selected_subject in subjects
        or any(
            job.get("subject") == selected_subject
            for job in list_jobs(project, limit=100000)
        )
    ):
        return selected_subject
    comparison_sessions = tuple(session for session in (first, second) if session)
    for subject in subjects:
        if comparison_sessions and all(
            list((Path(project.bids_dir) / subject / session).rglob("*_T1w.nii.gz"))
            for session in comparison_sessions
        ):
            return subject
    return subjects[0] if subjects else ""


def _preferred_file_index(files: list[Path]) -> int:
    def rank(path: Path):
        name = path.name.lower()
        is_t1 = name.endswith("_t1w.nii.gz")
        return (not is_t1, "run-01" not in name, name)

    return min(range(len(files)), key=lambda index: rank(files[index]))


def _apply_compare_context(project, preferred_subject: str) -> None:
    """Apply navigation defaults without overriding subsequent manual choices.

    Streamlit ignores a selectbox's ``index`` when its key already has a value.
    Clear stale selections only when the requested project/subject/session context
    changes (or a dashboard issue explicitly requests a fresh comparison).
    """

    context = (
        project.id,
        preferred_subject,
        *_comparison_sessions(project),
        str(st.session_state.get("identity_compare_job_id", "")),
    )
    force = bool(st.session_state.pop("identity_compare_reset_pending", False))
    if not force and st.session_state.get("identity_compare_widget_context") == context:
        return
    for label in ("A", "B"):
        for suffix in ("subject", "session", "file", "session_key", "attempt", "series"):
            st.session_state.pop(f"verify_{label}_{suffix}", None)
    st.session_state["identity_compare_widget_context"] = context


def _bids_source(
    project,
    label: str,
    preferred_subject: str = "",
    preferred_session: str = "",
    other_source: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    subjects = sorted(path.name for path in Path(project.bids_dir).glob("sub-*") if path.is_dir())
    if not subjects:
        return {}
    subject = st.selectbox(
        f"{label}: subject",
        subjects,
        index=subjects.index(preferred_subject) if preferred_subject in subjects else 0,
        key=f"verify_{label}_subject",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    subject_dir = Path(project.bids_dir) / subject
    sessions = sorted(path.name for path in subject_dir.glob("ses-*") if path.is_dir())
    if not sessions:
        return {}
    preferred_session = preferred_session or _preferred_session(project, label)
    session_index = sessions.index(preferred_session) if preferred_session in sessions else 0
    if other_source and other_source.get("subject") == subject:
        other_session = str(other_source.get("session", ""))
        if preferred_session not in sessions or preferred_session == other_session:
            different = next((session for session in sessions if session != other_session), "")
            if different:
                session_index = sessions.index(different)
    session = st.selectbox(
        f"{label}: session",
        sessions,
        index=session_index,
        key=f"verify_{label}_session",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    files = sorted((subject_dir / session).rglob("*.nii.gz"))
    if not files:
        return {}
    selected = st.selectbox(
        f"{label}: series",
        files,
        index=_preferred_file_index(files),
        format_func=lambda path: str(path.relative_to(subject_dir / session)),
        key=f"verify_{label}_file",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    return {
        "kind": "BIDS",
        "subject": subject,
        "session": session,
        "path": Path(selected),
        "label": f"{subject}/{session}/{Path(selected).name}",
    }


def _job_source(
    project,
    label: str,
    preferred_subject: str = "",
    preferred_session: str = "",
    preferred_job_id: str = "",
    other_source: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    jobs = [
        job for job in list_jobs(project, limit=100000)
        if job.get("status") in (COMMITTED_STATUSES | {"review_ready"})
    ]
    if not jobs:
        return {}
    preferred_session = preferred_session or _preferred_session(project, label)
    session_options = sorted(
        {
            SessionKey(
                project.id,
                str(job.get("subject", "")),
                str(job.get("session", "")),
            )
            for job in jobs
        }
    )
    preferred_key = (
        SessionKey(project.id, preferred_subject, preferred_session)
        if preferred_subject
        else None
    )
    subject_options = [
        key for key in session_options if preferred_subject and key.subject == preferred_subject
    ]
    if preferred_key in session_options:
        session_index = session_options.index(preferred_key)
    elif subject_options:
        session_index = session_options.index(subject_options[0])
    else:
        session_index = 0
    if other_source and other_source.get("subject") == preferred_subject:
        other_session = str(other_source.get("session", ""))
        different = next(
            (
                key
                for key in session_options
                if key.subject == preferred_subject and key.session != other_session
            ),
            None,
        )
        if different is not None and (
            preferred_key not in session_options
            or preferred_key.session == other_session
        ):
            session_index = session_options.index(different)
    selected_key = st.selectbox(
        f"{label}: subject / session",
        session_options,
        index=session_index,
        format_func=lambda key: f"{key.subject} / {key.session}",
        key=f"verify_{label}_session_key",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    attempts = [job for job in jobs if job_matches_key(job, selected_key)]
    if not attempts:
        st.info(f"No visible ingest attempts for {selected_key}")
        return {}
    attempt_index = next(
        (
            index
            for index, item in enumerate(attempts)
            if preferred_job_id and str(item.get("job_id", "")) == preferred_job_id
        ),
        0,
    )
    job = st.selectbox(
        f"{label}: attempt",
        attempts,
        index=attempt_index,
        format_func=lambda item: f"{item.get('status')} · {item.get('job_id')}",
        key=f"verify_{label}_attempt",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    job_dir = Path(job["_job_dir"])
    try:
        payload = json.load(open(job_dir / "series.json", "r", encoding="utf-8"))
    except Exception:
        return {}
    entries = []
    for entry in payload.get("series", []):
        primary = entry.get("primary_output") or entry.get("mapping", {}).get(
            "primary_output"
        ) or {}
        if primary.get("nifti") and Path(primary["nifti"]).exists():
            entries.append(entry)
    if not entries:
        return {}
    entry_index = min(
        range(len(entries)),
        key=lambda index: (
            str(
                (entries[index].get("mapping") or {}).get("suffix", "")
            ).lower() != "t1w"
            and "t1_mprage" not in str(entries[index].get("description", "")).lower(),
            "t1_mprage" not in str(entries[index].get("description", "")).lower(),
            str(
                (
                    (entries[index].get("mapping") or {}).get("entities") or {}
                ).get("run", "")
            ) not in ("", "01"),
        ),
    )
    entry = st.selectbox(
        f"{label}: series",
        entries,
        index=entry_index,
        format_func=lambda item: (
            f"{item.get('series_number')} · {item.get('description', '')} · "
            f"{item.get('mapping', {}).get('action', '')}"
        ),
        key=f"verify_{label}_series",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    primary = entry.get("primary_output") or entry.get("mapping", {}).get(
        "primary_output"
    ) or {}
    return {
        "kind": "Ingest job",
        "subject": job.get("subject"),
        "session": job.get("session"),
        "path": Path(primary["nifti"]),
        "label": (
            f"{job.get('subject')}/{job.get('session')} · series "
            f"{entry.get('series_number')} ({entry.get('description', '')})"
        ),
        "job_dir": job_dir,
        "entry": entry,
    }


def _source(
    project,
    label: str,
    preferred_subject: str = "",
    preferred_session: str = "",
    preferred_job_id: str = "",
    other_source: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    kind = st.radio(
        f"{label} source",
        ["BIDS", "Ingest job"],
        horizontal=True,
        key=f"verify_{label}_kind",
        help=ui_help.resolve_tooltip("control.select_view"),
    )
    return (
        _bids_source(
            project, label, preferred_subject, preferred_session, other_source
        )
        if kind == "BIDS"
        else _job_source(
            project,
            label,
            preferred_subject,
            preferred_session,
            preferred_job_id,
            other_source,
        )
    )


def _metadata(project, source: Dict[str, Any]) -> Dict[str, str]:
    if source.get("kind") == "BIDS":
        return metadata_for_bids_series(
            project,
            str(source["subject"]),
            str(source["session"]),
            Path(source["path"]),
        )
    if source.get("kind") == "Ingest job":
        return metadata_for_job_series(Path(source["job_dir"]), source["entry"])
    return {}


def _metadata_table(first: Dict[str, str], second: Dict[str, str]) -> None:
    fields = [
        "PatientName", "PatientID", "PatientBirthDate", "StudyDate",
        "StudyInstanceUID", "SeriesNumber", "SeriesDescription",
    ]
    rows = [
        {
            "DICOM field": field,
            "Series A": first.get(field, "") or "Not available",
            "Series B": second.get(field, "") or "Not available",
            "Match": (
                "✅" if first.get(field) and first.get(field) == second.get(field)
                else ("⚠️" if first.get(field) and second.get(field) else "—")
            ),
        }
        for field in fields
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)


def _is_t1_source(source: Dict[str, Any]) -> bool:
    name = Path(str(source.get("path", ""))).name.lower()
    label = str(source.get("label", "")).lower()
    return name.endswith("_t1w.nii.gz") or "t1_mprage" in label


def _render_free_compare() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    st.header("🔎 Verify series identity")
    st.caption(
        "Compare two BIDS or pending-job series using DICOM identifiers and image "
        "anatomy. This tool is read-only: it does not exclude, delete, or recommit data."
    )

    preferred_subject = _default_compare_subject(project)
    preferred_sessions = _comparison_sessions(project)
    requested_job = str(st.session_state.get("identity_compare_job_id", ""))
    _apply_compare_context(project, preferred_subject)
    columns = st.columns(2)
    with columns[0]:
        first = _source(
            project,
            "A",
            preferred_subject,
            preferred_sessions[0],
            preferred_job_id=requested_job,
        )
    with columns[1]:
        second = _source(
            project,
            "B",
            preferred_subject,
            preferred_sessions[1],
            other_source=first,
        )
    if not first or not second:
        st.info("Select two available imaging series to begin.")
        return

    if (
        first.get("subject") == second.get("subject")
        and first.get("session") == second.get("session")
    ):
        st.warning(
            "A and B are from the same subject and session. For a cross-session "
            "identity check, select a different session; this subject may have "
            "only one available session."
        )
    st.markdown("### DICOM identifiers")
    first_metadata = _metadata(project, first)
    second_metadata = _metadata(project, second)
    _metadata_table(first_metadata, second_metadata)
    st.caption(f"A: {first['label']}")
    st.caption(f"B: {second['label']}")
    if Path(first["path"]) == Path(second["path"]):
        st.warning("The same file is selected twice; the comparison would be trivial.")
    pair_key = hashlib.sha256(
        f"{Path(first['path']).resolve()}\0{Path(second['path']).resolve()}".encode("utf-8")
    ).hexdigest()

    st.caption(ui_help.inline_guidance("side_effect.run_local_analysis"))
    if st.button("Prepare images and run comparison", type="primary", help=ui_help.resolve_tooltip("side_effect.run_local_analysis")):
        work = verification_work_dir(project, first["path"], second["path"])
        try:
            with st.spinner("Preparing 3D images and running rigid registration…"):
                first_volume = prepare_verification_volume(first["path"], work / "A")
                second_volume = prepare_verification_volume(second["path"], work / "B")
                first_png = montage_png(first_volume, work / "A" / "montage.png")
                second_png = montage_png(second_volume, work / "B" / "montage.png")
                config = st.session_state.get("config", {}) or {}
                external = config.get("external_tools", {}) or {}
                fsl_dir = str(external.get("fsl_dir", ""))
                identity_cfg = (config.get("ingest", {}) or {}).get("t1_identity", {}) or {}
                pair = compare_t1(
                    second_volume,
                    first_volume,
                    work / "registration",
                    fsl_dir=fsl_dir,
                    downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
                    registration_engine=str(identity_cfg.get("registration_engine", "flirt")),
                    elastix_python=str(external.get("elastix_python", "")),
                )
            st.session_state[f"identity_verification_{project.id}"] = {
                "pair_key": pair_key,
                "first": first["label"],
                "second": second["label"],
                "first_png": str(first_png or ""),
                "second_png": str(second_png or ""),
                "pair": pair.to_dict(),
                "first_metadata": first_metadata,
                "second_metadata": second_metadata,
            }
        except Exception as exc:
            st.exception(exc)

    result = st.session_state.get(f"identity_verification_{project.id}")
    if result and result.get("pair_key") != pair_key:
        st.session_state.pop(f"identity_verification_{project.id}", None)
        result = None
    if result:
        st.markdown("### Image review")
        images = st.columns(2)
        if result.get("first_png") and Path(result["first_png"]).exists():
            images[0].image(result["first_png"], caption="Series A")
        if result.get("second_png") and Path(result["second_png"]).exists():
            images[1].image(result["second_png"], caption="Series B")
        pair = result.get("pair") or {}
        if pair.get("error"):
            st.error(str(pair["error"]))
        else:
            if pair.get("warning"):
                st.warning(str(pair["warning"]))
            resolution = str(pair.get("registration_resolution", ""))
            resolution_label = "full resolution" if resolution == "full" else resolution
            st.caption(
                f"Registration engine: {pair.get('engine', 'flirt')}"
                + (f" · {resolution_label}" if resolution_label else "")
            )
            st.metric("Normalized mutual information (supporting evidence)", f"{pair.get('score', 0):.3f}")
            overlay = pair.get("overlay") or ""
            if overlay and Path(overlay).exists():
                st.image(overlay, caption="Reference A (top) versus registered B (bottom)")
            st.caption(
                "NMI is not an automatic same-patient test. Thresholds were calibrated "
                "for T1w-versus-T1w, so DWI/BOLD/cross-modality comparisons require "
                "visual inspection of anatomy and DICOM identifiers."
            )

        if _is_t1_source(first) and _is_t1_source(second):
            st.markdown("### Interactive brain-extracted overlay")
            st.caption(
                f"Grayscale: reference A ({first['session']}). Red: brain-extracted "
                f"registered B ({second['session']}), using DeepBet when configured "
                "(BET -B fallback) and a nearest-neighbour mask. Adjust opacity and thresholds to inspect "
                "anatomical alignment. This is visual evidence only and does not "
                "change the NMI score."
            )
            overlay_state_key = f"identity_brain_overlay_{project.id}"
            st.caption(ui_help.inline_guidance("side_effect.prepare_brain_overlay"))
            if st.button(
                "Prepare interactive brain overlay",
                key=f"prepare_brain_overlay_{project.id}",
                help=ui_help.resolve_tooltip("side_effect.prepare_brain_overlay"),
            ):
                try:
                    with st.spinner(
                        "Brain-extracting B with the configured tool and applying the "
                        "FLIRT transform…"
                    ):
                        overlay = prepare_brain_overlay(
                            Path(first["path"]),
                            Path(second["path"]),
                            pair,
                            verification_work_dir(
                                project, first["path"], second["path"]
                            ) / "brain_overlay",
                            fsl_dir=str(
                                (
                                    st.session_state.get("config", {})
                                    .get("external_tools", {})
                                ).get("fsl_dir", "")
                            ),
                            deepbet_cli=str(
                                (
                                    st.session_state.get("config", {})
                                    .get("external_tools", {})
                                ).get("deepbet_cli", "")
                            ),
                            elastix_python=str(
                                (
                                    st.session_state.get("config", {})
                                    .get("external_tools", {})
                                ).get("elastix_python", "")
                            ),
                        )
                    st.session_state[overlay_state_key] = {
                        "pair_key": pair_key,
                        "overlay": overlay,
                    }
                except Exception as exc:
                    st.session_state[overlay_state_key] = {
                        "pair_key": pair_key,
                        "error": str(exc),
                    }
            overlay_state = st.session_state.get(overlay_state_key)
            if overlay_state and overlay_state.get("pair_key") == pair_key:
                if overlay_state.get("error"):
                    st.error(overlay_state["error"])
                else:
                    overlay = overlay_state.get("overlay") or {}
                    if overlay.get("method"):
                        st.caption(f"Extraction method: {overlay['method']}")
                    window = overlay.get("windowing") or {}
                    if window:
                        st.caption(
                            "Automatic T1 window: background "
                            f"{window['background_min']:.1f}–{window['background_max']:.1f}; "
                            f"overlay {window['overlay_min']:.1f}–{window['overlay_max']:.1f}."
                        )
                    render_papaya_viewer_streamlit(
                        brain_map_path=overlay["reference"],
                        overlays=[overlay["registered_brain"]],
                        overlay_colormaps=["Red Overlay"],
                        overlay_alpha=0.45,
                        overlay_min=float(window.get("overlay_min", 0.01)),
                        overlay_max=window.get("overlay_max"),
                        background_min=window.get("background_min"),
                        background_max=window.get("background_max"),
                        live_controls=True,
                        height=600,
                        key=f"verify_brain_{project.id}_{pair_key[:16]}",
                        title="A grayscale + B brain-extracted red overlay",
                    )
        else:
            st.caption(
                "Interactive brain-extracted overlay is available for T1w–T1w comparisons."
            )

        st.markdown("### Record verification")
        decision = st.selectbox(
            "Reviewer decision",
            ["Looks like the same patient", "Does not look like the same patient", "Unclear"],
            index=None,
            key=f"verify_decision_{project.id}",
            help=ui_help.resolve_tooltip("control.select_decision"),
        )
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        note = st.text_area(
            "Reason / observations (required)",
            key=f"verify_note_{project.id}",
            placeholder="Describe the metadata and anatomical evidence inspected.",
            help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
        )
        st.caption(ui_help.inline_guidance("side_effect.save_review_decision"))
        if st.button("Save verification record", disabled=not decision or not note.strip(), help=ui_help.resolve_tooltip("side_effect.save_review_decision")):
            evidence_sha = hashlib.sha256(
                json.dumps(
                    {
                        "first": result["first"],
                        "second": result["second"],
                        "score": pair.get("score"),
                    },
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": str(user.get("username", "unknown")),
                "decision": decision,
                "note": note.strip(),
                "first": result["first"],
                "second": result["second"],
                "score": pair.get("score"),
                "evidence_sha": evidence_sha,
            }
            path = Path(project.audit_dir) / "series_identity_verification.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with file_lock(path.with_suffix(".lock")):
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            st.success("Verification recorded. No imaging data was changed.")


def _case_patient_names_by_session(
    case: Dict[str, Any], project: Any = None
) -> Dict[str, List[str]]:
    sessions: Dict[str, set[str]] = {}
    if project is not None:
        for session in project.expected_sessions:
            sessions.setdefault(str(session), set())
    for issue in case.get("issues", []):
        current = str(case.get("session", ""))
        if current:
            sessions.setdefault(current, set()).update(issue.get("patient_names") or [])
        for session, names in (issue.get("reference_patient_names") or {}).items():
            if not session:
                continue
            sessions.setdefault(str(session), set()).update(names or [])
    return {
        session: sorted(name for name in names if name)
        for session, names in sorted(sessions.items())
    }


def _show_case_patient_names(case: Dict[str, Any], project: Any = None) -> None:
    sessions = _case_patient_names_by_session(case, project)
    if not sessions:
        st.markdown("**DICOM PatientName:** Not available")
        return
    st.markdown("**DICOM PatientName by session**")
    for session, names in sessions.items():
        st.markdown(
            f"- **{session}**: {', '.join(names) if names else 'Not available'}"
        )


def _status_label(case: Dict[str, Any]) -> str:
    return {
        "open": "🟠 Open",
        "escalated": "🟥 Escalated",
        "resolved_same": "✅ Confirmed",
        "resolved_set_aside": "✅ Series set aside",
    }.get(str(case.get("status")), "⚪ Unknown")


_IDENTITY_SESSION_PARAMS = ("identity_project", "identity_subject", "identity_session")


def _clear_identity_link_state() -> None:
    for param in (*_IDENTITY_SESSION_PARAMS, "identity_case"):
        st.query_params.pop(param, None)
    st.session_state.pop("identity_selected_case", None)


def _requested_identity_key(project) -> SessionKey | None:
    values = [
        str(st.query_params.get(param, "") or "").strip()
        for param in _IDENTITY_SESSION_PARAMS
    ]
    if not any(values):
        return None
    if not all(values):
        raise IdentityCaseNavigationError(
            "Identity session links require identity_project, identity_subject, and identity_session"
        )
    project_id, subject, session = values
    return SessionKey(project_id, subject, session)


def _write_identity_session_query(case: Dict[str, Any], project) -> None:
    key = session_key_for_case(project, case)
    st.query_params["identity_project"] = key.project_id
    st.query_params["identity_subject"] = key.subject
    st.query_params["identity_session"] = key.session
    st.query_params["identity_case"] = str(case["case_id"])


def _open_identity_case(case_id: str) -> None:
    st.session_state["identity_selected_case"] = case_id
    st.query_params["identity_case"] = case_id


def _close_identity_case() -> None:
    _clear_identity_link_state()


def _case_uncommit(job_id: str) -> None:
    st.session_state["uncommit_job_id"] = job_id
    _close_identity_case()
    go_to_ingest_page("Dashboard")()


def _case_remove_upload(job_id: str) -> None:
    st.session_state["remove_upload_job_id"] = job_id
    _close_identity_case()
    go_to_ingest_page("Dashboard")()


def _format_gap(seconds: Any) -> str:
    if seconds is None:
        return "Not available"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {remainder} s" if remainder else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


def _timeline_panel(project, case: Dict[str, Any]) -> None:
    key = f"identity_case_timeline_{case['case_id']}_{case['evidence_sha']}"
    if key not in st.session_state:
        with st.spinner("Reading acquisition timestamps…"):
            st.session_state[key] = timeline_for_case(project, case)
    timeline = st.session_state[key]
    summary = timeline.get("summary", {})
    st.markdown("#### 2 · Scan clock")
    if not timeline.get("series"):
        st.info("No acquisition timestamps are available. Timeline evidence is Not checked.")
        return
    st.caption(
        f"{summary.get('series_count', 0)} series · largest gap: "
        f"{_format_gap(summary.get('largest_gap_seconds'))}"
        + (" · approximate times" if summary.get("approximate") else "")
    )
    rows = []
    for row in timeline.get("series", []):
        rows.append(
            {
                "Series": row.get("series_dir"),
                "Description": row.get("description"),
                "PatientName": row.get("patient_name"),
                "Start": row.get("start", "").replace("T", " "),
                "End": row.get("end", "").replace("T", " "),
                "Gap before": _format_gap(row.get("gap_seconds")),
            }
        )
    st.dataframe(rows, use_container_width=True, hide_index=True)
    st.caption(
        "AcquisitionDateTime is used first, then Acquisition/Series/Content time. "
        "Scanner-local time; upload and commit times are not acquisition evidence."
        + (
            " Metadata index: SQLite; unchanged DICOM headers are not reread."
            if timeline.get("index_source") == "sqlite"
            else " Metadata index unavailable; legacy scan fallback was used."
        )
        + (
            f" {int(timeline.get('index_errors', 0))} header read error(s); timeline is partial."
            if int(timeline.get("index_errors", 0) or 0) > 0
            else ""
        )
    )


def _identity_panel(case: Dict[str, Any]) -> None:
    st.markdown("#### 3 · Scanner paperwork")
    rows = []
    for issue in case.get("issues", []):
        for name in issue.get("patient_names") or []:
            rows.append(
                {
                    "Session": case.get("session"),
                    "PatientName": name,
                    "Evidence": issue.get("code"),
                }
            )
        for session, names in (issue.get("reference_patient_names") or {}).items():
            for name in names:
                rows.append(
                    {
                        "Session": session,
                        "PatientName": name,
                        "Evidence": "Other session",
                    }
                )
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        st.info("No readable PatientName is available for comparison.")
    for issue in case.get("issues", []):
        st.write(f"- {issue.get('message')}")


def _similarity_panel(project, case: Dict[str, Any]) -> None:
    st.markdown("#### 1 · Photos and brain match")
    st.caption(
        "T1w guide: ≥1.12 supports same participant · 1.08–1.12 borderline · "
        "<1.08 low · ≥1.98 near-identical/possible duplicate. "
        "b0/BOLD and cross-modality scores are uncalibrated; higher means more similar."
    )
    scored = [issue for issue in case.get("issues", []) if issue.get("observed") is not None]
    job_dir = Path(str(case.get("job_dir", "")))
    historical_root = (
        Path(project.root)
        / "derivatives"
        / "qc"
        / "identity"
        / str(case.get("subject"))
    )
    within_path = job_dir / "within_session_identity.json"
    if not within_path.exists():
        within_path = (
            historical_root / str(case.get("session")) / "within_session_identity.json"
        )
    cross_path = historical_root / "cross_session_t1.json"
    if scored:
        rows = [
            {
                "Check": issue.get("code"),
                "NMI": issue.get("observed"),
                "Interpretation": issue.get("message"),
            }
            for issue in scored
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)
    elif not (cross_path.exists() or within_path.exists()):
        st.info(
            "No saved image-similarity score is available. Use the compute buttons below."
        )
    identity_path = job_dir / "t1_identity.json"
    if identity_path.exists():
        identity = json.load(open(identity_path, "r", encoding="utf-8"))
        pairs = identity.get("pairs") or []
        if pairs and pairs[0].get("overlay") and Path(pairs[0]["overlay"]).exists():
            st.image(pairs[0]["overlay"], caption="Reference (top) versus registered new image (bottom)")
    saved_metrics = st.columns(2)
    if cross_path.exists():
        cross = json.load(open(cross_path, "r", encoding="utf-8"))
        scores = [
            float(pair["best_score"])
            for pair in cross.get("session_pairs", [])
            if pair.get("best_score") is not None
        ]
        saved_metrics[0].metric(
            "Saved cross-session T1w NMI",
            f"{max(scores):.3f}" if scores else "Not available",
            delta=str(cross.get("status", "")),
        )
    if within_path.exists():
        within = json.load(open(within_path, "r", encoding="utf-8"))
        scores = [
            float(pair["score"])
            for pair in within.get("pairs", [])
            if pair.get("score") is not None
        ]
        saved_metrics[1].metric(
            "Saved within-session NMI",
            f"{min(scores):.3f}–{max(scores):.3f}" if scores else "Not available",
            delta=f"{within.get('computed_pairs', 0)} computed pair(s)",
        )
    action_cols = st.columns(2)
    with action_cols[0]:
        if st.button(
            ("Recompute" if cross_path.exists() else "Compute")
            + " cross-session T1w similarity",
            key=f"compute_cross_t1_{case['case_id']}",
            help=ui_help.resolve_tooltip("side_effect.run_local_analysis"),
        ):
            try:
                with st.spinner("Registering all T1w run pairs; this may take several minutes…"):
                    config = st.session_state.get("config", {}) or {}
                    external = config.get("external_tools", {}) or {}
                    fsl_dir = str(external.get("fsl_dir", ""))
                    identity_cfg = (config.get("ingest", {}) or {}).get("t1_identity", {}) or {}
                    registration_engine = str(identity_cfg.get("registration_engine", "flirt"))
                    elastix_python = str(external.get("elastix_python", ""))
                    result = evaluate_cross_session_t1(
                        Path(project.bids_dir),
                        str(case["subject"]),
                        historical_root / "cross_session_work",
                        fsl_dir=fsl_dir,
                        registration_engine=registration_engine,
                        elastix_python=elastix_python,
                        downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
                    )
                    atomic_write_json(cross_path, result, mode=0o600)
                st.success(f"Cross-session T1w result: {result['status']}")
            except Exception as exc:
                st.error(f"Could not compute cross-session T1w similarity: {exc}")
    with action_cols[1]:
        if st.button(
            ("Recompute" if within_path.exists() else "Compute")
            + " within-session run similarity",
            key=f"compute_within_{case['case_id']}",
            help=ui_help.resolve_tooltip("side_effect.run_local_analysis"),
        ):
            try:
                with st.spinner("Preparing mean images and running registration…"):
                    config = st.session_state.get("config", {}) or {}
                    external = config.get("external_tools", {}) or {}
                    fsl_dir = str(external.get("fsl_dir", ""))
                    identity_cfg = (config.get("ingest", {}) or {}).get("t1_identity", {}) or {}
                    registration_engine = str(identity_cfg.get("registration_engine", "flirt"))
                    elastix_python = str(external.get("elastix_python", ""))
                    if str(case.get("job_dir") or "") and (job_dir / "series.json").exists():
                        payload = json.load(open(job_dir / "series.json", "r", encoding="utf-8"))
                        series = payload.get("series") or []
                        output = job_dir / "within_session_identity.json"
                        work = job_dir / "private" / "within_session_identity"
                    else:
                        series = series_from_bids_session(
                            Path(project.bids_dir), str(case["subject"]), str(case["session"])
                        )
                        output = within_path
                        work = within_path.parent / "work"
                    result = evaluate_within_session_similarity(
                        series,
                        work,
                        fsl_dir=fsl_dir,
                        registration_engine=registration_engine,
                        elastix_python=elastix_python,
                        downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
                    )
                    atomic_write_json(output, result, mode=0o600)
                    within_path = output
                st.success(f"Within-session result: {result['status']}")
            except Exception as exc:
                st.error(f"Could not compute within-session similarity: {exc}")
    if within_path.exists() or cross_path.exists():
        with st.expander("Historical within-session and cross-session metrics", expanded=True):
            if within_path.exists():
                within = json.load(open(within_path, "r", encoding="utf-8"))
                rows = [
                    {
                        "Type": pair.get("kind"),
                        "Modality": pair.get("modality"),
                        "Candidate": pair.get("candidate_series"),
                        "Reference": pair.get("reference_series"),
                        "NMI": pair.get("score") if pair.get("score") is not None else "Not available",
                        "Interpretation": interpret_similarity(
                            pair.get("score"),
                            modality=str(pair.get("modality", "")),
                            kind=str(pair.get("kind", "")),
                        ),
                    }
                    for pair in within.get("pairs", [])
                ]
                if rows:
                    st.markdown("**Within session**")
                    st.dataframe(rows, use_container_width=True, hide_index=True)
            if cross_path.exists():
                cross = json.load(open(cross_path, "r", encoding="utf-8"))
                rows = [
                    {
                        "Reference": pair.get("reference_session"),
                        "Candidate": pair.get("candidate_session"),
                        "Status": pair.get("status"),
                        "Best NMI": pair.get("best_score"),
                        "Interpretation": interpret_similarity(
                            pair.get("best_score"),
                            modality="T1w-T1w",
                            kind="cross_session",
                        ),
                    }
                    for pair in cross.get("session_pairs", [])
                ]
                if rows:
                    st.markdown("**Cross-session T1w (all run combinations)**")
                    st.dataframe(rows, use_container_width=True, hide_index=True)
    st.caption(
        "NMI supports review only. T1 thresholds apply only to T1w–T1w. "
        "Cross-modality and uncalibrated comparisons are not automatic verdicts."
    )


def _decision_panel(project, case: Dict[str, Any], user: Dict[str, Any]) -> None:
    st.markdown("#### 4 · Reviewer decision")
    if case.get("status") not in ("open", "escalated"):
        decision = case.get("decision") or {}
        st.success(
            f"Resolved by {decision.get('actor', 'unknown')} at "
            f"{decision.get('timestamp', 'unknown')}: {decision.get('decision')}"
        )
        return
    if case.get("scope") == "committed":
        st.info(
            "This session is committed. Use Uncommit or Remove & upload again "
            "below: both create a backup, require typed confirmation, and are "
            "blocked by derivatives or an active HPC workflow."
        )
    can_confirm = can_confirm_identity(user)
    if case.get("strong_conflict") and not can_confirm:
        st.warning(
            "This case has a strong identity conflict; an administrator or "
            "authorized identity reviewer must confirm it."
        )
    choice = st.radio(
        "Choose an outcome",
        ["Keep / confirm same participant", "Set flagged series aside", "Escalate / ask a senior"],
        index=None,
        key=f"identity_case_decision_{case['case_id']}",
        help=ui_help.resolve_tooltip("control.select_decision"),
    )
    if choice == "Set flagged series aside" and not case.get("candidates"):
        st.info("No specific series can be set aside for this case. Choose another outcome.")
    st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
    note = st.text_area(
        "Evidence and reason (required, at least 10 characters)",
        key=f"identity_case_note_{case['case_id']}",
        placeholder="Example: Continuous acquisition and similar b0 anatomy; metadata mismatch reviewed. Do not enter PatientName, PatientID, or birth date.",
        help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
    )
    disabled = not choice or len(note.strip()) < 10
    if choice == "Set flagged series aside" and not case.get("candidates"):
        disabled = True
    if choice == "Set flagged series aside" and case.get("scope") != "pending":
        disabled = True
    if (
        choice == "Keep / confirm same participant"
        and case.get("strong_conflict")
        and not can_confirm
    ):
        disabled = True
    st.caption(ui_help.inline_guidance("side_effect.save_review_decision"))
    if st.button("Save decision", type="primary", disabled=disabled, key=f"identity_case_save_{case['case_id']}", help=ui_help.resolve_tooltip("side_effect.save_review_decision")):
        decision = {
            "Keep / confirm same participant": "confirmed_same",
            "Set flagged series aside": "set_aside",
            "Escalate / ask a senior": "escalate",
        }[choice]
        account = current_account(
            auth_settings(), str(user.get("username", ""))
        )
        if account is None or not can_access_project(account, project.id):
            st.error(
                "Your account is no longer authorized to record identity "
                "decisions in this project. Sign in again or ask an "
                "administrator."
            )
            return
        if (
            decision == "confirmed_same"
            and case.get("strong_conflict")
            and not (can_confirm_identity(account) and can_confirm_identity(user))
        ):
            st.error(
                "Your account is no longer authorized to confirm a strong "
                "identity conflict in this project. Sign in again or ask an "
                "administrator."
            )
            return
        try:
            record_case_decision(
                project,
                case,
                decision,
                note,
                account,
            )
            st.session_state.pop(f"identity_cases_{project.id}", None)
            st.session_state.pop(f"identity_case_decision_{case['case_id']}", None)
            st.session_state.pop(f"identity_case_note_{case['case_id']}", None)
            st.session_state["identity_case_notice"] = "Decision saved. The evidence and action were recorded."
            _close_identity_case()
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
    st.caption(
        "No DICOMs are deleted. Pending exclusions change only the proposed mapping. "
        "Committed changes require a separate backup and derivative review."
    )


def _render_case(project, case: Dict[str, Any], user: Dict[str, Any]) -> None:
    if st.button("← Back to identity queue", help=ui_help.resolve_tooltip("control.navigate_to_page")):
        _close_identity_case()
        st.rerun()
    st.markdown(f"### {case['subject']} / {case['session']} · {_status_label(case)}")
    st.write(f"**{case['question']}**")
    _show_case_patient_names(case, project)
    st.caption(
        f"{case['scope'].title()} · job {case.get('job_id') or 'BIDS record'} · "
        f"evidence {case['evidence_sha'][:12]}"
    )
    st.caption(attempt_context_label(case))
    if case.get("preparation_note"):
        st.info(f"Prepared correction: {case['preparation_note']}")
    _similarity_panel(project, case)
    _timeline_panel(project, case)
    _identity_panel(case)
    if case.get("candidates"):
        with st.expander(f"Flagged series ({len(case['candidates'])})"):
            if case.get("identity_anchor"):
                st.caption(f"Subject anchor: {case['identity_anchor']}")
            st.dataframe(
                [
                    {
                        "Series": entry.get("series_number"),
                        "Description": entry.get("description"),
                        "PatientName": entry.get("patient_name"),
                        "Target": entry.get("mapping", {}).get("target_path"),
                    }
                    for entry in case["candidates"]
                ],
                use_container_width=True,
                hide_index=True,
            )
    _decision_panel(project, case, user)
    if case.get("job_id"):
        st.button(
            "Return to Review & Commit",
            key=f"identity_case_return_{case['case_id']}",
            on_click=go_to_ingest_page(
                "Review & Commit", ingest_review_job=case["job_id"]
            ),
                help=ui_help.resolve_tooltip("control.navigate_to_page"),
        )
        action_cols = st.columns(2)
        with action_cols[0]:
            if case.get("scope") == "committed":
                st.caption(ui_help.inline_guidance("destructive.uncommit_to_review"))
                st.button(
                    "Uncommit",
                    key=f"identity_case_uncommit_{case['case_id']}",
                    on_click=_case_uncommit,
                    args=(case["job_id"],),
                    help=ui_help.resolve_tooltip("destructive.uncommit_to_review"),
                )
        with action_cols[1]:
            st.caption(ui_help.inline_guidance("destructive.remove_upload"))
            st.button(
                "Remove & upload again",
                key=f"identity_case_replace_{case['case_id']}",
                on_click=_case_remove_upload,
                args=(case["job_id"],),
                help=ui_help.resolve_tooltip("destructive.remove_upload"),
            )


def _render_case_queue(project, cases: list[Dict[str, Any]]) -> None:
    notice = st.session_state.pop("identity_case_notice", "")
    if notice:
        st.success(notice)
    filters = st.columns(3)
    status_filter = filters[0].selectbox(
        "Case status",
        ["Open and escalated", "All", "Resolved"],
        index=0,
        key="identity_case_status_filter",
        help=ui_help.resolve_tooltip("control.filter_list"),
    )
    scope_filter = filters[1].selectbox("Data scope", ["Pending", "Committed", "All"], index=0, help=ui_help.resolve_tooltip("control.filter_list"))
    query = filters[2].text_input("Subject/session search", key="identity_case_query", help=ui_help.resolve_tooltip("control.filter_list"))
    filtered = []
    for case in cases:
        if status_filter == "Open and escalated" and case["status"] not in ("open", "escalated"):
            continue
        if status_filter == "Resolved" and not case["status"].startswith("resolved"):
            continue
        if scope_filter != "All" and case["scope"] != scope_filter.lower():
            continue
        if query.strip() and query.strip().lower() not in f"{case['subject']} {case['session']}".lower():
            continue
        filtered.append(case)
    if not filtered:
        st.success("No identity cases match the current filters.")
        return
    st.caption(f"{len(filtered)} case(s)")
    for case in filtered:
        with st.container(border=True):
            info, action = st.columns([5, 1])
            with info:
                st.markdown(
                    f"**{case['subject']} / {case['session']}** · {_status_label(case)}"
                )
                st.write(case["question"])
                _show_case_patient_names(case, project)
                attempt = str(case.get("job_id") or "BIDS record")
                st.caption(attempt_context_label(case))
                st.caption(
                    f"{case['scope'].title()} · attempt `{attempt}` · "
                    + ", ".join(case.get("issue_codes", []))
                )
                if case.get("preparation_note"):
                    st.info(f"Prepared correction: {case['preparation_note']}")
            with action:
                if st.button("Open case", key=f"identity_open_{case['case_id']}", use_container_width=True, help=ui_help.resolve_tooltip("control.open_record")):
                    st.session_state["identity_selected_case"] = case["case_id"]
                    _write_identity_session_query(case, project)
                    st.rerun()


def _render_guided_identity(embedded: bool = False) -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return
    if not embedded:
        st.header("🔎 Identity review")
        st.caption(
            "Resolve one identity question at a time: photos, scan clock, paperwork, "
            "then a documented decision. Unknown is never treated as a match."
        )
    cache_key = f"identity_cases_{project.id}"
    cache_was_present = cache_key in st.session_state
    requested_case = str(st.query_params.get("identity_case", "") or "")
    if embedded and not requested_case:
        st.session_state.pop("identity_selected_case", None)
    rescan_requested = st.button("🔄 Rescan identity cases", help=ui_help.resolve_tooltip("control.rescan"))
    if rescan_requested or not cache_was_present:
        with st.spinner("Building identity cases…"):
            st.session_state[cache_key] = build_identity_cases(project)
    cases = st.session_state[cache_key]
    requested_job = st.session_state.pop("identity_requested_job", "")
    if requested_job and cache_was_present and not rescan_requested:
        # An exact Review & Commit link may reference an attempt added since the
        # last identity-page visit. Refresh once instead of rejecting it as stale.
        with st.spinner("Refreshing the requested identity attempt…"):
            cases = build_identity_cases(project)
            st.session_state[cache_key] = cases
    requested_subject = st.session_state.pop("identity_requested_subject", "")
    requested_session = st.session_state.pop("identity_requested_session", "")
    requested_code = st.session_state.pop("identity_requested_code", "")
    selected = None
    try:
        requested_key = _requested_identity_key(project)
        if requested_job or requested_subject:
            requested_key = (
                SessionKey(project.id, requested_subject, requested_session)
                if requested_subject and requested_session
                else None
            )
            selected = select_identity_case(
                project,
                cases,
                key=requested_key,
                job_id=requested_job,
                code=requested_code,
            )
        elif requested_case or requested_key is not None:
            selected = select_identity_case(
                project,
                cases,
                key=requested_key,
                case_id=requested_case,
            )
        if selected is not None:
            st.session_state["identity_selected_case"] = selected["case_id"]
            _write_identity_session_query(selected, project)
    except IdentityCaseNavigationError as exc:
        st.error(f"{exc}. The invalid identity link was cleared; select a case manually.")
        _clear_identity_link_state()
        selected = None
    selected_id = st.session_state.get("identity_selected_case")
    selected = next((case for case in cases if case["case_id"] == selected_id), None)
    if selected:
        open_cases = [
            case for case in cases
            if case.get("status") in ("open", "escalated")
        ]
        if open_cases:
            labels = {
                f"{case['subject']} / {case['session']} · "
                f"{attempt_context_label(case)} · "
                f"{case.get('job_id') or 'BIDS record'} · "
                f"{', '.join(case.get('issue_codes', []))} · {case['scope']}": case["case_id"]
                for case in open_cases
            }
            current_label = next(
                (label for label, case_id in labels.items() if case_id == selected["case_id"]),
                None,
            )
            with st.container(border=True):
                st.caption(
                    f"{len(open_cases)} open identity case(s). Use Back to identity queue for the full list."
                )
                if current_label:
                    chosen = st.selectbox(
                        "Open cases",
                        list(labels),
                        index=list(labels).index(current_label),
                        key=f"identity_case_switcher_{project.id}_{selected['case_id']}",
                        help=ui_help.resolve_tooltip("control.open_record"),
                    )
                    if labels[chosen] != selected["case_id"]:
                        chosen_case = next(
                            case for case in open_cases
                            if case["case_id"] == labels[chosen]
                        )
                        st.session_state["identity_selected_case"] = labels[chosen]
                        _write_identity_session_query(chosen_case, project)
                        st.rerun()
        _render_case(project, selected, user)
    else:
        _render_case_queue(project, cases)


def _clear_compare_request() -> None:
    for key in (
        "identity_compare_subject",
        "identity_compare_session",
        "identity_compare_job_id",
    ):
        st.session_state.pop(key, None)


def _verify_identity_mode_changed() -> None:
    """Carry the open identity case into a newly requested free comparison."""

    mode = st.session_state.get("verify_identity_view_mode")
    if mode != "Interactive series comparison":
        _clear_compare_request()
        return
    if st.session_state.get("identity_compare_reset_pending") and st.session_state.get(
        "identity_compare_subject"
    ):
        return  # A Dashboard shortcut already supplied the complete request.
    _clear_compare_request()
    st.session_state["identity_compare_reset_pending"] = True
    project = st.session_state.get("active_project_obj")
    if project is None:
        return
    selected_id = st.session_state.get("identity_selected_case", "")
    cases = st.session_state.get(f"identity_cases_{project.id}", []) or []
    selected = next(
        (case for case in cases if case.get("case_id") == selected_id),
        None,
    )
    if not selected:
        return
    job_id = str(selected.get("job_id", "") or "")
    st.session_state["identity_compare_subject"] = str(selected.get("subject", ""))
    st.session_state["identity_compare_session"] = str(selected.get("session", ""))
    st.session_state["identity_compare_job_id"] = job_id
    source_kind = "Ingest job" if job_id else "BIDS"
    st.session_state["verify_A_kind"] = source_kind
    st.session_state["verify_B_kind"] = source_kind


def render() -> None:

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))
    mode = st.radio(
        "Verify Identity view",
        ["Identity cases", "Interactive series comparison"],
        horizontal=True,
        key="verify_identity_view_mode",
        on_change=_verify_identity_mode_changed,
        help=ui_help.resolve_tooltip("control.select_view"),
    )
    if mode == "Interactive series comparison":
        _render_free_compare()
    else:
        _render_guided_identity()
