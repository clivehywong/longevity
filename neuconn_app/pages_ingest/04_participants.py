"""Participant overview and guarded grid, paste, and file-based editing."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import streamlit as st

from utils.identity_history import history_path, load_identity_history
from utils.ingest_jobs import list_jobs
from utils.ingest_summary import archive_patient_names, inbox_patient_names
from utils.ingest_validation import IngestValidationError, configured_sessions
from utils.participant_editor import clean_participant_frame, plan_grid_import
from utils.participants import (
    apply_participant_import,
    group_summary,
    participant_session_coverage,
    plan_participant_import,
)
from utils.session_status import SessionStatusError, session_overrides
from utils import ui_help  # noqa: E402


def _current_header(project):
    path = Path(project.bids_dir) / "participants.tsv"
    if not path.exists():
        return ["participant_id", "group"]
    with open(path, "r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, delimiter="\t")
        return next(reader, ["participant_id", "group"])


def _current_rows(project):
    path = Path(project.bids_dir) / "participants.tsv"
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def _override_summary(overrides, subject):
    """Summarize derived session expectations without modifying BIDS metadata."""

    rows = [
        (session, row)
        for (row_subject, session), row in overrides.items()
        if row_subject == subject
    ]
    if not rows:
        return "—"
    return "; ".join(
        f"{session} ({str(row.get('status', '')).replace('_', ' ')})"
        + (
            f": {str(row.get('notes', '')).strip()}"
            if str(row.get("notes", "")).strip()
            else ""
        )
        for session, row in sorted(rows)
    )


def _with_dicom_names(
    project, rows, expected_sessions, archived_names=None, overrides=None
):
    inbox_names = inbox_patient_names(project)
    archived_names = archived_names or {}
    overrides = session_overrides(project) if overrides is None else overrides
    job_names = {}
    for job in list_jobs(project, limit=100000):
        if job.get("status") not in ("review_ready", "committed"):
            continue
        path = Path(job["_job_dir"]) / "series.json"
        if not path.exists():
            continue
        try:
            payload = json.load(open(path, "r", encoding="utf-8"))
        except Exception:
            continue
        names = job_names.setdefault(str(job.get("subject")), set())
        names.update(
            str(entry.get("patient_name", "")).strip()
            for entry in payload.get("series", [])
            if str(entry.get("patient_name", "")).strip()
        )

    display = []
    for row in rows:
        subject = row.get("participant_id", "")
        history = load_identity_history(history_path(project.identity_dir, subject))
        names = set(job_names.get(subject, set()))
        names.update(
            name
            for record in (history.get("sessions") or {}).values()
            for name in (record.get("patient_name") or [])
            if name
        )
        for (inbox_subject, _), inbox_values in inbox_names.items():
            if inbox_subject == subject:
                names.update(inbox_values)
        for (archive_subject, _), archive_values in archived_names.items():
            if archive_subject == subject:
                names.update(archive_values)
        names = sorted(names)
        display.append(
            {
                "participant_id": subject,
                "DICOM PatientName": ", ".join(names),
                **participant_session_coverage(
                    project.bids_dir, subject, expected_sessions
                ),
                "Not expected / withdrawn": _override_summary(overrides, subject),
                **{
                    key: value
                    for key, value in row.items()
                    if key not in {"participant_id", "Not expected / withdrawn"}
                },
            }
        )
    existing_ids = {row.get("participant_id", "") for row in rows}
    for subject in sorted(set(job_names) - existing_ids):
        display.append(
            {
                "participant_id": subject,
                "DICOM PatientName": ", ".join(sorted(job_names[subject])),
                **participant_session_coverage(
                    project.bids_dir, subject, expected_sessions
                ),
                "Not expected / withdrawn": _override_summary(overrides, subject),
                "Table status": "Pending; not yet in participants.tsv",
            }
        )
    return display


def _change_rows(plan):
    rows = []
    for change in plan.get("changes", []):
        for field, values in change.get("fields", {}).items():
            rows.append(
                {
                    "participant_id": change["participant_id"],
                    "Action": change["action"],
                    "Field": field,
                    "Old": values["old"],
                    "New": values["new"],
                }
            )
    return rows


def _store_success(project, result):
    st.session_state[f"participants_import_success_{project.id}"] = (
        f"Added {result['added']} and updated {result['updated']} "
        f"participant(s). Backup: {result['backup'] or 'not needed'}"
    )


def _render_plan_review(project, user, plan, key_prefix):
    """Render one shared diff/validation/apply flow for every edit source."""

    if plan.get("errors"):
        st.error("Resolve these errors before applying:")
        for error in plan["errors"]:
            st.write(f"- {error}")
    if plan.get("warnings"):
        with st.expander(f"Warnings ({len(plan['warnings'])})"):
            for warning in plan["warnings"]:
                st.write(f"- {warning}")

    changes = _change_rows(plan)
    if changes:
        st.dataframe(changes, use_container_width=True, hide_index=True)
    else:
        st.info("The edit would not change the participant table.")

    if plan.get("errors") or not changes:
        return None
    st.caption(ui_help.inline_guidance("gating.confirm_attestation"))
    confirm = st.checkbox(
        "I reviewed every added participant and changed field",
        key=f"{key_prefix}_confirm_{project.id}",
        help=ui_help.resolve_tooltip("gating.confirm_attestation"),
    )
    st.caption(ui_help.inline_guidance("side_effect.update_participants_metadata"))
    if st.button(
        "Apply participant update",
        type="primary",
        disabled=not confirm,
        key=f"{key_prefix}_apply_{project.id}",
        help=ui_help.resolve_tooltip("side_effect.update_participants_metadata"),
    ):
        try:
            result = apply_participant_import(
                project,
                plan,
                str(user.get("username", "unknown")),
            )
        except ValueError as exc:
            st.error(str(exc))
            return None
        _store_success(project, result)
        st.session_state.pop(f"ingest_dashboard_summary_{project.id}", None)
        return result
    return None


def _render_overview(project, rows, expected_sessions):
    st.markdown("### Group summary")
    summary = group_summary(rows, project.bids_dir, expected_sessions)
    if summary:
        st.dataframe(summary, use_container_width=True, hide_index=True)
        st.caption(
            "Session columns count subjects with a committed BIDS session "
            "directory. Pending uploads are not included."
        )
    else:
        st.info("No participants are available for group counts.")

    st.markdown("### Current participant table")
    st.caption(
        "✅ indicates a committed BIDS session directory for that participant. "
        "Not expected / withdrawn sessions and reasons come from the guarded QC "
        "status table; they are not written into participants.tsv. DICOM names "
        "are collected from jobs, identity history, the inbox, and committed "
        "DICOM archives."
    )
    archive_names_key = f"participants_archive_names_{project.id}"
    if st.button("Refresh DICOM names", key=f"refresh_dicom_names_{project.id}", help=ui_help.resolve_tooltip("control.refresh")):
        st.session_state.pop(archive_names_key, None)
    if archive_names_key not in st.session_state:
        st.session_state[archive_names_key] = archive_patient_names(project)
    try:
        overrides = session_overrides(project)
    except SessionStatusError as exc:
        st.error(f"Session expectations could not be loaded: {exc}")
        return
    display_rows = _with_dicom_names(
        project,
        rows,
        expected_sessions,
        st.session_state[archive_names_key],
        overrides,
    )
    not_expected_count = sum(
        row["Not expected / withdrawn"] != "—" for row in display_rows
    )
    only_not_expected = st.checkbox(
        "Show only participants with not expected / withdrawn sessions "
        f"({not_expected_count})",
        key=f"participants_not_expected_only_{project.id}",
        help=ui_help.resolve_tooltip("control.toggle_display"),
    )
    if only_not_expected:
        display_rows = [
            row for row in display_rows if row["Not expected / withdrawn"] != "—"
        ]
    if display_rows:
        st.dataframe(display_rows, use_container_width=True, hide_index=True)
    elif only_not_expected:
        st.info("No participants have not expected / withdrawn sessions.")
    else:
        st.info("The participant table is empty.")
    participants_path = Path(project.bids_dir) / "participants.tsv"
    if participants_path.exists():
        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
        st.download_button(
            "Download current participants.tsv",
            data=participants_path.read_bytes(),
            file_name="participants.tsv",
            mime="text/tab-separated-values",
            help=ui_help.resolve_tooltip("side_effect.download_to_local"),
        )


def _render_grid_editor(project, user, rows, header):
    st.markdown("### Edit participants in a grid")
    st.caption(
        "Edit demographic cells or add rows. Existing participant IDs are locked "
        "during validation, row deletion is rejected, and no change is written "
        "until you review and apply the diff. Use Paste table to add new columns."
    )
    reset_key = f"participants_grid_reset_{project.id}"
    reset = int(st.session_state.get(reset_key, 0))
    original = clean_participant_frame(rows, header)
    column_config = {
        "participant_id": st.column_config.TextColumn(
            "participant_id",
            required=True,
            help="Existing IDs must remain unchanged; new row IDs are allowed.",
        )
    }
    group_column = next((name for name in header if name.lower() == "group"), "group")
    column_config[group_column] = st.column_config.TextColumn(
        group_column,
        required=True,
        help="Required for every participant, including new rows.",
    )
    # st.data_editor() does not accept help= on Streamlit 1.51.0, so the
    # canonical guidance is rendered as an always-visible inline caption.
    st.caption(ui_help.inline_guidance("control.edit_table"))
    edited = st.data_editor(
        original,
        column_config=column_config,
        num_rows="dynamic",
        hide_index=True,
        use_container_width=True,
        key=f"participants_grid_{project.id}_{reset}",
    )
    plan = plan_grid_import(project, rows, edited, header)
    st.markdown("### Grid change preview")
    result = _render_plan_review(project, user, plan, "participants_grid")
    if result:
        st.session_state[reset_key] = reset + 1
        st.rerun()


def _render_paste_editor(project, user, header):
    st.markdown("### Paste a table")
    st.caption(
        "Paste a table from Excel or Google Sheets, including its header row. "
        "Tab, comma, and semicolon delimiters are detected. New valid columns "
        "are appended; omitted columns and participants are not deleted."
    )
    st.code(
        "participant_id\tgroup\tAge\tGender\tSite\n"
        "sub-901\tControl\t65\tF\tHKBU\n"
        "sub-902\tWalking\t64\tM\tHKBU",
        language="text",
    )
    reset_key = f"participants_paste_reset_{project.id}"
    plan_key = f"participants_paste_plan_{project.id}"
    reset = int(st.session_state.get(reset_key, 0))
    text_key = f"participants_paste_text_{project.id}_{reset}"
    content = st.text_area(
        "Pasted participant table",
        height=220,
        key=text_key,
        placeholder="participant_id\tgroup\tAge\tGender\nsub-901\tControl\t65\tF",
        help=ui_help.resolve_tooltip("control.edit_table"),
    )
    if st.button("Preview pasted table", type="primary", key=f"preview_paste_{project.id}", help=ui_help.resolve_tooltip("control.preview")):
        if not content.strip():
            st.error("Paste a table with a header row first.")
            st.session_state.pop(plan_key, None)
        else:
            try:
                plan = plan_participant_import(
                    project,
                    content.encode("utf-8"),
                    "participants.csv",
                )
                plan["paste_sha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
                plan["editor"] = "paste"
                st.session_state[plan_key] = plan
            except ValueError as exc:
                st.error(str(exc))
                st.session_state.pop(plan_key, None)

    plan = st.session_state.get(plan_key)
    if plan and content.strip():
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if digest != plan.get("paste_sha256"):
            st.session_state.pop(plan_key, None)
            plan = None
            st.info("The pasted content changed. Preview it again.")
    if plan:
        new_columns = [name for name in plan.get("header", []) if name not in header]
        if new_columns:
            st.info(
                "New columns will be appended in this order: "
                + ", ".join(new_columns)
                + ". Existing participants omitted from the paste receive blank values."
            )
        st.markdown("### Pasted-table change preview")
        result = _render_plan_review(project, user, plan, "participants_paste")
        if result:
            st.session_state.pop(plan_key, None)
            st.session_state[reset_key] = reset + 1
            st.rerun()


def _render_file_import(project, user):
    st.markdown("### Import a participant CSV/TSV")
    st.markdown(
        "Required columns: `participant_id` and `group`. Aliases such as "
        "`subject`, `subject_id`, `grouping`, and `arm` are accepted. Optional "
        "columns such as `Age`, `Gender`, `name_en`, `name_zh`, `preferred_name`, "
        "and `notes` are preserved. Additional columns with letters, digits, and "
        "underscores in the header are supported. Files must be UTF-8 encoded."
    )
    st.code(
        "participant_id,group,Age,Gender,name_en,name_zh,preferred_name,notes\n"
        "001,Control,65,F,Chan Tai Ming,陳大文,大文,Retired teacher\n"
        "002,Walking,64,M,Wong Siu Kuen,黃小娟,小娟,Night walks\n",
        language="csv",
    )
    st.caption(
        "Rows are merged: omitted participants are unchanged, blank optional cells "
        "keep existing values, duplicate IDs are rejected, and new group labels are "
        "shown as warnings. Applying always creates a backup."
    )

    uploader_key = f"participants_upload_{project.id}"
    plan_key = f"participants_import_plan_{project.id}"
    uploaded = st.file_uploader(
        "Participant CSV or TSV", type=["csv", "tsv", "txt"], key=uploader_key,
        help=ui_help.resolve_tooltip("control.select_input_files"),
    )
    if uploaded is None:
        return
    data = uploaded.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    plan = st.session_state.get(plan_key)
    if not plan or plan.get("upload_sha256") != digest:
        try:
            plan = plan_participant_import(project, data, uploaded.name)
            plan["upload_sha256"] = digest
            st.session_state[plan_key] = plan
        except ValueError as exc:
            st.error(str(exc))
            st.session_state.pop(plan_key, None)
            return
    st.markdown("### Import preview")
    result = _render_plan_review(project, user, st.session_state[plan_key], "participants_file")
    if result:
        st.session_state.pop(plan_key, None)
        st.session_state.pop(uploader_key, None)
        st.rerun()


def render() -> None:
    project = st.session_state.get("active_project_obj")
    user = st.session_state.get("current_user") or {}
    if project is None:
        st.error("No active project.")
        return

    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.ingest"))

    st.header("👥 Participants")
    try:
        expected_sessions = configured_sessions(project)
    except IngestValidationError as exc:
        st.error(str(exc))
        return
    st.info(
        "New participants must be added here before they can be uploaded. "
        "Upload DICOM offers only registered participants and these configured "
        f"sessions: {', '.join(expected_sessions)}."
    )
    success_key = f"participants_import_success_{project.id}"
    if st.session_state.get(success_key):
        st.success(st.session_state.pop(success_key))
    st.caption(
        "DICOM PatientName is shown for verification but is kept outside BIDS "
        "participants.tsv. Project files remain under this project's registered root."
    )

    rows = _current_rows(project)
    header = _current_header(project)
    overview, grid, paste, file_import = st.tabs(
        ["Overview", "Edit grid", "Paste table", "CSV / TSV import"]
    )
    with overview:
        _render_overview(project, rows, expected_sessions)
    with grid:
        _render_grid_editor(project, user, rows, header)
    with paste:
        _render_paste_editor(project, user, header)
    with file_import:
        _render_file_import(project, user)
