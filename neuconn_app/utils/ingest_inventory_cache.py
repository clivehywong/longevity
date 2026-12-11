"""Session-state cache for the read-only ingest session inventory."""

from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

import streamlit as st

from .ingest_sessions import SessionInventoryRecord, list_session_inventory
from .projects import Project
from .session_keys import Pair, SessionKey


_PREFIX = "ingest_session_inventory_"


def _keys(project: Project) -> Tuple[str, str]:
    return (
        f"{_PREFIX}records_{project.id}",
        f"{_PREFIX}keys_{project.id}",
    )


def invalidate_session_inventory(project: Project | None = None) -> None:
    """Invalidate one project's inventory, or all projects after job updates."""

    if project is not None:
        for key in _keys(project):
            st.session_state.pop(key, None)
        return
    for key in list(st.session_state):
        if str(key).startswith(_PREFIX):
            st.session_state.pop(key, None)


def set_session_inventory(
    project: Project, records: Iterable[SessionInventoryRecord]
) -> None:
    """Install a known inventory snapshot and its keyed mapping in session state."""

    records_key, keys_key = _keys(project)
    records = list(records)
    st.session_state[records_key] = records
    st.session_state[keys_key] = {record.key: record for record in records}


def get_session_inventory(
    project: Project, rescan: bool = False
) -> List[SessionInventoryRecord]:
    """Return a cached inventory, rebuilding only initially or on explicit rescan."""

    records_key, _ = _keys(project)
    if rescan:
        invalidate_session_inventory(project)
    if records_key not in st.session_state:
        st.session_state[records_key] = list_session_inventory(project)
    return st.session_state[records_key]


def get_session_inventory_by_key(
    project: Project, rescan: bool = False
) -> Dict[SessionKey, SessionInventoryRecord]:
    """Return the cached inventory keyed by project/subject/session."""

    _, keys_key = _keys(project)
    records = get_session_inventory(project, rescan=rescan)
    if keys_key not in st.session_state:
        st.session_state[keys_key] = {record.key: record for record in records}
    return st.session_state[keys_key]


def get_session_inventory_by_pair(
    project: Project, rescan: bool = False
) -> Dict[Pair, SessionInventoryRecord]:
    """Compatibility wrapper using legacy pairs within one active project."""

    return {
        key.pair: record
        for key, record in get_session_inventory_by_key(
            project, rescan=rescan
        ).items()
    }
