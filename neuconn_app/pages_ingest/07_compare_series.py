"""Interactive metadata and image verification for two imaging series."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import streamlit as st

from utils.auth import is_admin
from utils.dicom_ingest import montage_png
from utils.identity_cases import (
    build_identity_cases,
    record_case_decision,
)
from utils.identity_timeline import timeline_for_case
from utils.ingest_jobs import list_jobs
from utils.ingest_navigation import go_to_ingest_page
from utils.ingest_summary import COMMITTED_STATUSES
from utils.paths import file_lock
from utils.review_navigation import job_matches_key
from utils.session_keys import SessionKey
from utils.series_verification import (
    metadata_for_bids_series,
    metadata_for_job_series,
    prepare_verification_volume,
    verification_work_dir,
)
from utils.t1_identity import compare_t1
from utils import ui_help  # noqa: E402


def _bids_source(project, label: str) -> Dict[str, Any]:
    subjects = sorted(path.name for path in Path(project.bids_dir).glob("sub-*") if path.is_dir())
    if not subjects:
        return {}
    subject = st.selectbox(f"{label}: subject", subjects, key=f"compare_{label}_subject", help=ui_help.resolve_tooltip("control.select_subject_session"))
    subject_dir = Path(project.bids_dir) / subject
    sessions = sorted(path.name for path in subject_dir.glob("ses-*") if path.is_dir())
    if not sessions:
        return {}
    session = st.selectbox(f"{label}: session", sessions, key=f"compare_{label}_session", help=ui_help.resolve_tooltip("control.select_subject_session"))
    files = sorted((subject_dir / session).rglob("*.nii.gz"))
    if not files:
        return {}
    selected = st.selectbox(
        f"{label}: series",
        files,
        format_func=lambda path: str(path.relative_to(subject_dir / session)),
        key=f"compare_{label}_file",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    return {
        "kind": "BIDS",
        "subject": subject,
        "session": session,
        "path": Path(selected),
        "label": f"{subject}/{session}/{Path(selected).name}",
    }


def _job_source(project, label: str) -> Dict[str, Any]:
    jobs = [
        job for job in list_jobs(project, limit=100000)
        if job.get("status") in (COMMITTED_STATUSES | {"review_ready"})
    ]
    if not jobs:
        return {}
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
    selected_key = st.selectbox(
        f"{label}: subject / session",
        session_options,
        format_func=lambda key: f"{key.subject} / {key.session}",
        key=f"compare_{label}_session_key",
        help=ui_help.resolve_tooltip("control.select_subject_session"),
    )
    attempts = [job for job in jobs if job_matches_key(job, selected_key)]
    if not attempts:
        st.info(f"No visible ingest attempts for {selected_key}")
        return {}
    job = st.selectbox(
        f"{label}: attempt",
        attempts,
        format_func=lambda item: f"{item.get('status')} · {item.get('job_id')}",
        key=f"compare_{label}_attempt",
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
    entry = st.selectbox(
        f"{label}: series",
        entries,
        format_func=lambda item: (
            f"{item.get('series_number')} · {item.get('description', '')} · "
            f"{item.get('mapping', {}).get('action', '')}"
        ),
        key=f"compare_{label}_series",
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


def _source(project, label: str) -> Dict[str, Any]:
    kind = st.radio(
        f"{label} source",
        ["BIDS", "Ingest job"],
        horizontal=True,
        key=f"compare_{label}_kind",
        help=ui_help.resolve_tooltip("control.select_view"),
    )
    return _bids_source(project, label) if kind == "BIDS" else _job_source(project, label)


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


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header("🔎 Compare series")
    st.caption(
        "Compare two BIDS or pending-job series using DICOM identifiers and image "
        "anatomy. This tool is read-only: it does not exclude, delete, or recommit data."
    )

    columns = st.columns(2)
    with columns[0]:
        first = _source(project, "A")
    with columns[1]:
        second = _source(project, "B")
    if not first or not second:
        st.info("Select two available imaging series to begin.")
        return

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

        st.markdown("### Record verification")
        decision = st.selectbox(
            "Reviewer decision",
            ["Looks like the same patient", "Does not look like the same patient", "Unclear"],
            index=None,
            key=f"compare_decision_{project.id}",
            help=ui_help.resolve_tooltip("control.select_decision"),
        )
        st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
        note = st.text_area(
            "Reason / observations (required)",
            key=f"compare_note_{project.id}",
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


if __name__ == "__main__":
    render()
