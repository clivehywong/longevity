"""SQLite metadata index incrementality, recovery, and isolation tests."""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from utils.paths import file_lock
from utils.metadata_index import (
    index_path,
    index_status,
    metadata_index_revision,
    query_dicom_patient_names,
    query_dicom_records,
    scan_project_metadata,
)


def _write_dicom(path: Path, *, acquisition: str, name: str = "TEST PATIENT") -> None:
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = name
    ds.PatientID = "902"
    ds.Modality = "MR"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
    ds.SOPInstanceUID = "1.2.826.0.1.3680043.8.498.1.1"
    ds.StudyInstanceUID = "1.2.826.0.1.3680043.8.498.1"
    ds.SeriesInstanceUID = "1.2.826.0.1.3680043.8.498.1.2"
    ds.SeriesNumber = 6
    ds.SeriesDescription = "t1_mprage"
    ds.AcquisitionDateTime = acquisition
    ds.InstanceNumber = 1
    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)


def test_incremental_index_skips_unchanged_and_tracks_deletion(temp_project, monkeypatch):
    root = temp_project.ingest_dir / "jobs" / "job-1" / "dicoms"
    path = root / "series-001" / "one.dcm"
    _write_dicom(path, acquisition="20250828143907.000000")

    first = scan_project_metadata(temp_project, [root], include_static=False)
    assert first["indexed"] == 1
    assert index_path(temp_project).stat().st_mode & 0o777 == 0o600
    records = query_dicom_records(temp_project, root)
    assert len(records) == 1
    assert records[0]["acquisition_time"] == "2025-08-28T14:39:07"

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("unchanged DICOM was reread")

    monkeypatch.setattr(pydicom, "dcmread", fail_if_reread)
    second = scan_project_metadata(temp_project, [root], include_static=False)
    assert second["skipped"] == 1
    assert second["indexed"] == 0

    path.unlink()
    scan_project_metadata(temp_project, [root], include_static=False)
    assert query_dicom_records(temp_project, root) == []


def test_failed_header_read_is_retryable_and_index_rebuilds(temp_project, monkeypatch):
    root = temp_project.ingest_dir / "jobs" / "job-1" / "dicoms"
    path = root / "series-001" / "one.dcm"
    _write_dicom(path, acquisition="20250828143907.000000")
    import utils.metadata_index as module

    original = module._dicom_record

    def fail_once(*args, **kwargs):
        raise RuntimeError("synthetic read interruption")

    monkeypatch.setattr(module, "_dicom_record", fail_once)
    failed = scan_project_metadata(temp_project, [root], include_static=False)
    assert failed["errors"] == 1
    assert query_dicom_records(temp_project, root) == []

    # The failed file has error status, so it must be retried rather than skipped.
    monkeypatch.setattr(module, "_dicom_record", original)
    recovered = scan_project_metadata(temp_project, [root], include_static=False)
    assert recovered["indexed"] == 1

    for suffix in ("", "-wal", "-shm"):
        Path(str(index_path(temp_project)) + suffix).unlink(missing_ok=True)
    rebuilt = scan_project_metadata(temp_project, [root], include_static=False)
    assert rebuilt["indexed"] == 1
    assert index_status(temp_project)["dicom_instances"] == 1


def test_indexed_timeline_matches_legacy_and_reuses_headers(temp_project, monkeypatch):
    from utils.identity_timeline import (
        summarize_timeline,
        timeline_for_job,
        timeline_for_series,
    )

    job_dir = temp_project.ingest_dir / "jobs" / "job-1"
    first = job_dir / "dicoms" / "series-001" / "one.dcm"
    second = job_dir / "dicoms" / "series-002" / "one.dcm"
    _write_dicom(first, acquisition="20250828143907.000000", name="TEST PATIENT")
    _write_dicom(second, acquisition="20250828143939.000000", name="TEST PATIENT")
    expected_rows = timeline_for_series([first.parent, second.parent])
    expected_summary = summarize_timeline(expected_rows)

    indexed = timeline_for_job(
        job_dir, {}, persist=False, project=temp_project
    )
    assert indexed["index_source"] == "sqlite"
    assert indexed["series"] == expected_rows
    assert indexed["summary"] == expected_summary
    assert indexed["summary"]["largest_gap_seconds"] == 32.0

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("warm timeline reread a DICOM header")

    monkeypatch.setattr(pydicom, "dcmread", fail_if_reread)
    warm = timeline_for_job(job_dir, {}, persist=False, project=temp_project)
    assert warm["series"] == expected_rows
    assert warm["summary"] == expected_summary


def test_timeline_falls_back_to_legacy_scan_on_index_failure(temp_project, monkeypatch):
    from utils import identity_timeline

    job_dir = temp_project.ingest_dir / "jobs" / "job-1"
    path = job_dir / "dicoms" / "series-001" / "one.dcm"
    _write_dicom(path, acquisition="20250828143907.000000")

    def fail_index(*args, **kwargs):
        raise RuntimeError("synthetic index failure")

    monkeypatch.setattr(identity_timeline, "_indexed_rows", fail_index)
    result = identity_timeline.timeline_for_job(
        job_dir, {}, persist=False, project=temp_project
    )
    assert result["index_source"] == "legacy"
    assert result["summary"]["series_count"] == 1


def test_project_databases_are_separate(temp_project):
    other_root = temp_project.root / "loneliness"
    other = replace(
        temp_project,
        id="loneliness",
        root=other_root,
        bids_dir=other_root / "bids",
        dicom_dir=other_root / "dicom",
        ingest_dir=other_root / ".neuconn" / "ingest",
        archive_dir=other_root / ".neuconn" / "dicom_archive",
    )
    first_path = (
        temp_project.ingest_dir / "jobs" / "job-1" / "dicoms" / "series-001" / "one.dcm"
    )
    second_path = (
        other.ingest_dir / "jobs" / "job-2" / "dicoms" / "series-001" / "one.dcm"
    )
    _write_dicom(first_path, acquisition="20250828143907.000000", name="PROJECT A")
    _write_dicom(second_path, acquisition="20250828143939.000000", name="PROJECT B")
    scan_project_metadata(temp_project, [first_path.parent.parent], include_static=False)
    scan_project_metadata(other, [second_path.parent.parent], include_static=False)
    assert index_path(temp_project) != index_path(other)
    first = query_dicom_records(temp_project, first_path.parent.parent)
    second = query_dicom_records(other, second_path.parent.parent)
    assert [row["patient_name"] for row in first] == ["PROJECT A"]
    assert [row["patient_name"] for row in second] == ["PROJECT B"]
    assert index_status(temp_project)["dicom_instances"] == 1
    assert index_status(other)["dicom_instances"] == 1


def test_query_before_scan_returns_none_without_creating_database(temp_project):
    root = temp_project.dicom_dir / "sub-902" / "ses-01"
    assert query_dicom_records(temp_project, root) is None
    assert not index_path(temp_project).exists()


def test_changed_dicom_is_reparsed(temp_project):
    root = temp_project.dicom_dir / "sub-902" / "ses-01"
    path = root / "series-folder" / "one.dcm"
    _write_dicom(path, acquisition="20250828143907.000000")
    scan_project_metadata(temp_project, [root], include_static=False)
    _write_dicom(path, acquisition="20250828143939.000000")
    os.utime(
        path,
        ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000),
    )
    result = scan_project_metadata(temp_project, [root], include_static=False)
    assert result["indexed"] == 1
    records = query_dicom_records(temp_project, root)
    assert records[0]["acquisition_time"] == "2025-08-28T14:39:39"


def test_read_only_query_preserves_db_and_private_wal_modes(temp_project):
    root = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(root / "series-folder" / "one.dcm", acquisition="20250828143907.000000")
    scan_project_metadata(temp_project, [root], include_static=False)
    before = index_path(temp_project).stat().st_mtime_ns
    assert query_dicom_records(temp_project, root) is not None
    assert index_path(temp_project).stat().st_mtime_ns == before
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(index_path(temp_project)) + suffix)
        if path.exists():
            assert path.stat().st_mode & 0o777 == 0o600


def test_vanished_file_during_scan_is_nonfatal(temp_project, monkeypatch):
    import utils.metadata_index as module

    root = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(root / "series-folder" / "one.dcm", acquisition="20250828143907.000000")

    def vanished(*args, **kwargs):
        raise FileNotFoundError("vanished during scan")

    monkeypatch.setattr(module, "_unchanged", vanished)
    result = scan_project_metadata(temp_project, [root], include_static=False)
    assert result["status"] == "complete"
    assert query_dicom_records(temp_project, root) == []


def test_default_backfill_supports_archive_and_inbox_parity(temp_project):
    archive = (
        temp_project.archive_dir / "sub-902" / "ses-01" / "job-1" / "dicoms"
    )
    inbox = temp_project.dicom_dir / "sub-903" / "ses-02"
    _write_dicom(
        archive / "series-001" / "one.dcm",
        acquisition="20250828143907.000000",
    )
    _write_dicom(
        inbox / "wrapper" / "inner" / "one.dcm",
        acquisition="20250828143939.000000",
    )
    _write_dicom(
        inbox / "series-special" / "two.dcm",
        acquisition="20250828144015.000000",
    )
    # Job/archive legacy reads omit non-series-* directories entirely.
    _write_dicom(
        archive / "other" / "ignored.dcm",
        acquisition="20250828144011.000000",
    )
    scan_project_metadata(temp_project, include_static=False)
    assert len(query_dicom_records(temp_project, archive)) == 1
    assert len(query_dicom_records(temp_project, inbox)) == 2

    archive_case = {
        "job_dir": "",
        "job_id": "job-1",
        "subject": "sub-902",
        "session": "ses-01",
    }
    inbox_case = {"job_dir": "", "job_id": "", "subject": "sub-903", "session": "ses-02"}
    from utils.identity_timeline import timeline_for_case, timeline_for_inbox, timeline_for_series

    archive_result = timeline_for_case(temp_project, archive_case)
    archive_expected = timeline_for_series([archive / "series-001"])
    assert archive_result["index_source"] == "sqlite"
    assert archive_result["series"] == archive_expected

    inbox_result = timeline_for_inbox(temp_project, "sub-903", "ses-02")
    inbox_expected = timeline_for_series(
        [inbox / "wrapper", inbox / "series-special"]
    )
    assert inbox_result["index_source"] == "sqlite"
    assert inbox_result["series"] == inbox_expected


def test_static_inventory_marks_deleted_job_metadata(temp_project):
    from utils.ingest_jobs import create_job

    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    scan_project_metadata(temp_project, [], include_static=True)
    (job_dir / "job.json").unlink()
    scan_project_metadata(temp_project, [], include_static=True)
    from utils.metadata_index import _connect

    with _connect(temp_project, readonly=True) as connection:
        row = connection.execute(
            "SELECT status FROM files WHERE path = ?",
            (str(job_dir / "job.json"),),
        ).fetchone()
    assert row["status"] == "deleted"


def test_schema_mismatch_requires_rebuild(temp_project):
    scan_project_metadata(temp_project, [], include_static=True)
    from utils.metadata_index import _connect

    with _connect(temp_project) as connection:
        connection.execute(
            "UPDATE scan_state SET value = '99' WHERE key = 'schema_version'"
        )
    with pytest.raises(RuntimeError, match="rebuild"):
        scan_project_metadata(temp_project, [], include_static=True)
    with pytest.raises(RuntimeError, match="rebuild"):
        query_dicom_records(temp_project, temp_project.dicom_dir)


def test_metadata_scan_lock_wait_is_bounded(temp_project):
    path = temp_project.ingest_dir / "locks" / "metadata-test.lock"
    with file_lock(path):
        with pytest.raises(TimeoutError, match="Timed out waiting"):
            with file_lock(path, timeout_seconds=0.01):
                pass


def test_indexed_patient_names_match_legacy_series_selection(temp_project, monkeypatch):
    archive = temp_project.archive_dir / "sub-902" / "ses-01" / "job-1" / "dicoms"
    _write_dicom(
        archive / "series-001" / "a.dcm",
        acquisition="20250828143907.000000",
        name="FIRST PATIENT",
    )
    _write_dicom(
        archive / "series-001" / "z.dcm",
        acquisition="20250828143908.000000",
        name="LATER NAME",
    )
    _write_dicom(
        archive / "series-002" / "a.dcm",
        acquisition="20250828143909.000000",
        name="SECOND SERIES",
    )
    second_archive = (
        temp_project.archive_dir / "sub-902" / "ses-01" / "job-2" / "dicoms"
    )
    _write_dicom(
        second_archive / "series-001" / "a.dcm",
        acquisition="20250828143910.000000",
        name="SECOND ATTEMPT",
    )
    scan_project_metadata(
        temp_project,
        [archive, second_archive],
        layout="series_dirs",
        include_static=False,
    )

    expected = ["FIRST PATIENT", "SECOND ATTEMPT", "SECOND SERIES"]
    assert query_dicom_patient_names(temp_project, archive) == [
        "FIRST PATIENT",
        "SECOND SERIES",
    ]
    from utils.ingest_summary import _archive_patient_names

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("indexed archive name lookup reread a DICOM header")

    monkeypatch.setattr(pydicom, "dcmread", fail_if_reread)
    assert _archive_patient_names(temp_project) == {
        ("sub-902", "ses-01"): expected
    }


def test_indexed_inbox_without_series_dirs_checks_all_root_files(temp_project):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        inbox / "a.dcm", acquisition="20250828143907.000000", name="NAME A"
    )
    _write_dicom(
        inbox / "b.dcm", acquisition="20250828143908.000000", name="NAME B"
    )
    scan_project_metadata(
        temp_project, [inbox], layout="first_level", include_static=False
    )
    assert query_dicom_patient_names(temp_project, inbox) == ["NAME A", "NAME B"]


def test_patient_name_source_with_header_errors_uses_legacy_fallback(temp_project):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        inbox / "series" / "a.dcm",
        acquisition="20250828143907.000000",
    )
    scan_project_metadata(temp_project, [inbox], include_static=False)
    from utils.metadata_index import _connect

    with _connect(temp_project) as connection:
        connection.execute(
            "UPDATE scan_state SET value = '1' WHERE key = ?",
            (f"source_errors:{inbox}",),
        )
    assert query_dicom_patient_names(temp_project, inbox) is None


def test_schema_one_migrates_without_rereading_dicom(temp_project, monkeypatch):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        inbox / "series" / "a.dcm", acquisition="20250828143907.000000"
    )
    scan_project_metadata(temp_project, [inbox], include_static=False)
    from utils.metadata_index import _connect

    with _connect(temp_project) as connection:
        connection.execute(
            "UPDATE scan_state SET value = '1' WHERE key = 'schema_version'"
        )

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("schema migration reread an unchanged DICOM")

    monkeypatch.setattr(pydicom, "dcmread", fail_if_reread)
    result = scan_project_metadata(temp_project, [inbox], include_static=False)
    assert result["skipped"] == 1
    assert index_status(temp_project)["schema_version"] == "2"
    assert query_dicom_patient_names(temp_project, inbox) == ["TEST PATIENT"]


def test_logical_revision_is_stable_and_tracks_changes(temp_project):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    path = inbox / "series" / "a.dcm"
    _write_dicom(path, acquisition="20250828143907.000000")
    scan_project_metadata(temp_project, [inbox], include_static=False)
    first = metadata_index_revision(temp_project)
    assert first is not None

    scan_project_metadata(temp_project, [inbox], include_static=False)
    assert metadata_index_revision(temp_project) == first

    from utils.metadata_index import store_bids_protocol_cache

    store_bids_protocol_cache(
        temp_project,
        "sub-902",
        "ses-01",
        "rules",
        "inputs",
        {"status": "pass", "issues": []},
    )
    assert metadata_index_revision(temp_project) == first

    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    scan_project_metadata(temp_project, [inbox], include_static=False)
    changed = metadata_index_revision(temp_project)
    assert changed > first

    path.unlink()
    scan_project_metadata(temp_project, [inbox], include_static=False)
    assert metadata_index_revision(temp_project) > changed


def test_in_progress_source_is_not_served_as_complete(temp_project):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        inbox / "series" / "a.dcm", acquisition="20250828143907.000000"
    )
    scan_project_metadata(temp_project, [inbox], include_static=False)
    from utils.metadata_index import _connect

    with _connect(temp_project) as connection:
        connection.execute(
            "UPDATE scan_state SET value = '1' WHERE key = ?",
            (f"source_scanning:{inbox}",),
        )
    assert query_dicom_records(temp_project, inbox) is None
    assert query_dicom_patient_names(temp_project, inbox) is None


def test_default_scan_reconciles_vanished_source_root(temp_project):
    inbox = temp_project.dicom_dir / "sub-902" / "ses-01"
    _write_dicom(
        inbox / "series" / "a.dcm", acquisition="20250828143907.000000"
    )
    scan_project_metadata(temp_project)
    assert query_dicom_records(temp_project, inbox)
    before = metadata_index_revision(temp_project)

    shutil.rmtree(inbox)
    scan_project_metadata(temp_project)
    assert query_dicom_records(temp_project, inbox) == []
    assert metadata_index_revision(temp_project) > before
