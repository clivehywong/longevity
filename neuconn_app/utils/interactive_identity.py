"""Brain-extracted interactive overlays for T1w identity verification."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

import nibabel as nib
import numpy as np


class InteractiveOverlayError(RuntimeError):
    pass


def _run(command: list[str], timeout_seconds: int) -> None:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise InteractiveOverlayError(
            f"Command timed out after {timeout_seconds}s: {Path(command[0]).name}"
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown command error")[-1500:]
        raise InteractiveOverlayError(detail)


def _deepbet_executable(configured: str) -> str | None:
    """Resolve DeepBet, treating an invalid explicit setting as a config error."""

    configured = str(configured or "").strip()
    resolved = shutil.which(configured or "deepbet-cli")
    if configured and not resolved:
        raise InteractiveOverlayError(f"Configured DeepBet executable is not available: {configured}")
    return resolved


def _elastix_apply(
    elastix_python: str,
    reference: Path,
    moving: Path,
    transform: Path,
    output: Path,
    interpolation: str,
    timeout_seconds: int,
) -> None:
    executable = shutil.which(str(elastix_python or "").strip())
    if not executable:
        raise InteractiveOverlayError(
            "The configured ITK-Elastix Python interpreter is not available."
        )
    script = Path(__file__).resolve().parents[1] / "scripts" / "elastix_rigid.py"
    _run(
        [
            executable,
            str(script),
            "apply",
            "--reference", str(reference),
            "--moving", str(moving),
            "--transform", str(transform),
            "--out", str(output),
            "--interpolation", interpolation,
        ],
        timeout_seconds,
    )


def _otsu_threshold(values: np.ndarray) -> float:
    """Return an outlier-bounded Otsu threshold without extra dependencies."""

    values = np.asarray(values, dtype=np.float64)
    values = values[np.isfinite(values) & (values > 0)]
    if values.size < 2 or np.ptp(values) == 0:
        return float("nan")
    low, high = np.percentile(values, [0.5, 99.5])
    if high <= low:
        return float("nan")
    histogram, edges = np.histogram(values, bins=256, range=(low, high))
    centers = (edges[:-1] + edges[1:]) / 2
    cumulative_count = np.cumsum(histogram)
    cumulative_mean = np.cumsum(histogram * centers)
    denominator = cumulative_count * (histogram.sum() - cumulative_count)
    between = np.zeros_like(denominator, dtype=np.float64)
    valid = denominator > 0
    between[valid] = (
        (cumulative_mean[-1] * cumulative_count[valid] - cumulative_mean[valid] * histogram.sum()) ** 2
        / denominator[valid]
    )
    return float(centers[int(np.argmax(between))])


def _full_head_upper(image_path: Path) -> float:
    data = np.asarray(nib.load(str(image_path)).dataobj, dtype=np.float32)
    values = data[np.isfinite(data) & (data > 0)]
    if not values.size:
        raise InteractiveOverlayError(f"No positive finite intensities in {image_path.name}.")
    return float(np.percentile(values, 99))


def derive_t1_windowing(
    reference_t1: Path,
    candidate_t1: Path,
    registered_brain: Path,
    registered_mask: Path,
) -> Dict[str, float | str]:
    """Derive balanced T1 display windows without fixed scanner-specific values.

    Both upper limits use the positive full-head 99th percentile, which preserves
    brightness context while excluding sparse high-intensity outliers. The overlay
    lower limit is the Otsu gray/white boundary estimated within the registered mask.
    """

    mask_image = nib.load(str(registered_mask))
    mask = np.asarray(mask_image.dataobj) > 0
    brain_data = np.asarray(nib.load(str(registered_brain)).dataobj, dtype=np.float32)
    values = brain_data[mask & np.isfinite(brain_data) & (brain_data > 0)]
    if not values.size:
        raise InteractiveOverlayError("No positive brain intensities for automatic windowing.")
    overlay_min = _otsu_threshold(values)
    overlay_max = _full_head_upper(Path(candidate_t1))
    if not np.isfinite(overlay_min) or overlay_min <= 0 or overlay_min >= overlay_max:
        overlay_min = float(np.percentile(values, 50))
    if not np.isfinite(overlay_min) or overlay_min <= 0 or overlay_min >= overlay_max:
        overlay_min = 0.2 * overlay_max
    return {
        "background_min": 0.0,
        "background_max": _full_head_upper(Path(reference_t1)),
        "overlay_min": float(overlay_min),
        "overlay_max": float(overlay_max),
        "method": "full-head positive-voxel p99 upper limits + within-mask Otsu overlay cutoff",
    }


def prepare_brain_overlay(
    reference_t1: Path,
    candidate_t1: Path,
    pair: Dict[str, Any],
    work_dir: Path,
    fsl_dir: str,
    deepbet_cli: str = "",
    elastix_python: str = "",
    timeout_seconds: int = 300,
) -> Dict[str, Any]:
    """Brain-extract the candidate and apply the existing rigid transform.

    The reference remains unmodified and is used as the grayscale background.
    The returned candidate is for visual inspection only; no identity score is
    recomputed from the brain-extracted image.
    """

    reference_t1 = Path(reference_t1)
    candidate_t1 = Path(candidate_t1)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    engine = str(pair.get("engine", "flirt") or "flirt").lower()
    if engine not in {"flirt", "elastix"}:
        raise InteractiveOverlayError(f"Unsupported registration engine: {engine}")
    fsl = Path(fsl_dir)
    bet = fsl / "bin" / "bet"
    flirt = fsl / "bin" / "flirt"
    deepbet = _deepbet_executable(deepbet_cli)
    if engine == "flirt" and not flirt.exists():
        raise InteractiveOverlayError("FSL FLIRT is not available.")
    if not deepbet and not bet.exists():
        raise InteractiveOverlayError(
            "Neither DeepBet nor FSL BET is available for brain extraction."
        )
    registered = str(pair.get("registered") or "")
    if not registered or not Path(registered).exists():
        raise InteractiveOverlayError("Run T1w registration before preparing the overlay.")
    transform = Path(
        str(pair.get("transform") or "")
        or registered.replace("_reg.nii.gz", ".mat")
    )
    if not transform.exists():
        raise InteractiveOverlayError("The registration transform is missing; register again.")

    extractor = "deepbet" if deepbet else "bet_neck"
    extraction_label = "DeepBet" if deepbet else "FSL BET -B (bias-field/neck cleanup)"
    candidate_brain = work_dir / "candidate_brain.nii.gz"
    candidate_mask = work_dir / "candidate_brain_mask.nii.gz"
    registered_unmasked = work_dir / f"candidate_brain_registered_unmasked_{engine}.nii.gz"
    registered_mask = work_dir / f"candidate_brain_mask_registered_{engine}.nii.gz"
    registered_brain = work_dir / f"candidate_brain_registered_{extractor}_{engine}.nii.gz"
    for derived in (
        candidate_brain,
        candidate_mask,
        registered_unmasked,
        registered_mask,
        registered_brain,
    ):
        derived.unlink(missing_ok=True)
    if deepbet:
        _run(
            [
                deepbet,
                "-i", str(candidate_t1),
                "-o", str(candidate_brain),
                "-m", str(candidate_mask),
                "--no_gpu",
                "--no-skip_broken",
            ],
            timeout_seconds,
        )
    else:
        _run(
            [
                str(bet),
                str(candidate_t1),
                str(candidate_brain),
                "-B",  # Fallback: bias-field and neck cleanup.
                "-m",
            ],
            timeout_seconds,
        )
    if not candidate_brain.exists() or not candidate_mask.exists():
        raise InteractiveOverlayError(
            f"{extraction_label} did not produce both the brain image and its mask."
        )
    if engine == "elastix":
        _elastix_apply(
            elastix_python,
            reference_t1,
            candidate_brain,
            transform,
            registered_unmasked,
            "linear",
            timeout_seconds,
        )
        _elastix_apply(
            elastix_python,
            reference_t1,
            candidate_mask,
            transform,
            registered_mask,
            "nearest",
            timeout_seconds,
        )
    else:
        _run(
            [
                str(flirt),
                "-in", str(candidate_brain),
                "-ref", str(reference_t1),
                "-init", str(transform),
                "-applyxfm",
                "-interp", "trilinear",
                "-out", str(registered_unmasked),
            ],
            timeout_seconds,
        )
        _run(
            [
                str(flirt),
                "-in", str(candidate_mask),
                "-ref", str(reference_t1),
                "-init", str(transform),
                "-applyxfm",
                "-interp", "nearestneighbour",
                "-out", str(registered_mask),
            ],
            timeout_seconds,
        )
    if not registered_unmasked.exists() or not registered_mask.exists():
        raise InteractiveOverlayError(
            f"{engine} did not produce both the registered brain image and its mask."
        )

    reference_shape = nib.load(str(reference_t1)).shape
    unmasked_image = nib.load(str(registered_unmasked))
    mask_image = nib.load(str(registered_mask))
    if reference_shape != unmasked_image.shape or reference_shape != mask_image.shape:
        raise InteractiveOverlayError(
            "The registered overlay/mask shape does not match the reference "
            f"{reference_shape}: {unmasked_image.shape} / {mask_image.shape}."
        )
    # Suppress interpolation bleed outside the anatomical mask. This changes only
    # the visual-review derivative, never the source images or the identity score.
    brain_data = np.asarray(unmasked_image.dataobj, dtype=np.float32)
    mask_data = np.asarray(mask_image.dataobj) > 0
    brain_data[~mask_data] = 0.0
    nib.save(
        nib.Nifti1Image(brain_data, unmasked_image.affine, unmasked_image.header),
        str(registered_brain),
    )
    nonzero = int(np.count_nonzero(brain_data))
    if nonzero == 0:
        raise InteractiveOverlayError("The registered brain overlay is empty.")
    windowing = derive_t1_windowing(
        reference_t1, candidate_t1, registered_brain, registered_mask
    )
    return {
        "status": "ready",
        "extractor": extractor,
        "registration_engine": engine,
        "registration_resolution": str(pair.get("registration_resolution", "")),
        "windowing": windowing,
        "reference": str(reference_t1),
        "candidate_brain": str(candidate_brain),
        "candidate_mask": str(candidate_mask),
        "registered_brain": str(registered_brain),
        "registered_mask": str(registered_mask),
        "transform": str(transform),
        "nonzero_voxels": nonzero,
        "method": (
            f"{extraction_label} + existing {engine} rigid transform; "
            "nearest-neighbour mask; visual review only"
        ),
    }
