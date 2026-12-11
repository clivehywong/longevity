"""Stage indicators for registered subject/session upload panels."""

from __future__ import annotations

from typing import Dict, Iterable, Mapping, Optional, Tuple

from .ingest_sessions import SessionInventoryRecord, list_session_inventory
from .projects import Project


PROCESSING_STATUSES = {"created", "queued", "extracting", "mapping"}
COMMITTED_STATUSES = {"committed", "completed"}


def stage_icon(bids_exists: bool, job_statuses: Iterable[str]) -> str:
    """Return a compact stage icon without conflating upload and commit."""

    statuses = list(job_statuses)
    live = next(
        (
            status
            for status in statuses
            if status in PROCESSING_STATUSES or status in ("review_ready", "failed")
        ),
        "",
    )
    if live == "review_ready":
        suffix = "🟡"
    elif live == "failed":
        suffix = "❌"
    elif live in PROCESSING_STATUSES:
        suffix = "🔄"
    else:
        suffix = ""

    if bids_exists:
        return "✅" + suffix
    if suffix:
        return suffix
    if any(status in COMMITTED_STATUSES for status in statuses):
        return "⚠️"  # Job says committed, but the authoritative BIDS session is absent.
    return "🔳"


def session_stage_icons(
    project: Project,
    inventory: Optional[Mapping[object, SessionInventoryRecord]] = None,
) -> Dict[Tuple[str, str], str]:
    """Build stage icons from the canonical BIDS/session/attempt inventory."""

    records = (
        inventory.values()
        if inventory is not None
        else list_session_inventory(project)
    )
    icons: Dict[Tuple[str, str], str] = {}
    for record in records:
        key = (record.subject, record.session)
        # Empty expected pairs use the grid's not-uploaded fallback. Keeping them
        # out of this mapping also preserves the lightweight compatibility API.
        if not (record.bids_present or record.attempts or record.override_status):
            continue
        if record.override_status:
            icons[key] = "➖"
            continue
        representatives = (
            record.representative_live,
            record.representative_failed,
            record.representative_committed,
        )
        statuses = [item.status for item in representatives if item is not None]
        icons[key] = stage_icon(record.bids_present, statuses)
    return icons
