"""Dashboard snapshot and archive metadata cache tests."""

from __future__ import annotations

import json
from pathlib import Path

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from utils import dashboard_cache
from utils.ingest_jobs import create_job
from utils.ingest_summary import _archive_patient_names


def test_snapshot_reuses_unchanged_data_and_invalidates_on_change(
    temp_project, monkeypatch
):
    dashboard_cache.clear_dashboard_snapshot_cache()
    calls = []
    original = dashboard_cache.list_session_inventory

    def counted(project):
        calls.append(project.id)
        return original(project)

    monkeypatch.setattr(dashboard_cache, "list_session_inventory", counted)
    try:
        first_records, first_summary = dashboard_cache.get_dashboard_snapshot(
            temp_project
        )
        second_records, second_summary = dashboard_cache.get_dashboard_snapshot(
            temp_project
        )
        assert calls == [temp_project.id]
        assert second_records == first_records
        assert second_summary == first_summary

        target = temp_project.bids_dir / "sub-902" / "ses-01" / "anat" / "new.nii.gz"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"metadata change")
        dashboard_cache.get_dashboard_snapshot(temp_project)
        assert calls == [temp_project.id, temp_project.id]

        dashboard_cache.get_dashboard_snapshot(temp_project, rescan=True)
        assert calls == [temp_project.id, temp_project.id, temp_project.id]
    finally:
        dashboard_cache.clear_dashboard_snapshot_cache()


def test_dashboard_signature_changes_with_job_metadata(temp_project):
    before = dashboard_cache.dashboard_input_signature(temp_project)
    job_dir = create_job(temp_project, "sub-902", "ses-01", "tester", "inbox")
    after_create = dashboard_cache.dashboard_input_signature(temp_project)
    assert after_create != before
    (job_dir / "series.json").write_text(
        json.dumps({"series": []}), encoding="utf-8"
    )
    assert dashboard_cache.dashboard_input_signature(temp_project) != after_create


def _write_dicom(path: Path, name: str) -> None:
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
    path.parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(str(path), enforce_file_format=True)


def test_archive_name_cache_skips_unchanged_dicom_reads(temp_project, monkeypatch):
    path = (
        Path(temp_project.archive_dir)
        / "sub-902" / "ses-01" / "job-1" / "dicoms" / "series-001" / "one.dcm"
    )
    _write_dicom(path, "TEST PATIENT")
    assert _archive_patient_names(temp_project) == {
        ("sub-902", "ses-01"): ["TEST PATIENT"]
    }

    def fail_if_reread(*args, **kwargs):
        raise AssertionError("unchanged archive DICOM was reread")

    monkeypatch.setattr(pydicom, "dcmread", fail_if_reread)
    assert _archive_patient_names(temp_project) == {
        ("sub-902", "ses-01"): ["TEST PATIENT"]
    }


def test_archive_name_cache_merges_multiple_attempts(temp_project):
    for job_id, name in (("job-1", "FIRST ATTEMPT"), ("job-2", "SECOND ATTEMPT")):
        _write_dicom(
            Path(temp_project.archive_dir)
            / "sub-902"
            / "ses-01"
            / job_id
            / "dicoms"
            / "series-001"
            / "one.dcm",
            name,
        )
    assert _archive_patient_names(temp_project) == {
        ("sub-902", "ses-01"): ["FIRST ATTEMPT", "SECOND ATTEMPT"]
    }


def test_indexed_signature_avoids_dicom_tree_traversal(temp_project, monkeypatch):
    from utils.metadata_index import scan_project_metadata

    scan_project_metadata(temp_project, [], include_static=True)
    calls = []
    original = dashboard_cache._directory_tree_signature

    def counted(root, **kwargs):
        calls.append(Path(root))
        return original(root, **kwargs)

    monkeypatch.setattr(dashboard_cache, "_directory_tree_signature", counted)
    before = dashboard_cache.dashboard_input_signature(temp_project)
    assert Path(temp_project.dicom_dir) not in calls
    assert Path(temp_project.archive_dir) not in calls

    inbox = Path(temp_project.dicom_dir) / "sub-902" / "ses-01"
    _write_dicom(inbox / "series" / "one.dcm", "TEST PATIENT")
    assert dashboard_cache.dashboard_input_signature(temp_project) == before
    scan_project_metadata(temp_project)
    assert dashboard_cache.dashboard_input_signature(temp_project) != before


def test_index_signature_failure_uses_legacy_tree_fallback(temp_project, monkeypatch):
    from utils.metadata_index import scan_project_metadata

    scan_project_metadata(temp_project, [], include_static=True)
    calls = []
    original = dashboard_cache._directory_tree_signature

    def counted(root, **kwargs):
        calls.append(Path(root))
        return original(root, **kwargs)

    monkeypatch.setattr(dashboard_cache, "_directory_tree_signature", counted)
    monkeypatch.setattr(
        dashboard_cache,
        "metadata_index_revision",
        lambda project: (_ for _ in ()).throw(RuntimeError("index unavailable")),
    )
    dashboard_cache.dashboard_input_signature(temp_project)
    assert Path(temp_project.dicom_dir) in calls
    assert Path(temp_project.archive_dir) in calls


def test_warm_indexed_snapshot_skips_all_builders(temp_project, monkeypatch):
    from utils.metadata_index import scan_project_metadata

    scan_project_metadata(temp_project, [], include_static=True)
    monkeypatch.setattr(dashboard_cache, "schedule_metadata_refresh", lambda project: False)
    dashboard_cache.clear_dashboard_snapshot_cache()
    try:
        first_records, first_summary = dashboard_cache.get_dashboard_snapshot(temp_project)

        def fail_builder(*args, **kwargs):
            raise AssertionError("unchanged indexed snapshot invoked a builder")

        monkeypatch.setattr(dashboard_cache, "list_session_inventory", fail_builder)
        monkeypatch.setattr(dashboard_cache, "build_ingest_summary", fail_builder)
        monkeypatch.setattr(dashboard_cache, "scan_inbox", fail_builder)
        second_records, second_summary = dashboard_cache.get_dashboard_snapshot(temp_project)
        assert second_records == first_records
        assert second_summary["issues"] == first_summary["issues"]
    finally:
        dashboard_cache.clear_dashboard_snapshot_cache()


def test_rescan_rebuilds_corrupt_index(temp_project, monkeypatch):
    from utils.metadata_index import index_path, index_status

    path = index_path(temp_project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not a sqlite database")
    monkeypatch.setattr(dashboard_cache, "schedule_metadata_refresh", lambda project: False)
    dashboard_cache.clear_dashboard_snapshot_cache()
    try:
        _, summary = dashboard_cache.get_dashboard_snapshot(temp_project, rescan=True)
        assert summary["index_rebuilt"] is True
        assert index_status(temp_project)["exists"] is True
    finally:
        dashboard_cache.clear_dashboard_snapshot_cache()


def test_rescan_timeout_keeps_snapshot_usable(temp_project, monkeypatch):
    monkeypatch.setattr(dashboard_cache, "schedule_metadata_refresh", lambda project: False)

    def timeout(*args, **kwargs):
        raise TimeoutError("synthetic lock timeout")

    monkeypatch.setattr(dashboard_cache, "scan_project_metadata", timeout)
    dashboard_cache.clear_dashboard_snapshot_cache()
    try:
        _, summary = dashboard_cache.get_dashboard_snapshot(temp_project, rescan=True)
        assert summary["rescan_pending"] is True
    finally:
        dashboard_cache.clear_dashboard_snapshot_cache()


def test_explicit_rescan_refreshes_index_without_background_schedule(
    temp_project, monkeypatch
):
    calls = []
    original = dashboard_cache.scan_project_metadata

    def counted(project):
        calls.append(project.id)
        return original(project)

    monkeypatch.setattr(dashboard_cache, "scan_project_metadata", counted)
    monkeypatch.setattr(
        dashboard_cache,
        "schedule_metadata_refresh",
        lambda project: (_ for _ in ()).throw(AssertionError("background scan scheduled")),
    )
    dashboard_cache.clear_dashboard_snapshot_cache()
    try:
        dashboard_cache.get_dashboard_snapshot(temp_project, rescan=True)
        assert calls == [temp_project.id]
    finally:
        dashboard_cache.clear_dashboard_snapshot_cache()
