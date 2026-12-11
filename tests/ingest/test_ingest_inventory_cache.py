"""Project-scoped Streamlit inventory cache tests."""

from __future__ import annotations

from types import SimpleNamespace

import streamlit as st

from utils import ingest_inventory_cache as cache
from utils.session_keys import SessionKey


def test_inventory_cache_rescans_and_invalidates_by_project(monkeypatch):
    st.session_state.clear()
    calls = []
    records = [
        SimpleNamespace(
            subject="sub-902",
            session="ses-01",
            key=SessionKey("longevity", "sub-902", "ses-01"),
        )
    ]

    def build(project):
        calls.append(project.id)
        if project.id == "longevity":
            return list(records)
        return [
            SimpleNamespace(
                subject="sub-902",
                session="ses-01",
                key=SessionKey(project.id, "sub-902", "ses-01"),
            )
        ]

    monkeypatch.setattr(cache, "list_session_inventory", build)
    longevity = SimpleNamespace(id="longevity")
    loneliness = SimpleNamespace(id="loneliness")

    assert cache.get_session_inventory(longevity) == records
    assert cache.get_session_inventory(longevity) == records
    keyed = cache.get_session_inventory_by_key(longevity)
    assert set(keyed) == {SessionKey("longevity", "sub-902", "ses-01")}
    assert cache.get_session_inventory_by_pair(longevity)[
        ("sub-902", "ses-01")
    ] == records[0]
    assert calls == ["longevity"]

    loneliness_keyed = cache.get_session_inventory_by_key(loneliness)
    assert set(loneliness_keyed) == {
        SessionKey("loneliness", "sub-902", "ses-01")
    }
    assert set(keyed).isdisjoint(loneliness_keyed)
    assert calls == ["longevity", "loneliness"]
    cache.get_session_inventory(longevity, rescan=True)
    assert calls == ["longevity", "loneliness", "longevity"]

    cache.invalidate_session_inventory(longevity)
    cache.get_session_inventory(longevity)
    assert calls == ["longevity", "loneliness", "longevity", "longevity"]

    cache.invalidate_session_inventory()
    cache.get_session_inventory(loneliness)
    assert calls == [
        "longevity",
        "loneliness",
        "longevity",
        "longevity",
        "loneliness",
    ]
