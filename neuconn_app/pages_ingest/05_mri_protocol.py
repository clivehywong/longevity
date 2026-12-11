"""Read-only, project-specific MRI protocol reference."""

from __future__ import annotations

import csv
import io

import streamlit as st

from utils.auth import is_admin
from utils.bids_mapping import Ruleset
from utils.exclusion_rules import add_exclusion_rule, apply_pending_exclusions
from utils.protocol_checks import protocol_summary_rows
from utils import ui_help  # noqa: E402


def _csv_bytes(rows) -> bytes:
    output = io.StringIO()
    if not rows:
        return b""
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def render() -> None:
    project = st.session_state.get("active_project_obj")
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    ruleset = Ruleset.load(project.rules_path)
    rows = protocol_summary_rows(ruleset)

    st.header(f"🧲 Expected MRI protocol — {project.label}")
    st.caption(
        "This page is generated from the same rules used for BIDS mapping and "
        "dashboard protocol checks. It is read-only."
    )

    st.markdown("### Expected sessions")
    if project.expected_sessions:
        st.write(", ".join(f"`{session}`" for session in project.expected_sessions))
    else:
        st.info("No expected-session schedule is configured.")

    st.markdown("### Required sequences per session")
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
        st.download_button(
            "Download protocol as CSV",
            data=_csv_bytes(rows),
            file_name=f"{project.id}_expected_mri_protocol.csv",
            mime="text/csv",
            help=ui_help.resolve_tooltip("side_effect.download_to_local"),
        )
    else:
        st.info("No expected sequences are configured.")

    for note in ruleset.protocol.get("project_notes", []) or []:
        st.info(str(note))

    st.markdown("### If the acquired data differs")
    st.write(
        "Open **Dashboard → Protocol mismatch** to compare expected and observed "
        "series, volumes, and DWI gradient files. An RA should review the difference "
        "against the study record before committing; the existing commit gates are "
        "not changed by this reference page."
    )

    excluded = [
        {
            "Rule": rule.id,
            "Scanner SeriesDescription": str(rule.match.get("series_description", "")),
            "Reason": rule.reason,
        }
        for rule in ruleset.rules
        if rule.action in ("exclude", "unsupported")
    ]
    if excluded:
        with st.expander("Series automatically excluded from BIDS"):
            st.dataframe(excluded, use_container_width=True, hide_index=True)

    if is_admin(st.session_state.get("current_user") or {}):
        with st.expander("Manage exclusion rules (admin)"):
            if st.session_state.get("exclusion_rule_notice"):
                st.success(st.session_state.pop("exclusion_rule_notice"))
            st.caption(
                "Add a SeriesDescription regex. Matching series are excluded from BIDS; "
                "DICOMs are not deleted. Use a precise pattern."
            )
            pattern = st.text_input(
                "SeriesDescription regex",
                placeholder=r"(?i)TENSOR|derived_b0",
                key=f"exclusion_pattern_{project.id}",
                help=ui_help.resolve_tooltip("control.enter_pattern"),
            )
            st.caption(ui_help.inline_guidance("gating.provide_decision_reason"))
            reason = st.text_input(
                "Reason shown to reviewers",
                value="Derived image not required for this project's BIDS protocol",
                key=f"exclusion_reason_{project.id}",
                help=ui_help.resolve_tooltip("gating.provide_decision_reason"),
            )
            st.caption(ui_help.inline_guidance("admin.add_exclusion_rule"))
            if st.button("Add exclusion rule", key=f"add_exclusion_{project.id}", help=ui_help.resolve_tooltip("admin.add_exclusion_rule")):
                try:
                    record = add_exclusion_rule(
                        project,
                        pattern,
                        reason,
                        str((st.session_state.get("current_user") or {}).get("username", "unknown")),
                    )
                    st.session_state["exclusion_rule_notice"] = (
                        f"Rule saved. Backup: {record['backup']}"
                    )
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            st.markdown("**Apply current rules to pending jobs**")
            st.caption(
                "This can also change previous Include decisions to Exclude. "
                "The pending job's DICOMs and NIfTIs remain available."
            )
            st.caption(ui_help.inline_guidance("side_effect.apply_exclusions_to_jobs"))
            if st.button("Apply exclusions to pending jobs", key=f"apply_exclusions_{project.id}", help=ui_help.resolve_tooltip("side_effect.apply_exclusions_to_jobs")):
                result = apply_pending_exclusions(project, include_decisions=True)
                st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
                st.session_state.pop(f"identity_cases_{project.id}", None)
                st.success(
                    f"Excluded {result['series']} series in {result['jobs']} pending jobs."
                )
                st.rerun()

    with st.expander("Protocol configuration source"):
        st.code(f"Rules: {project.rules_path}\nRules version: {ruleset.version}", language="text")
