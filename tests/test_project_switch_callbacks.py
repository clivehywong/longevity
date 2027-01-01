"""Regression tests for query-param sync callbacks fired during project switches."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "neuconn_app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


def _load_ingest_dashboard_module():
    path = APP_ROOT / "pages_ingest" / "00_ingest_dashboard.py"
    spec = importlib.util.spec_from_file_location("test_ingest_dashboard_cb", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_app_module(monkeypatch: pytest.MonkeyPatch):
    import streamlit as st

    monkeypatch.setattr(st, "set_page_config", lambda *args, **kwargs: None)
    sys.modules.pop("app", None)
    return importlib.import_module("app")


def _patch_state(monkeypatch: pytest.MonkeyPatch, module, state: dict, params: dict) -> None:
    monkeypatch.setattr(module.st, "session_state", state)
    monkeypatch.setattr(module.st, "query_params", params)


def test_sync_query_param_from_state_handles_missing_none_and_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from utils import ingest_navigation

    state: dict = {}
    params: dict = {"existing": "keep"}
    _patch_state(monkeypatch, ingest_navigation, state, params)

    ingest_navigation.sync_query_param_from_state("dashboard_section")
    assert params == {"existing": "keep"}

    state["dashboard_section"] = None
    ingest_navigation.sync_query_param_from_state("dashboard_section")
    assert params == {"existing": "keep"}

    state["dashboard_section"] = "Recent jobs"
    ingest_navigation.sync_query_param_from_state("dashboard_section")
    assert params == {"existing": "keep", "dashboard_section": "Recent jobs"}

    ingest_navigation.sync_query_param_from_state(
        "dashboard_section", query_param="section"
    )
    assert params == {
        "existing": "keep",
        "dashboard_section": "Recent jobs",
        "section": "Recent jobs",
    }
    assert "dashboard_section" in state


def test_dashboard_section_callback_survives_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _load_ingest_dashboard_module()
    state: dict = {}
    params: dict = {"dashboard_section": "Missing sessions"}
    _patch_state(monkeypatch, dashboard, state, params)

    dashboard._sync_dashboard_section_query()
    assert params == {"dashboard_section": "Missing sessions"}

    state["dashboard_section"] = None
    dashboard._sync_dashboard_section_query()
    assert params == {"dashboard_section": "Missing sessions"}

    state["dashboard_section"] = "Recent jobs"
    dashboard._sync_dashboard_section_query()
    assert params == {"dashboard_section": "Recent jobs"}


def test_ingest_page_callback_survives_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_module = _load_app_module(monkeypatch)
    state: dict = {}
    params: dict = {"ingest_page": "Dashboard"}
    _patch_state(monkeypatch, app_module, state, params)

    app_module._sync_ingest_page_query()
    assert params == {"ingest_page": "Dashboard"}

    state["ingest_page"] = None
    app_module._sync_ingest_page_query()
    assert params == {"ingest_page": "Dashboard"}

    state["ingest_page"] = "Participants"
    app_module._sync_ingest_page_query()
    assert params == {"ingest_page": "Participants"}
