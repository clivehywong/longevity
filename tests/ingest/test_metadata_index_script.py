"""Metadata index backfill/CLI failure handling tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from script import build_metadata_index as script_module
from utils.metadata_index import _connect, query_dicom_records
from tests.ingest.test_metadata_index import _write_dicom


def test_backfill_rejects_unknown_project(temp_project, monkeypatch):
    monkeypatch.setattr(
        "sys.argv", ["build_metadata_index.py", "--project", "missing"]
    )
    with pytest.raises(SystemExit) as result:
        script_module.main()
    assert result.value.code == 2


def test_backfill_dicom_only_skips_static_inventory(temp_project, monkeypatch):
    root = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        root / "series-folder" / "one.dcm",
        acquisition="20250828143907.000000",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["build_metadata_index.py", "--project", "longevity", "--dicom-only"],
    )
    assert script_module.main() == 0
    assert query_dicom_records(temp_project, root) is not None
    with _connect(temp_project, readonly=True) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM files WHERE kind IN ('bids', 'job', 'identity')"
        ).fetchone()[0]
    assert count == 0


def test_backfill_continues_after_project_error(monkeypatch, capsys):
    projects = {
        "first": SimpleNamespace(id="first"),
        "second": SimpleNamespace(id="second"),
    }
    monkeypatch.setattr(script_module, "load_projects", lambda: projects)

    def scan(project, include_static=True):
        if project.id == "first":
            raise RuntimeError("synthetic project failure")
        return {
            "indexed": 0,
            "skipped": 0,
            "errors": 0,
            "files": 0,
            "status": "complete",
        }

    monkeypatch.setattr(script_module, "scan_project_metadata", scan)
    monkeypatch.setattr("sys.argv", ["build_metadata_index.py", "--project", "all"])
    assert script_module.main() == 1
    output = capsys.readouterr().out
    assert "synthetic project failure" in output
    assert '"project": "second"' in output
