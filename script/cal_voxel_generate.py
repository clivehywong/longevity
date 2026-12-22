#!/usr/bin/env python3
"""CAL-VOXEL synthetic dataset generator.

Builds one deterministic synthetic dataset per seed on the declared bounded
subvolume of the project dilated 2 mm MNI mask, exactly as preregistered in
:mod:`cal_voxel_design`.

**Synthetic only.**  No real subject data, no real map, no real derivatives.
Every map written by this module is a simulation and carries no calibration
status of any kind; the harness stamps ``NOT CALIBRATED`` on every output.

The draw order is declared and fixed, so a dataset is a pure function of its
seed and does not depend on the estimator that will consume it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter

import cal_voxel_design as design

__all__ = ["DatasetPaths", "generate_dataset", "smooth_component"]


@dataclass(frozen=True)
class DatasetPaths:
    """Everything the shipped CLI needs to run one estimator on one dataset."""

    seed: int
    directory: str
    manifest: str
    participants: str
    maps: tuple[str, ...]
    effect: bool
    n_subjects: int
    n_rows_manifest: int
    single_wave_subjects: tuple[str, ...]
    missing_age_subjects: tuple[str, ...]
    nonfinite_voxels: tuple[tuple[int, int, int], ...]
    constant_voxels: tuple[tuple[int, int, int], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "directory": self.directory,
            "manifest": self.manifest,
            "participants": self.participants,
            "n_maps": len(self.maps),
            "effect": self.effect,
            "n_subjects": self.n_subjects,
            "n_manifest_rows": self.n_rows_manifest,
            "single_wave_subjects": list(self.single_wave_subjects),
            "missing_age_subjects": list(self.missing_age_subjects),
            "nonfinite_voxels": [list(v) for v in self.nonfinite_voxels],
            "constant_voxels": [list(v) for v in self.constant_voxels],
        }


def _sigma_voxels(fwhm_mm: float) -> float:
    """Gaussian sigma in voxels for a declared FWHM in millimetres."""
    sigma_mm = float(fwhm_mm) / (2.0 * np.sqrt(2.0 * np.log(2.0)))
    return sigma_mm / design.VOXEL_SIZE_MM


def smooth_component(
    rng: np.random.Generator,
    *,
    fwhm_mm: float,
    size: int = design.BOX_SIZE,
    pad: int = design.GENERATOR_PAD_VOXELS,
) -> np.ndarray:
    """One standardised smooth field on the cropped grid.

    Generated on a padded grid, Gaussian-smoothed, cropped back and
    standardised to unit standard deviation over the cropped grid.
    """
    padded = size + 2 * pad
    white = rng.standard_normal((padded, padded, padded))
    smooth = gaussian_filter(white, sigma=_sigma_voxels(fwhm_mm), mode="wrap")
    cropped = smooth[pad : pad + size, pad : pad + size, pad : pad + size]
    centre = cropped - float(cropped.mean())
    sd = float(centre.std())
    if not np.isfinite(sd) or sd <= 0.0:
        raise RuntimeError("degenerate smooth component")
    return centre / sd


def _blob(size: int = design.BOX_SIZE) -> np.ndarray:
    """The planted isotropic Gaussian blob, in map units."""
    grid = np.indices((size, size, size), dtype=np.float64)
    centre = np.array(design.BLOB_CENTRE_VOXEL, dtype=np.float64).reshape(3, 1, 1, 1)
    squared = ((grid - centre) ** 2).sum(axis=0)
    return design.BLOB_AMPLITUDE * np.exp(
        -squared / (2.0 * design.BLOB_SIGMA_VOXELS**2)
    )


def _age_pattern() -> np.ndarray:
    """The fixed spatial pattern of the age effect (never seed dependent)."""
    rng = np.random.default_rng(design.AGE_PATTERN_SEED)
    return smooth_component(rng, fwhm_mm=design.SESSION_FWHM_MM)


def _select_voxels(
    rng: np.random.Generator,
    mask: np.ndarray,
    count: int,
    *,
    exclude: set[tuple[int, int, int]],
    min_distance_from_blob: float,
) -> list[tuple[int, int, int]]:
    """Draw ``count`` in-mask voxels away from the planted blob centre."""
    candidates = [
        tuple(int(value) for value in voxel)
        for voxel in np.argwhere(mask)
        if tuple(int(value) for value in voxel) not in exclude
        and float(
            np.linalg.norm(
                np.array(voxel, dtype=np.float64)
                - np.array(design.BLOB_CENTRE_VOXEL, dtype=np.float64)
            )
        )
        >= min_distance_from_blob
    ]
    if len(candidates) < count:
        raise RuntimeError("not enough in-mask voxels for the declared missingness")
    order = rng.permutation(len(candidates))[:count]
    return [candidates[int(index)] for index in order]


def generate_dataset(
    seed: int,
    *,
    mask: np.ndarray,
    affine: np.ndarray,
    out_dir: str | Path,
    effect: bool,
) -> DatasetPaths:
    """Write one deterministic synthetic dataset and return its paths.

    ``mask`` is the cropped boolean analysis mask and ``affine`` the cropped
    grid affine; both come from the declared geometry.
    """
    directory = Path(out_dir)
    maps_dir = directory / "maps"
    maps_dir.mkdir(parents=True, exist_ok=True)

    mask = np.asarray(mask, dtype=bool)
    if mask.shape != (design.BOX_SIZE,) * 3:
        raise ValueError(f"unexpected cropped mask shape {mask.shape}")

    rng = np.random.default_rng(int(seed))
    age_pattern = _age_pattern()
    blob = _blob() if effect else None

    # -- cohort ---------------------------------------------------------
    subjects = [f"subsim-{index:03d}" for index in range(1, design.N_SUBJECTS + 1)]
    groups = [design.GROUPS[0]] * design.N_PER_GROUP + [design.GROUPS[1]] * (
        design.N_SUBJECTS - design.N_PER_GROUP
    )
    ages = np.round(
        rng.normal(design.AGE_MEAN, design.AGE_SD, size=design.N_SUBJECTS), 1
    )

    single_wave_index = sorted(
        int(value)
        for value in rng.choice(
            design.N_SUBJECTS, size=design.N_SINGLE_WAVE_SUBJECTS, replace=False
        )
    )
    remaining = [index for index in range(design.N_SUBJECTS) if index not in single_wave_index]
    missing_age_index = sorted(
        int(value)
        for value in rng.choice(
            remaining, size=design.N_MISSING_AGE_SUBJECTS, replace=False
        )
    )
    single_wave_subjects = tuple(subjects[index] for index in single_wave_index)
    missing_age_subjects = tuple(subjects[index] for index in missing_age_index)

    age_z = (ages - design.AGE_MEAN) / design.AGE_SD

    # -- compile-time baseline scalar ------------------------------------
    # The ANCOVA model declares a baseline covariate whose *per-voxel* column
    # the engine rebuilds from the baseline map; the compiler additionally
    # requires a scalar column of that name to exist in the analysis table as a
    # cohort pre-check.  It is drawn from a **separate** declared stream so the
    # map draw order above is untouched.
    baseline_rng = np.random.default_rng([int(seed), design.BASELINE_SCORE_STREAM_TAG])
    baseline_scores = np.round(
        baseline_rng.normal(
            design.BASELINE_SCORE_MEAN, design.BASELINE_SCORE_SD, size=design.N_SUBJECTS
        ),
        1,
    )

    # -- voxel-level missingness ---------------------------------------
    chosen: set[tuple[int, int, int]] = set()
    nonfinite_voxels = _select_voxels(
        rng,
        mask,
        design.N_NONFINITE_VOXELS,
        exclude=chosen,
        min_distance_from_blob=4.0,
    )
    chosen.update(nonfinite_voxels)
    constant_voxels = _select_voxels(
        rng,
        mask,
        design.N_CONSTANT_VOXELS,
        exclude=chosen,
        min_distance_from_blob=4.0,
    )
    chosen.update(constant_voxels)

    complete_subjects = [
        index for index in range(design.N_SUBJECTS) if index not in single_wave_index
    ]
    nonfinite_plan: dict[tuple[int, int, int], tuple[int, int]] = {}
    for voxel in nonfinite_voxels:
        subject_index = int(
            complete_subjects[int(rng.integers(len(complete_subjects)))]
        )
        session_index = int(rng.integers(len(design.SESSIONS)))
        nonfinite_plan[voxel] = (subject_index, session_index)

    # -- maps -----------------------------------------------------------
    rows: list[dict[str, Any]] = []
    written: list[str] = []
    for subject_index, subject in enumerate(subjects):
        subject_field = smooth_component(rng, fwhm_mm=design.SUBJECT_FWHM_MM)
        for session_index, session in enumerate(design.SESSIONS):
            if subject_index in single_wave_index and session_index == 1:
                continue
            session_field = smooth_component(rng, fwhm_mm=design.SESSION_FWHM_MM)
            white = rng.standard_normal(mask.shape)
            data = (
                design.SUBJECT_SD * subject_field
                + design.SESSION_SD * session_field
                + design.WHITE_SD * white
                + design.AGE_EFFECT_PER_SD * float(age_z[subject_index]) * age_pattern
            )
            if blob is not None and groups[subject_index] == "Walking" and session_index == 1:
                data = data + blob
            for voxel in constant_voxels:
                data[voxel] = 0.0
            for voxel, (target_subject, target_session) in nonfinite_plan.items():
                if target_subject == subject_index and target_session == session_index:
                    data[voxel] = np.nan
            map_id = f"{subject}_{session}"
            path = maps_dir / f"{map_id}.nii.gz"
            nib.save(
                nib.Nifti1Image(data.astype(np.float32), np.asarray(affine, dtype=np.float64)),
                str(path),
            )
            written.append(str(path))
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": map_id,
                    "path": str(path),
                }
            )

    manifest = directory / "map_manifest.tsv"
    pd.DataFrame(rows).to_csv(manifest, sep="\t", index=False)

    participant_rows = []
    for subject_index, subject in enumerate(subjects):
        age_value = (
            float("nan") if subject_index in missing_age_index else float(ages[subject_index])
        )
        participant_rows.append(
            {
                "participant_id": subject,
                "group": groups[subject_index],
                "age": age_value,
                "baseline_score": float(baseline_scores[subject_index]),
            }
        )
    participants = directory / "participants.tsv"
    pd.DataFrame(participant_rows).to_csv(participants, sep="\t", index=False)

    summary = {
        "seed": int(seed),
        "effect": bool(effect),
        "n_subjects": design.N_SUBJECTS,
        "n_maps": len(written),
        "single_wave_subjects": list(single_wave_subjects),
        "missing_age_subjects": list(missing_age_subjects),
        "nonfinite_voxels": [list(v) for v in nonfinite_voxels],
        "constant_voxels": [list(v) for v in constant_voxels],
        "synthetic": True,
        "calibration_status": "NOT CALIBRATED",
    }
    (directory / "dataset.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    return DatasetPaths(
        seed=int(seed),
        directory=str(directory),
        manifest=str(manifest),
        participants=str(participants),
        maps=tuple(written),
        effect=bool(effect),
        n_subjects=design.N_SUBJECTS,
        n_rows_manifest=len(rows),
        single_wave_subjects=single_wave_subjects,
        missing_age_subjects=missing_age_subjects,
        nonfinite_voxels=tuple(nonfinite_voxels),
        constant_voxels=tuple(constant_voxels),
    )
