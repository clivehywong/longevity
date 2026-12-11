"""Validation helpers for spreadsheet-style participant editing."""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd

from .participants import plan_participant_import


def clean_participant_frame(
    rows: List[Dict[str, Any]], columns: List[str] | None = None
) -> pd.DataFrame:
    """Return a text-only frame suitable for st.data_editor."""

    frame = pd.DataFrame(rows)
    if columns is not None:
        frame = frame.reindex(columns=columns)
    if "participant_id" not in frame.columns:
        frame.insert(0, "participant_id", "")
    frame = frame.fillna("").astype(str)
    return frame


def _clean_edited_frame(frame: pd.DataFrame) -> pd.DataFrame:
    cleaned = frame.copy()
    for column in cleaned.columns:
        cleaned[column] = cleaned[column].map(
            lambda value: "" if pd.isna(value) else str(value).strip()
        )
    return cleaned


def plan_grid_import(
    project: Any,
    original_rows: List[Dict[str, Any]],
    edited_frame: pd.DataFrame,
    original_columns: List[str] | None = None,
) -> Dict[str, Any]:
    """Validate grid edits and convert them to the guarded import format.

    Existing participant IDs are immutable and original rows cannot be deleted.
    New rows are allowed and are validated by the same import planner used by
    file and pasted-table imports.
    """

    original = clean_participant_frame(original_rows, original_columns)
    edited = _clean_edited_frame(edited_frame)
    errors: List[str] = []

    deleted = [index for index in original.index if index not in edited.index]
    if deleted:
        errors.append(
            "Row deletion is not allowed. Restore all original participant rows "
            "before reviewing the changes."
        )

    for index in original.index:
        if index not in edited.index:
            continue
        before = str(original.at[index, "participant_id"])
        after = str(edited.at[index, "participant_id"])
        if before != after:
            errors.append(
                f"Existing participant ID {before!r} is locked. Restore it; "
                "use the migration tool for intentional ID changes."
            )

    # The grid cannot add columns. Paste-table import handles those separately.
    unexpected = [name for name in edited.columns if name not in original.columns]
    if unexpected:
        errors.append(
            "New columns must be added through Paste table, not the grid: "
            + ", ".join(unexpected)
        )

    content = edited.to_csv(
        sep="\t", index=False, lineterminator="\n"
    ).encode("utf-8")
    plan = plan_participant_import(project, content, "participants.csv")
    plan["errors"] = errors + list(plan.get("errors", []))
    plan["editor"] = "grid"
    return plan
