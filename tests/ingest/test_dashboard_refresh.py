"""Detached Dashboard metadata refresh scheduling tests."""

from __future__ import annotations

import sys

from utils.dashboard_refresh import (
    clear_refresh_state,
    metadata_refresh_in_progress,
    record_metadata_refresh,
    schedule_metadata_refresh,
)
from utils.metadata_index import scan_project_metadata
from utils.paths import file_lock


def test_refresh_is_throttled_and_deduplicated(temp_project, monkeypatch):
    scan_project_metadata(temp_project, [], include_static=True)
    started = []

    class FakeProcess:
        def __init__(self, args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def poll(self):
            return None

    def popen(args, **kwargs):
        process = FakeProcess(args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr("utils.dashboard_refresh.subprocess.Popen", popen)
    clear_refresh_state()
    try:
        assert schedule_metadata_refresh(temp_project) is True
        assert schedule_metadata_refresh(temp_project) is False
        assert metadata_refresh_in_progress(temp_project) is True
        assert len(started) == 1
        assert started[0].args[-2:] == ["--project", temp_project.id]
    finally:
        clear_refresh_state()


def test_synchronous_rescan_throttles_detached_refresh(temp_project):
    scan_project_metadata(temp_project, [], include_static=True)
    clear_refresh_state()
    try:
        record_metadata_refresh(temp_project)
        assert schedule_metadata_refresh(temp_project) is False
        assert metadata_refresh_in_progress(temp_project) is False
    finally:
        clear_refresh_state()


def test_project_worker_lock_prevents_duplicate_full_scan(temp_project, monkeypatch):
    from neuconn_app import metadata_index_worker

    lock_path = temp_project.ingest_dir / "locks" / "metadata_index_refresh.lock"

    def fail_scan(*args, **kwargs):
        raise AssertionError("duplicate project scan passed the refresh lock")

    monkeypatch.setattr(metadata_index_worker, "scan_project_metadata", fail_scan)
    monkeypatch.setattr(
        sys, "argv", ["metadata_index_worker", "--project", temp_project.id]
    )
    with file_lock(lock_path):
        assert metadata_index_worker.main() == 0
