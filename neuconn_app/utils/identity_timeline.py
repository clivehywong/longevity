"""Acquisition-time evidence for DICOM series and sessions."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .paths import atomic_write_json


def parse_dicom_datetime(ds: Any) -> Optional[datetime]:
    """Parse acquisition time with documented fallbacks, preserving fractions."""

    def combine(date_value: Any, time_value: Any) -> Optional[datetime]:
        date = str(date_value or "").strip()
        time = str(time_value or "").strip()
        if len(date) != 8 or not date.isdigit() or not time:
            return None
        try:
            return datetime.strptime(date + time, "%Y%m%d%H%M%S.%f")
        except ValueError:
            try:
                return datetime.strptime(date + time.split(".", 1)[0], "%Y%m%d%H%M%S")
            except ValueError:
                return None

    direct = str(getattr(ds, "AcquisitionDateTime", "") or "").strip()
    if len(direct) >= 14 and direct[:14].isdigit():
        try:
            return datetime.strptime(direct, "%Y%m%d%H%M%S.%f")
        except ValueError:
            try:
                return datetime.strptime(direct[:14], "%Y%m%d%H%M%S")
            except ValueError:
                pass
    for date_field, time_field in (
        ("AcquisitionDate", "AcquisitionTime"),
        ("SeriesDate", "SeriesTime"),
        ("ContentDate", "ContentTime"),
        ("StudyDate", "StudyTime"),
    ):
        parsed = combine(getattr(ds, date_field, ""), getattr(ds, time_field, ""))
        if parsed:
            return parsed
    return None


def _first_datetime(ds: Any, field: str) -> str:
    return str(getattr(ds, field, "") or "")


def timeline_for_records(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build timeline rows from parsed legacy or SQLite DICOM records."""

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        path = Path(str(record.get("path", "")))
        source_root = Path(str(record.get("source_root", "")))
        # Existing series-directory scans do not include loose files directly
        # under the source root. Preserve that behavior for indexed reads.
        if source_root and path.parent == source_root:
            continue
        grouped.setdefault(str(record.get("series_dir", "")), []).append(record)
    rows = []
    for series_dir, items in grouped.items():
        items = sorted(items, key=lambda item: str(item.get("path", "")))
        first = items[0]
        times = sorted(
            datetime.fromisoformat(str(item["acquisition_time"]))
            for item in items
            if item.get("acquisition_time")
        )
        rows.append(
            {
                "series_dir": series_dir,
                "series_number": str(first.get("series_number", "") or ""),
                "description": str(first.get("description", "") or ""),
                "patient_name": str(first.get("patient_name", "") or ""),
                "study_uid": str(first.get("study_uid", "") or ""),
                "study_date": str(first.get("study_date", "") or ""),
                "study_time": str(first.get("study_time", "") or ""),
                "start": min(times).isoformat() if times else "",
                "end": max(times).isoformat() if times else "",
                "instances_with_time": len(times),
                "approximate": bool(first.get("approximate")),
            }
        )
    rows.sort(key=lambda row: (row["start"] or "9999", row["series_dir"]))
    previous_end = None
    for row in rows:
        start = datetime.fromisoformat(row["start"]) if row["start"] else None
        end = datetime.fromisoformat(row["end"]) if row["end"] else None
        row["gap_seconds"] = (
            max(0.0, (start - previous_end).total_seconds())
            if start and previous_end
            else None
        )
        if end:
            previous_end = end
    return rows


def timeline_for_series(
    series_dirs: Iterable[Path],
) -> List[Dict[str, Any]]:
    """Compute start/end and identity facts for each DICOM series directory."""

    import pydicom

    records = []
    for series_dir in sorted(Path(path) for path in series_dirs):
        if not series_dir.is_dir():
            continue
        for path in sorted(series_dir.rglob("*")):
            if not path.is_file():
                continue
            try:
                ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
            except Exception:
                continue
            parsed = parse_dicom_datetime(ds)
            records.append(
                {
                    "path": str(path),
                    "source_root": str(series_dir.parent),
                    "series_dir": series_dir.name,
                    "series_number": str(getattr(ds, "SeriesNumber", "") or ""),
                    "description": str(getattr(ds, "SeriesDescription", "") or ""),
                    "patient_name": str(getattr(ds, "PatientName", "") or ""),
                    "study_uid": str(getattr(ds, "StudyInstanceUID", "") or ""),
                    "study_date": str(getattr(ds, "StudyDate", "") or ""),
                    "study_time": str(getattr(ds, "StudyTime", "") or ""),
                    "acquisition_time": parsed.isoformat() if parsed else "",
                    "approximate": not bool(
                        getattr(ds, "AcquisitionDateTime", "")
                        or getattr(ds, "AcquisitionTime", "")
                    ),
                }
            )
    return timeline_for_records(records)


def summarize_timeline(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    starts = [row["start"] for row in rows if row.get("start")]
    ends = [row["end"] for row in rows if row.get("end")]
    gaps = [row["gap_seconds"] for row in rows if row.get("gap_seconds") is not None]
    largest = max(gaps) if gaps else None
    largest_row = next(
        (row for row in rows if row.get("gap_seconds") == largest), None
    )
    return {
        "series_count": len(rows),
        "start": min(starts) if starts else "",
        "end": max(ends) if ends else "",
        "largest_gap_seconds": largest,
        "largest_gap_description": (
            f"{largest_row['description']} ({largest_row['series_dir']})"
            if largest_row
            else ""
        ),
        "study_dates": sorted({row["study_date"] for row in rows if row["study_date"]}),
        "study_times": sorted({row["study_time"] for row in rows if row["study_time"]}),
        "study_uids": sorted({row["study_uid"] for row in rows if row["study_uid"]}),
        "patient_names": sorted(
            {row["patient_name"] for row in rows if row["patient_name"]}
        ),
        "approximate": any(row.get("approximate") for row in rows),
    }


def _indexed_rows(
    project: Any, source_root: Path, *, layout: str = "auto"
) -> List[Dict[str, Any]]:
    from .metadata_index import query_dicom_records, scan_project_metadata

    source_root = Path(source_root)
    scan_project_metadata(
        project, [source_root], layout=layout, include_static=False
    )
    records = query_dicom_records(project, source_root)
    if records is None:
        raise RuntimeError("DICOM source has not been indexed")
    return timeline_for_records(records)


def timeline_for_job(
    job_dir: Path,
    payload: Dict[str, Any],
    persist: bool = True,
    project: Any = None,
) -> Dict[str, Any]:
    """Read staged DICOMs for a job and persist the derived timeline."""

    job_dir = Path(job_dir)
    if project is None:
        from .projects import load_projects, project_for_path

        project = project_for_path(load_projects().values(), job_dir)
    index_source = "legacy"
    index_errors = 0
    rows = None
    if project is not None:
        try:
            rows = _indexed_rows(
                project, job_dir / "dicoms", layout="series_dirs"
            )
            index_source = "sqlite"
            from .metadata_index import source_error_count

            index_errors = source_error_count(project, job_dir / "dicoms")
        except Exception:
            rows = None
            index_errors = 0
    if rows is None:
        rows = timeline_for_series(
            path for path in (job_dir / "dicoms").glob("series-*") if path.is_dir()
        )
    by_dir = {row["series_dir"]: row for row in rows}
    for entry in payload.get("series", []):
        primary = entry.get("primary_output") or entry.get("mapping", {}).get(
            "primary_output"
        ) or {}
        series_dir = Path(str(primary.get("nifti", ""))).parent.name
        if series_dir in by_dir:
            by_dir[series_dir]["target_path"] = str(
                entry.get("mapping", {}).get("target_path", "") or ""
            )
            by_dir[series_dir]["action"] = str(
                entry.get("mapping", {}).get("action", "") or ""
            )
    result = {
        "series": rows,
        "summary": summarize_timeline(rows),
        "index_source": index_source,
        "index_errors": index_errors,
    }
    if persist:
        atomic_write_json(job_dir / "identity_timeline.json", result, mode=0o600)
    return result


def timeline_for_case(project: Any, case: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve pending, archived, and inbox DICOMs in that order."""

    job_dir = Path(str(case.get("job_dir", "")))
    if str(case.get("job_dir") or "") and (job_dir / "dicoms").exists():
        payload = {}
        try:
            import json

            payload = json.load(open(job_dir / "series.json", "r", encoding="utf-8"))
        except Exception:
            payload = {}
        return timeline_for_job(job_dir, payload, project=project)
    archive = (
        Path(project.archive_dir)
        / str(case.get("subject"))
        / str(case.get("session"))
        / str(case.get("job_id"))
        / "dicoms"
    )
    if case.get("job_id") and archive.exists():
        index_errors = 0
        try:
            rows = _indexed_rows(project, archive, layout="series_dirs")
            source = "sqlite"
            from .metadata_index import source_error_count

            index_errors = source_error_count(project, archive)
        except Exception:
            rows = timeline_for_series(
                path for path in archive.glob("series-*") if path.is_dir()
            )
            source = "legacy"
        return {
            "series": rows,
            "summary": summarize_timeline(rows),
            "index_source": source,
            "index_errors": index_errors,
        }
    return timeline_for_inbox(project, str(case.get("subject")), str(case.get("session")))


def timeline_for_inbox(project: Any, subject: str, session: str) -> Dict[str, Any]:
    session_dir = Path(project.dicom_dir) / subject / session
    index_errors = 0
    if session_dir.exists():
        try:
            rows = _indexed_rows(project, session_dir, layout="first_level")
            source = "sqlite"
            from .metadata_index import source_error_count

            index_errors = source_error_count(project, session_dir)
        except Exception:
            rows = timeline_for_series(
                path for path in session_dir.glob("*") if path.is_dir()
            )
            source = "legacy"
    else:
        rows = []
        source = "legacy"
    return {
        "series": rows,
        "summary": summarize_timeline(rows),
        "index_source": source,
        "index_errors": index_errors,
    }
