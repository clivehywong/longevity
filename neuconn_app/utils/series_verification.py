"""Prepare image volumes and DICOM metadata for interactive identity review."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional

import nibabel as nib
import numpy as np


def _sidecar_path(nifti_path: Path) -> Path:
    name = nifti_path.name
    if name.endswith(".nii.gz"):
        name = name[: -len(".nii.gz")]
    return nifti_path.parent / f"{name}.json"


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _bval_path(nifti_path: Path) -> Path:
    return _sidecar_path(nifti_path).with_suffix(".bval")


def prepare_verification_volume(nifti_path: Path, work_dir: Path) -> Path:
    """Return a 3D verification image, using mean b0 for DWI or mean BOLD."""

    nifti_path = Path(nifti_path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    image = nib.load(str(nifti_path))
    if len(image.shape) <= 3:
        return nifti_path

    bval_path = _bval_path(nifti_path)
    indices = list(range(int(image.shape[3])))
    kind = "mean"
    if bval_path.exists():
        try:
            bvalues = np.loadtxt(str(bval_path), ndmin=1).ravel()
            b0 = [index for index, value in enumerate(bvalues) if float(value) <= 50.0]
            if b0:
                indices = b0
                kind = "mean-b0"
        except Exception:
            pass

    data = np.zeros(image.shape[:3], dtype=np.float32)
    for index in indices:
        data += np.asarray(
            image.slicer[:, :, :, index].dataobj, dtype=np.float32
        )
    data /= max(1, len(indices))
    output = work_dir / f"{nifti_path.name[: -len('.nii.gz')]}_{kind}.nii.gz"
    nib.save(nib.Nifti1Image(data, image.affine, image.header), str(output))
    return output


def _dicom_values(path: Path) -> Dict[str, str]:
    try:
        import pydicom

        ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
    except Exception:
        return {}
    return {
        "PatientName": str(getattr(ds, "PatientName", "") or ""),
        "PatientID": str(getattr(ds, "PatientID", "") or ""),
        "PatientBirthDate": str(getattr(ds, "PatientBirthDate", "") or ""),
        "StudyDate": str(getattr(ds, "StudyDate", "") or ""),
        "StudyInstanceUID": str(getattr(ds, "StudyInstanceUID", "") or ""),
        "SeriesNumber": str(getattr(ds, "SeriesNumber", "") or ""),
        "SeriesDescription": str(getattr(ds, "SeriesDescription", "") or ""),
    }


def metadata_for_job_series(job_dir: Path, entry: Dict[str, Any]) -> Dict[str, str]:
    """Read identifiers from the staged DICOMs for one pending-job series."""

    primary = entry.get("primary_output") or entry.get("mapping", {}).get(
        "primary_output"
    ) or {}
    series_dir = Path(job_dir) / "dicoms" / Path(
        str(primary.get("nifti", ""))
    ).parent.name
    first = next((path for path in sorted(series_dir.glob("*.dcm"))), None)
    values = _dicom_values(first) if first else {}
    if not values.get("PatientName") and entry.get("patient_name"):
        values["PatientName"] = str(entry["patient_name"])
    return values


def metadata_for_bids_series(
    project: Any, subject: str, session: str, nifti_path: Path
) -> Dict[str, str]:
    """Match a BIDS sidecar back to an available inbox DICOM series."""

    sidecar = _read_json(_sidecar_path(Path(nifti_path)))
    series_number = str(sidecar.get("SeriesNumber", "") or "")
    description = str(sidecar.get("SeriesDescription", "") or "")
    session_dir = Path(project.dicom_dir) / subject / session
    for series_dir in sorted(path for path in session_dir.glob("*") if path.is_dir()):
        first = next((path for path in sorted(series_dir.rglob("*")) if path.is_file()), None)
        if not first:
            continue
        values = _dicom_values(first)
        if series_number and values.get("SeriesNumber") == series_number:
            return values
        if not series_number and description and values.get("SeriesDescription") == description:
            return values
    return {
        "SeriesNumber": series_number,
        "SeriesDescription": description,
    }


def verification_work_dir(project: Any, first: Path, second: Path) -> Path:
    digest = hashlib.sha256(
        f"{first.resolve()}\0{second.resolve()}".encode("utf-8")
    ).hexdigest()[:16]
    return Path(project.root) / ".neuconn" / "identity_checks" / digest
