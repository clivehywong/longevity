"""DICOM discovery, safe extraction, series grouping, and dcm2niix conversion."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import nibabel as nib
import numpy as np

from .identity_history import hash_birth_date, hash_patient_name


DICOM_MAGIC_OFFSET = 128
DICOM_MAGIC = b"DICM"
DEFAULT_MAX_ENTRIES = 20_000
DEFAULT_MAX_UNCOMPRESSED_GB = 12.0


class IngestError(RuntimeError):
    """User-facing ingest failure."""


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_dicom_file(path: Path) -> bool:
    """Return True if *path* looks like a DICOM Part 10 file."""

    path = Path(path)
    if not path.is_file():
        return False
    if path.suffix.lower() in {".dcm", ".ima", ".dicom"}:
        return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(DICOM_MAGIC_OFFSET + 4)
        return len(head) >= DICOM_MAGIC_OFFSET + 4 and head[
            DICOM_MAGIC_OFFSET : DICOM_MAGIC_OFFSET + 4
        ] == DICOM_MAGIC
    except OSError:
        return False


def find_dicom_files(root: Path) -> List[Path]:
    root = Path(root)
    if not root.exists():
        return []
    files: List[Path] = []
    for path in root.rglob("*"):
        if path.is_file() and not path.name.startswith(".") and is_dicom_file(path):
            files.append(path)
    return sorted(files)


def safe_extract_zip(
    zip_path: Path,
    destination: Path,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_uncompressed_gb: float = DEFAULT_MAX_UNCOMPRESSED_GB,
) -> int:
    """Extract a ZIP with traversal, symlink, and zip-bomb protections.

    Returns the number of extracted files.
    """

    zip_path = Path(zip_path)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    max_bytes = int(max_uncompressed_gb * 1024**3)
    total = 0
    count = 0

    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise IngestError(
                f"ZIP has {len(infos)} entries; limit is {max_entries}."
            )
        for info in infos:
            name = info.filename
            if not name or name.endswith("/"):
                continue
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise IngestError(f"Unsafe absolute path in ZIP: {name}")
            parts = Path(name).parts
            if any(part in ("..", "") for part in parts):
                raise IngestError(f"Unsafe path in ZIP: {name}")
            # Unix symlinks are encoded in the external attributes.
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise IngestError(f"Symlink entry not allowed in ZIP: {name}")
            total += int(info.file_size)
            if total > max_bytes:
                raise IngestError(
                    f"ZIP expands beyond the {max_uncompressed_gb:g} GB limit."
                )
            target = destination.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as handle:
                shutil.copyfileobj(source, handle, length=1024 * 1024)
            count += 1
    return count


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def _read_header(path: Path):
    import pydicom

    return pydicom.dcmread(str(path), stop_before_pixels=True, force=True)


def _identity_hash(headers: Dict[str, Any]) -> str:
    """Hash stable patient identifiers; raw values are never stored in job data.

    PatientID + birth date are the stable identity key. PatientName is
    deliberately excluded because transliteration/spelling can differ between
    otherwise identical sessions (e.g. LIANG vs KIANG for the same person).
    """

    patient_id = str(headers.get("PatientID") or "").strip()
    birth_date = str(headers.get("PatientBirthDate") or "").strip()
    name = str(headers.get("PatientName") or "").strip()
    if patient_id and birth_date:
        key = f"{patient_id}\x1f{birth_date}"
    elif patient_id:
        key = patient_id
    elif name and birth_date:
        key = f"{name}\x1f{birth_date}"
    else:
        key = name
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _header_value(ds: Any, name: str, default: Any = None) -> Any:
    try:
        value = getattr(ds, name, default)
    except Exception:
        return default
    if value is None:
        return default
    return value


def group_dicom_series(paths: Iterable[Path]) -> List[Dict[str, Any]]:
    """Group DICOM files into series using header metadata.

    Grouping deliberately does not use directory names, which may contain
    patient names or inconsistent scanner labels.
    """

    groups: Dict[str, Dict[str, Any]] = {}
    for path in paths:
        try:
            ds = _read_header(path)
        except Exception:
            continue
        uid = str(_header_value(ds, "SeriesInstanceUID", "") or "")
        number = _header_value(ds, "SeriesNumber")
        description = str(_header_value(ds, "SeriesDescription", "") or "")
        protocol = str(_header_value(ds, "ProtocolName", "") or "")
        study_uid = str(_header_value(ds, "StudyInstanceUID", "") or "")
        if not uid:
            uid = "|".join(
                [
                    study_uid,
                    str(number),
                    description,
                    protocol,
                ]
            )
        if not uid.strip("|"):
            uid = f"unknown-{hashlib.sha1(str(path).encode()).hexdigest()[:12]}"

        group = groups.setdefault(
            uid,
            {
                "series_uid": uid,
                "study_uid": study_uid,
                "series_number": int(number) if str(number).isdigit() else None,
                "description": description,
                "protocol": protocol,
                "modality": str(_header_value(ds, "Modality", "") or ""),
                "image_type": _as_list(_header_value(ds, "ImageType", [])),
                "files": [],
                "dicom_count": 0,
                "identity_hash": _identity_hash(
                    {
                        "PatientID": _header_value(ds, "PatientID"),
                        "PatientName": _header_value(ds, "PatientName"),
                        "PatientBirthDate": _header_value(ds, "PatientBirthDate"),
                    }
                ),
                "patient_id": str(_header_value(ds, "PatientID", "") or ""),
                "patient_name": str(_header_value(ds, "PatientName", "") or ""),
                "patient_name_hash": hash_patient_name(
                    _header_value(ds, "PatientName", "")
                ),
                "birth_date_hash": hash_birth_date(
                    _header_value(ds, "PatientBirthDate", "")
                ),
                "identity_hash_version": 2,
                "instance_numbers": [],
            },
        )
        group["files"].append(path)
        group["dicom_count"] += 1
        instance_number = _header_value(ds, "InstanceNumber")
        if instance_number is not None:
            try:
                group["instance_numbers"].append(int(instance_number))
            except (TypeError, ValueError):
                pass

    series = list(groups.values())
    series.sort(
        key=lambda item: (
            item["series_number"] is None,
            item["series_number"] or 0,
            item["description"],
        )
    )
    return series


def _safe_series_dirname(index: int) -> str:
    return f"series-{index:03d}"


def stage_series_files(
    series: Dict[str, Any],
    destination: Path,
    private_map: Dict[str, str],
) -> Path:
    """Copy a series into an opaque directory, preserving only content hashes."""

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for source in series["files"]:
        digest = _sha256_file(Path(source))
        target = destination / f"{digest}.dcm"
        if not target.exists():
            try:
                os.link(source, target)
            except OSError:
                shutil.copy2(source, target)
        private_map[digest] = str(source)
        series.setdefault("source_hashes", []).append(digest)
    return destination


def run_dcm2niix(
    series_dir: Path,
    output_dir: Path,
    executable: str,
    timeout_seconds: int = 900,
) -> Dict[str, Any]:
    """Run dcm2niix for one series and return command metadata."""

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if not executable:
        raise IngestError("dcm2niix path is not configured.")
    if not Path(executable).exists() and shutil.which(executable) is None:
        raise IngestError(f"dcm2niix not found: {executable}")

    command = [
        str(executable),
        "-b", "y",
        "-z", "y",
        "-ba", "y",
        "-f", "%s_%d",
        "-o", str(output_dir),
        str(series_dir),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise IngestError(
            f"dcm2niix timed out after {timeout_seconds}s for series {series_dir.name}"
        ) from exc
    if result.returncode != 0:
        raise IngestError(
            "dcm2niix failed for series "
            f"{series_dir.name}: {result.stderr.strip() or result.stdout.strip()}"
        )
    return {
        "command": command,
        "returncode": result.returncode,
        "stdout": result.stdout[-4000:],
        "stderr": result.stderr[-4000:],
    }


def collect_dcm2niix_outputs(output_dir: Path) -> List[Dict[str, Any]]:
    """Collect NIfTI/JSON/bval/bvec outputs grouped by base filename."""

    output_dir = Path(output_dir)
    outputs: List[Dict[str, Any]] = []
    for nifti in sorted(output_dir.glob("*.nii.gz")):
        stem = nifti.name[: -len(".nii.gz")]
        sidecar = output_dir / f"{stem}.json"
        outputs.append(
            {
                "nifti": str(nifti),
                "json": str(sidecar) if sidecar.exists() else "",
                "bval": str(output_dir / f"{stem}.bval")
                if (output_dir / f"{stem}.bval").exists()
                else "",
                "bvec": str(output_dir / f"{stem}.bvec")
                if (output_dir / f"{stem}.bvec").exists()
                else "",
                "stem": stem,
            }
        )
    return outputs


def nifti_info(path: Path) -> Dict[str, Any]:
    try:
        image = nib.load(str(path))
        shape = tuple(int(v) for v in image.shape)
        zooms = tuple(float(v) for v in image.header.get_zooms()[:3])
        return {
            "shape": shape,
            "zooms": zooms,
            "volumes": int(shape[3]) if len(shape) == 4 else 1,
            "dtype": str(image.get_data_dtype()),
        }
    except Exception as exc:
        return {"error": str(exc), "shape": (), "zooms": (), "volumes": 0}


def read_sidecar(path: Path) -> Dict[str, Any]:
    if not path or not Path(path).exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}


def _canonical_montage_inputs(image: nib.Nifti1Image):
    """Return RAS-canonical image, world-space center, and display limits."""

    canonical = nib.as_closest_canonical(image)
    data = np.asarray(canonical.dataobj, dtype=np.float32)
    center_voxel = np.array([(size - 1) / 2 for size in canonical.shape[:3]])
    cut_coords = nib.affines.apply_affine(canonical.affine, center_voxel)
    vmin, vmax = np.percentile(data, [2, 98]) if data.size else (0, 1)
    if vmax <= vmin:
        vmax = vmin + 1
    return canonical, cut_coords, float(vmin), float(vmax)


def montage_png(nifti_path: Path, output_png: Path, max_volumes: int = 8) -> Optional[Path]:
    """Write an affine-aware 3-plane PNG preview, or return None on failure."""

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None

    try:
        image = nib.load(str(nifti_path))
        shape = image.shape
        if len(shape) == 4:
            n_vols = int(shape[3])
            indices = sorted(
                set(
                    max(0, min(n_vols - 1, int(round(i * (n_vols - 1) / max(1, max_volumes - 1)))))
                    for i in range(max_volumes)
                )
            )
            volumes = [np.asarray(image.dataobj[..., idx], dtype=np.float32) for idx in indices]
            data = np.mean(np.stack(volumes, axis=0), axis=0)
        else:
            data = np.asarray(image.dataobj, dtype=np.float32)
        if data.ndim != 3:
            return None
        # Nilearn respects the NIfTI affine and canonical RAS orientation. Never
        # use an arbitrary transpose/rot90 here: the scanner axes are not fixed.
        from nilearn import plotting

        # plot_img accepts only a 3D image. Preserve the original affine while
        # using the already-computed 4D mean preview data.
        display_image = nib.Nifti1Image(data, image.affine, image.header)
        canonical, cut_coords, vmin, vmax = _canonical_montage_inputs(display_image)
        fig = plt.figure(figsize=(9, 3))
        display = plotting.plot_img(
            canonical,
            display_mode="ortho",
            cut_coords=cut_coords,
            figure=fig,
            annotate=True,
            draw_cross=False,
            black_bg=True,
            colorbar=False,
            radiological=True,
            vmin=vmin,
            vmax=vmax,
            cmap="gray",
        )
        output_png = Path(output_png)
        output_png.parent.mkdir(parents=True, exist_ok=True)
        display.savefig(output_png)
        display.close()
        return output_png
    except Exception:
        return None


def write_preview_volume(nifti_path: Path, output_path: Path) -> Optional[Path]:
    """Write a 3D preview volume for Papaya (first/mean volume for 4D)."""

    try:
        image = nib.load(str(nifti_path))
        if len(image.shape) == 3:
            data = np.asarray(image.dataobj, dtype=np.float32)
        else:
            n_vols = int(image.shape[3])
            indices = sorted(
                set(max(0, min(n_vols - 1, int(round(i * (n_vols - 1) / 7)))) for i in range(8))
            )
            data = np.mean(
                np.stack([np.asarray(image.dataobj[..., idx], dtype=np.float32) for idx in indices]),
                axis=0,
            )
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        preview = nib.Nifti1Image(data, image.affine, image.header)
        nib.save(preview, str(output_path))
        return output_path
    except Exception:
        return None


def archive_raw_source(job_dir: Path, destination: Path) -> Path:
    """Move raw DICOMs into the project archive without overwriting."""

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    source = Path(job_dir) / "dicoms"
    if source.exists():
        target = destination / "dicoms"
        if target.exists():
            raise IngestError(f"Archive target already exists: {target}")
        shutil.move(str(source), str(target))
    return destination
