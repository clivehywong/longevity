#!/usr/bin/env python3
"""CAL-VOXEL preregistered design: geometry, generator, cohort and criteria.

This module is the **single source** for everything the calibration study
fixes in advance.  The preregistration artefact
(``docs/developer/cal-voxel-preregistration.json``) is generated from the
constants below, and the harness executes **only** what is declared here, so
the preregistered design and the executed design cannot drift.

Nothing in this module touches real subject data, real maps, the real
derivatives tree, an active configuration, an atlas pack, the HPC or any
credential.  It defines a **synthetic** data-generating model and the fixed
acceptance criteria; it never relaxes a criterion and never enables a real
cohort run.

Scope statement repeated here because it must travel with the code:

* every output of this study is ``NOT CALIBRATED`` / exploratory;
* no real-cohort inference is enabled, now or afterwards, by anything here;
* the geometry is a **bounded subvolume** of the project dilated 2 mm MNI
  mask -- explicitly **not** a whole-brain calibration;
* the smoothness regime is synthetic and declared; **no claim is made that it
  represents the real cohort's residual smoothness**.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

__all__ = [
    "STUDY_ID",
    "REPO_HEAD",
    "MASK_BASENAME",
    "MASK_PROVENANCE",
    "BOX_SIZE",
    "BOX_FILL_MIN",
    "BOX_FILL_MAX",
    "BOX_RULE",
    "BLOB_CENTRE_VOXEL",
    "BLOB_SIGMA_VOXELS",
    "BLOB_AMPLITUDE",
    "VOXEL_SIZE_MM",
    "N_SUBJECTS",
    "N_PER_GROUP",
    "SESSIONS",
    "GROUPS",
    "REFERENCE_GROUP",
    "AGE_MEAN",
    "AGE_SD",
    "BASELINE_SCORE_MEAN",
    "BASELINE_SCORE_SD",
    "BASELINE_SCORE_STREAM_TAG",
    "N_SINGLE_WAVE_SUBJECTS",
    "N_MISSING_AGE_SUBJECTS",
    "N_NONFINITE_VOXELS",
    "N_CONSTANT_VOXELS",
    "SUBJECT_SD",
    "SUBJECT_FWHM_MM",
    "SESSION_SD",
    "SESSION_FWHM_MM",
    "WHITE_SD",
    "AGE_PATTERN_SEED",
    "AGE_EFFECT_PER_SD",
    "GENERATOR_PAD_VOXELS",
    "NULL_SEED_FIRST",
    "NULL_SEED_COUNT",
    "EFFECT_SEED",
    "SUPPLEMENTARY_EFFECT_SEEDS",
    "PILOT_SEEDS",
    "HISTORICAL_SEED_RANGES",
    "CRITERIA",
    "ESTIMATORS",
    "ESTIMATOR_SPECS",
    "PREREGISTRATION_RELATIVE_PATH",
    "PREREGISTRATION_HASH_RELATIVE_PATH",
    "null_seeds",
    "seed_list_sha256",
    "cropped_affine",
    "select_box",
    "build_preregistration",
    "preregistration_sha256",
]


# ---------------------------------------------------------------------------
# Study identity
# ---------------------------------------------------------------------------

STUDY_ID = "CAL-VOXEL-2026-12-22"

#: The exact published HEAD this study is built on.
REPO_HEAD = "9f3ee5cd850712440c4193ed15a44b1a6ccff388"

PREREGISTRATION_RELATIVE_PATH = "docs/developer/cal-voxel-preregistration.json"
PREREGISTRATION_HASH_RELATIVE_PATH = (
    "docs/developer/cal-voxel-preregistration.sha256"
)


# ---------------------------------------------------------------------------
# Geometry -- a bounded subvolume of the project dilated 2 mm MNI mask
# ---------------------------------------------------------------------------

MASK_BASENAME = "MNI152_T1_2mm_brain_mask_dil.nii.gz"
MASK_PROVENANCE = "project_dilated_mni"
VOXEL_SIZE_MM = 2.0

#: Cubic bounding box, in voxels of the dilated-mask grid.
BOX_SIZE = 18

#: The box is selected by a **declared deterministic rule**, never by hand and
#: never by looking at any result: among all ``BOX_SIZE**3`` boxes whose
#: in-mask fraction lies in ``[BOX_FILL_MIN, BOX_FILL_MAX]``, take the one
#: whose centre is closest (Euclidean, in voxels) to the centroid of the whole
#: dilated mask.
BOX_FILL_MIN = 0.90
BOX_FILL_MAX = 0.98
BOX_RULE = (
    "among all BOX_SIZE**3 voxel boxes of the project dilated 2 mm MNI mask "
    "whose in-mask fraction lies in [BOX_FILL_MIN, BOX_FILL_MAX], take the box "
    "whose centre is closest (Euclidean distance in voxels) to the centroid of "
    "the whole dilated mask; ties are broken by the lowest (i0, j0, k0)"
)

#: Planted-effect centre, in **cropped-grid voxel coordinates**.
BLOB_CENTRE_VOXEL = (9, 9, 9)
#: Planted-effect spatial sigma, in voxels.  Unchanged from the Stage 4 pilot.
BLOB_SIGMA_VOXELS = 2.0
#: Planted-effect amplitude, in map units.  Unchanged from the Stage 4 pilot.
BLOB_AMPLITUDE = 3.0


# ---------------------------------------------------------------------------
# Cohort and missingness (synthetic, real-cohort-like in shape)
# ---------------------------------------------------------------------------

N_SUBJECTS = 40
N_PER_GROUP = 20
GROUPS = ("Control", "Walking")
REFERENCE_GROUP = "Control"
SESSIONS = ("ses-01", "ses-02")

AGE_MEAN = 70.0
AGE_SD = 6.0

#: The compile-time baseline scalar the ANCOVA spec declares.  The engine
#: rebuilds the *per-voxel* baseline column from the baseline map; this scalar
#: exists only because the compiler requires a column of that name to be
#: present in the analysis table as a cohort pre-check.  It is drawn from a
#: **separate** declared stream so the map draw order is untouched.
BASELINE_SCORE_MEAN = 100.0
BASELINE_SCORE_SD = 15.0
BASELINE_SCORE_STREAM_TAG = 20261222

#: Subjects contributing only ``ses-01`` (single wave).  They are excluded by
#: the collapsed (``delta``) models and retained by the long-format session
#: models -- exactly the imbalance a real longitudinal cohort produces.
N_SINGLE_WAVE_SUBJECTS = 3
#: Subjects with a missing ``age`` value -> complete-case exclusion for the
#: models that use ``age``; retained by ``pooled_delta_t``, which does not.
N_MISSING_AGE_SUBJECTS = 2

#: Voxel-level missingness, counted in in-mask voxels of the cropped grid.
N_NONFINITE_VOXELS = 6
N_CONSTANT_VOXELS = 6


# ---------------------------------------------------------------------------
# Data-generating model
# ---------------------------------------------------------------------------
#
# y[i, s](v) = SUBJECT_SD    * u_i(v)          # subject component, smooth
#            + SESSION_SD    * v_{i,s}(v)      # session residual, smooth
#            + WHITE_SD      * w_{i,s}(v)      # white noise
#            + AGE_EFFECT_PER_SD * age_z_i * a(v)   # covariate structure
#            + effect(v)     # planted effect, effect runs only
#
# Every smooth component is generated on a grid padded by
# ``GENERATOR_PAD_VOXELS`` on each side, Gaussian-smoothed, cropped back and
# then standardised to unit standard deviation over the cropped grid before it
# is scaled, so the declared component standard deviations are exact.
#
# The *residual* smoothness the pipeline estimates is therefore a property of
# the fitted model's residuals (the session + white components survive the
# subject-mean removal a group model performs), not a smoothness imposed on
# the raw maps.  It is synthetic and declared; no claim is made that it
# represents the real cohort's residual smoothness.

SUBJECT_SD = 0.9
SUBJECT_FWHM_MM = 8.0
SESSION_SD = 1.2
SESSION_FWHM_MM = 6.0
WHITE_SD = 0.7
GENERATOR_PAD_VOXELS = 6

#: A fixed spatial pattern for the age effect, generated once from this
#: dedicated seed (never from a study seed) so the covariate structure is
#: identical across every run of the study.
AGE_PATTERN_SEED = 18999
AGE_EFFECT_PER_SD = 0.15


# ---------------------------------------------------------------------------
# Seeds -- all fresh, none reused from any earlier stage
# ---------------------------------------------------------------------------

NULL_SEED_FIRST = 20000
NULL_SEED_COUNT = 200

#: The single pre-registered planted-effect seed.  The C4 verdict rests on
#: this run alone, exactly as in Stage 4.
EFFECT_SEED = 21000

#: Supplementary planted-effect runs.  Reported as context only; they are
#: **not** pre-registered evidence and never change a verdict.
SUPPLEMENTARY_EFFECT_SEEDS = (21100, 21101, 21102, 21103, 21104)

#: Pilot seeds used only to exercise the generator / residual-smoothness
#: diagnostics before the study runs.  They are disjoint from every study seed
#: and never contribute evidence.
PILOT_SEEDS = tuple(range(19000, 19010))

#: Seed ranges used by earlier stages; the study seeds must not overlap them.
HISTORICAL_SEED_RANGES = (
    ("stage3_ancova_null", 1000, 1059),
    ("stage3_mixedlm_null", 2000, 2039),
    ("stage4_null_all_estimators", 9000, 9199),
    ("stage4_random_slope_stress", 9500, 9519),
    ("stage4_supplementary_effect", 9600, 9604),
)


def null_seeds() -> tuple[int, ...]:
    """The 200 pre-registered fresh null seeds, in order."""
    return tuple(range(NULL_SEED_FIRST, NULL_SEED_FIRST + NULL_SEED_COUNT))


def seed_list_sha256(seeds: Sequence[int]) -> str:
    """SHA-256 of the canonical JSON encoding of a seed list."""
    payload = json.dumps([int(seed) for seed in seeds], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Acceptance criteria -- copied unchanged from the Stage 4 pre-registration
# ---------------------------------------------------------------------------

#: Source of the criteria.  The harness verifies that the constants below
#: still equal the values recorded in this file.
CRITERIA_SOURCE_RELATIVE_PATH = "docs/developer/group-custom-voxel-stage4-evidence.json"

CRITERIA: dict[str, Any] = {
    "C1_any_direction_max_hits": 12,
    "C2_per_direction_max_hits": 9,
    "C3_range": [0.045, 0.055],
    "C4_centroid_tolerance_voxels": 2.0,
    "n_seeds_per_estimator": NULL_SEED_COUNT,
}

#: Which estimators each criterion is evaluated on.
CRITERIA_SCOPE: dict[str, Any] = {
    "C1": "every estimator that can produce FWER significance",
    "C2": "every estimator that can produce FWER significance",
    "C3": "pooled_delta_t only",
    "C4": "every estimator, on the single pre-registered effect seed",
}

#: ``ols`` cannot be evaluated against C1/C2.  The shipped model compiler
#: refuses ``inference='ptfce'`` for ``ols``
#: (``unsupported_inference``; see
#: ``tests/test_group_model_spec.py::test_ptfce_is_rejected_for_plain_ols``),
#: so no ``ols`` run can ever produce an FWER-significant voxel through the
#: shipped pipeline.  C1/C2 for ``ols`` are therefore recorded as **structurally
#: not evaluable**; the ``ols`` null ``|Z| > 1.96`` fraction is reported as an
#: observation only, exactly as C3 already is for the non-pooled estimators.
OLS_C1_C2_NOT_EVALUABLE_REASON = (
    "the shipped compiler refuses inference='ptfce' for estimator 'ols' "
    "(unsupported_inference: supported methods are ['none', 'fdr']), so no ols "
    "run can produce an FWER-significant voxel; C1/C2 are structurally not "
    "evaluable for ols and no substitute FWER criterion is invented"
)


# ---------------------------------------------------------------------------
# Estimator configurations
# ---------------------------------------------------------------------------

_IDENTIFIERS = {
    "subject": "participant_id",
    "session": "session_id",
    "map_id": "map_id",
    "session_pair": list(SESSIONS),
}
_GROUPING = {
    "variable": "group",
    "levels": list(GROUPS),
    "reference": REFERENCE_GROUP,
}
_AGE_COVARIATE = {
    "name": "age",
    "standardization": "center",
    "temporal_scope": "subject_mean",
    "subject_constant": True,
}
_GROUP_CONTRAST = {
    "name": "walking_vs_control",
    "kind": "group",
    "cells": [
        {"levels": [["group", "Walking"]], "weight": 1.0},
        {"levels": [["group", "Control"]], "weight": -1.0},
    ],
}
_INTERACTION_CONTRAST = {
    "name": "group_x_session",
    "kind": "interaction",
    "cells": [
        {"levels": [["group", "Walking"], ["session_id", "ses-02"]], "weight": 1.0},
        {"levels": [["group", "Walking"], ["session_id", "ses-01"]], "weight": -1.0},
        {"levels": [["group", "Control"], ["session_id", "ses-02"]], "weight": -1.0},
        {"levels": [["group", "Control"], ["session_id", "ses-01"]], "weight": 1.0},
    ],
}

ESTIMATOR_SPECS: dict[str, dict[str, Any]] = {
    "pooled_delta_t": {
        "schema_version": "group-model-spec/1",
        "name": "cal_voxel_pooled_delta_t",
        "description": "CAL-VOXEL synthetic null/effect calibration (NOT CALIBRATED)",
        "response_unit": "delta",
        "estimator": "pooled_delta_t",
        "inference": "ptfce",
        "alpha": 0.05,
        "identifiers": _IDENTIFIERS,
        "grouping": _GROUPING,
        "main_effects": ["group"],
        "contrasts": [_GROUP_CONTRAST],
    },
    "ancova": {
        "schema_version": "group-model-spec/1",
        "name": "cal_voxel_ancova",
        "description": "CAL-VOXEL synthetic null/effect calibration (NOT CALIBRATED)",
        "response_unit": "delta",
        "estimator": "ancova",
        "inference": "ptfce",
        "alpha": 0.05,
        "identifiers": _IDENTIFIERS,
        "grouping": _GROUPING,
        "main_effects": ["group", "baseline_score", "age"],
        "continuous_covariates": [_AGE_COVARIATE],
        "baseline": {"name": "baseline_score", "standardization": "center"},
        "contrasts": [_GROUP_CONTRAST],
    },
    "mixedlm": {
        "schema_version": "group-model-spec/1",
        "name": "cal_voxel_mixedlm",
        "description": "CAL-VOXEL synthetic null/effect calibration (NOT CALIBRATED)",
        "response_unit": "session",
        "estimator": "mixedlm",
        "inference": "ptfce",
        "alpha": 0.05,
        "identifiers": _IDENTIFIERS,
        "grouping": _GROUPING,
        "main_effects": ["group", "session_id", "age"],
        "continuous_covariates": [_AGE_COVARIATE],
        "interactions": [{"left": "group", "right": "session_id"}],
        "random_intercept": {"grouping": "participant_id"},
        "contrasts": [_INTERACTION_CONTRAST],
    },
    "ols": {
        "schema_version": "group-model-spec/1",
        "name": "cal_voxel_ols",
        "description": "CAL-VOXEL synthetic null/effect calibration (NOT CALIBRATED)",
        "response_unit": "session",
        "estimator": "ols",
        "inference": "none",
        "alpha": 0.05,
        "identifiers": _IDENTIFIERS,
        "grouping": _GROUPING,
        "main_effects": ["group", "session_id", "age"],
        "continuous_covariates": [_AGE_COVARIATE],
        "interactions": [{"left": "group", "right": "session_id"}],
        "contrasts": [_INTERACTION_CONTRAST],
    },
}

#: The order the study runs estimators in, and whether each requires the
#: research acknowledgement (every MixedLM run does, whatever the inference).
ESTIMATORS: tuple[str, ...] = ("pooled_delta_t", "ancova", "ols", "mixedlm")
RESEARCH_ACKNOWLEDGED_ESTIMATORS = frozenset({"mixedlm"})

#: The one contrast each estimator is evaluated on.
PRIMARY_CONTRAST: dict[str, str] = {
    "pooled_delta_t": "walking_vs_control",
    "ancova": "walking_vs_control",
    "mixedlm": "group_x_session",
    "ols": "group_x_session",
}


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def select_box(mask: np.ndarray) -> tuple[int, int, int]:
    """Apply the declared box rule to a boolean whole-mask array.

    Returns the ``(i0, j0, k0)`` origin of the selected box.
    """
    data = np.asarray(mask, dtype=bool)
    if data.ndim != 3:
        raise ValueError(f"the mask must be 3-D; got shape {data.shape}")
    for size in (data.shape[0], data.shape[1], data.shape[2]):
        if size < BOX_SIZE:
            raise ValueError(
                f"the mask is too small for a {BOX_SIZE}^3 box: {data.shape}"
            )
    indices = np.argwhere(data)
    centroid = indices.mean(axis=0)
    total = float(BOX_SIZE**3)
    best: tuple[float, int, int, int] | None = None
    for i0 in range(0, data.shape[0] - BOX_SIZE + 1):
        for j0 in range(0, data.shape[1] - BOX_SIZE + 1):
            for k0 in range(0, data.shape[2] - BOX_SIZE + 1):
                block = data[i0 : i0 + BOX_SIZE, j0 : j0 + BOX_SIZE, k0 : k0 + BOX_SIZE]
                fraction = float(np.count_nonzero(block)) / total
                if not (BOX_FILL_MIN <= fraction <= BOX_FILL_MAX):
                    continue
                centre = np.array(
                    [
                        i0 + (BOX_SIZE - 1) / 2.0,
                        j0 + (BOX_SIZE - 1) / 2.0,
                        k0 + (BOX_SIZE - 1) / 2.0,
                    ]
                )
                distance = float(np.linalg.norm(centre - centroid))
                candidate = (distance, i0, j0, k0)
                if best is None or candidate < best:
                    best = candidate
    if best is None:
        raise ValueError(
            "no box satisfies the declared fill band "
            f"[{BOX_FILL_MIN}, {BOX_FILL_MAX}]"
        )
    return best[1], best[2], best[3]


def cropped_affine(affine: np.ndarray, origin: Sequence[int]) -> np.ndarray:
    """The affine of the cropped grid: the same grid, origin shifted."""
    matrix = np.array(affine, dtype=np.float64, copy=True)
    offset = np.array([origin[0], origin[1], origin[2], 1.0], dtype=np.float64)
    matrix[:3, 3] = (np.asarray(affine, dtype=np.float64) @ offset)[:3]
    return matrix


# ---------------------------------------------------------------------------
# Preregistration artefact
# ---------------------------------------------------------------------------


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def canonical_json(payload: Mapping[str, Any]) -> str:
    """The canonical serialisation the preregistration hash is taken over."""
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def preregistration_sha256(payload: Mapping[str, Any]) -> str:
    return _sha256_bytes(canonical_json(payload).encode("utf-8"))


def _spec_hashes() -> dict[str, str]:
    return {
        name: _sha256_bytes(
            json.dumps(spec, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        for name, spec in ESTIMATOR_SPECS.items()
    }


@dataclass(frozen=True)
class GeometryRecord:
    """The cropped geometry, as recorded in the preregistration."""

    origin: tuple[int, int, int]
    size: int
    in_mask_voxels: int
    whole_mask_in_mask_voxels: int
    affine: tuple[tuple[float, ...], ...]
    blob_centre_mni_mm: tuple[float, float, float]


def build_preregistration(
    *,
    geometry: GeometryRecord,
    mask_sha256: str,
    criteria_source_sha256: str,
    code_hashes: Mapping[str, str],
    tool_config: Mapping[str, Any],
    versions: Mapping[str, Any],
    created_utc: str,
) -> dict[str, Any]:
    """Build the immutable preregistration payload.

    Every field is either a constant of this module or an explicit input, so
    the artefact is a faithful record of what was fixed before any map or
    result existed.
    """
    seeds = null_seeds()
    payload: dict[str, Any] = {
        "study_id": STUDY_ID,
        "created_utc": created_utc,
        "repo_head": REPO_HEAD,
        "status": {
            "calibration_status": "NOT CALIBRATED",
            "use_status": "exploratory",
            "real_cohort_inference_enabled": False,
            "real_subject_data_used": False,
            "whole_brain_calibration": False,
            "criteria_relaxed": False,
            "statement": (
                "Synthetic simulation only. Every output is NOT CALIBRATED. No "
                "real subject data, no real cohort map, no real derivatives and "
                "no HPC job is involved, and nothing here enables a real-cohort "
                "run."
            ),
        },
        "geometry": {
            "mask_basename": MASK_BASENAME,
            "mask_provenance": MASK_PROVENANCE,
            "mask_sha256": mask_sha256,
            "whole_mask_in_mask_voxels": geometry.whole_mask_in_mask_voxels,
            "box_rule": BOX_RULE,
            "box_size_voxels": geometry.size,
            "box_origin_voxels": list(geometry.origin),
            "box_fill_band": [BOX_FILL_MIN, BOX_FILL_MAX],
            "in_mask_voxels": geometry.in_mask_voxels,
            "voxel_size_mm": VOXEL_SIZE_MM,
            "cropped_affine": [list(row) for row in geometry.affine],
            "blob_centre_voxel_cropped": list(BLOB_CENTRE_VOXEL),
            "blob_centre_mni_mm": list(geometry.blob_centre_mni_mm),
            "not_whole_brain": (
                "The analysis mask is the project dilated 2 mm MNI mask "
                "intersected with the declared bounding box. It is a bounded "
                "subvolume, NOT a whole-brain mask, and no whole-brain "
                "calibration is claimed or implied."
            ),
        },
        "planted_effect": {
            "shape": "isotropic Gaussian blob",
            "sigma_voxels": BLOB_SIGMA_VOXELS,
            "amplitude": BLOB_AMPLITUDE,
            "centre_voxel_cropped": list(BLOB_CENTRE_VOXEL),
            "planted_in": "Walking POST (ses-02) maps only",
            "unchanged_from": "Stage 4 pilot (sigma 2.0 voxels, amplitude 3.0)",
        },
        "cohort": {
            "n_subjects": N_SUBJECTS,
            "n_per_group": N_PER_GROUP,
            "groups": list(GROUPS),
            "reference_group": REFERENCE_GROUP,
            "sessions": list(SESSIONS),
            "age_mean": AGE_MEAN,
            "age_sd": AGE_SD,
            "age_independent_of_group": True,
            "single_wave_subjects": N_SINGLE_WAVE_SUBJECTS,
            "missing_age_subjects": N_MISSING_AGE_SUBJECTS,
            "nonfinite_voxels": N_NONFINITE_VOXELS,
            "constant_voxels": N_CONSTANT_VOXELS,
            "missingness_statement": (
                "Subject/session-level missingness (single-wave subjects), "
                "covariate-level missingness (missing age -> complete-case "
                "exclusion for the models that use age) and voxel-level "
                "missingness (non-finite values and constant voxels) are all "
                "planted deterministically from the run seed. Nothing is "
                "imputed and nothing is zero-substituted."
            ),
        },
        "generator": {
            "model": (
                "y[i,s](v) = SUBJECT_SD*u_i(v) + SESSION_SD*v_{i,s}(v) + "
                "WHITE_SD*w_{i,s}(v) + AGE_EFFECT_PER_SD*age_z_i*a(v) + "
                "effect(v)"
            ),
            "subject_sd": SUBJECT_SD,
            "subject_fwhm_mm": SUBJECT_FWHM_MM,
            "session_sd": SESSION_SD,
            "session_fwhm_mm": SESSION_FWHM_MM,
            "white_sd": WHITE_SD,
            "age_pattern_seed": AGE_PATTERN_SEED,
            "age_effect_per_sd": AGE_EFFECT_PER_SD,
            "padding_voxels": GENERATOR_PAD_VOXELS,
            "standardisation": (
                "every smooth component is generated on a padded grid, "
                "Gaussian-smoothed, cropped and standardised to unit standard "
                "deviation over the cropped grid before scaling"
            ),
            "residual_smoothness_statement": (
                "The smoothness the pipeline estimates comes from the fitted "
                "model's residuals (session + white components survive the "
                "subject-mean removal a group model performs); it is not a "
                "smoothness imposed on the raw maps. The regime is synthetic "
                "and declared: NO claim is made that it represents the real "
                "cohort's residual smoothness."
            ),
        },
        "seeds": {
            "null": {
                "first": NULL_SEED_FIRST,
                "last": NULL_SEED_FIRST + NULL_SEED_COUNT - 1,
                "n": NULL_SEED_COUNT,
                "sha256_of_seed_list": seed_list_sha256(seeds),
                "shared_by_every_estimator": True,
            },
            "effect": {"seed": EFFECT_SEED, "verdict_rests_on_this_run_alone": True},
            "supplementary_effect_context_only": list(SUPPLEMENTARY_EFFECT_SEEDS),
            "pilot_generator_check_only": list(PILOT_SEEDS),
            "historical_ranges_not_reused": [
                {"label": label, "first": first, "last": last}
                for label, first, last in HISTORICAL_SEED_RANGES
            ],
            "freshness_statement": (
                "No study seed overlaps any Stage 3 or Stage 4 seed range."
            ),
        },
        "criteria": {
            "source": CRITERIA_SOURCE_RELATIVE_PATH,
            "source_sha256": criteria_source_sha256,
            "C1": {
                "definition": (
                    "null runs with >= 1 FWER-significant voxel in either "
                    "direction, out of n_seeds_per_estimator"
                ),
                "max_hits": CRITERIA["C1_any_direction_max_hits"],
            },
            "C2": {
                "definition": (
                    "null runs with >= 1 FWER-significant voxel, per direction, "
                    "out of n_seeds_per_estimator"
                ),
                "max_hits": CRITERIA["C2_per_direction_max_hits"],
            },
            "C3": {
                "definition": (
                    "pooled null: fraction of valid voxels with |Z| > 1.96"
                ),
                "range": CRITERIA["C3_range"],
                "applies_to": ["pooled_delta_t"],
            },
            "C4": {
                "definition": (
                    "planted effect recovers the correct sign AND location "
                    "(largest effect at the blob centre) AND a significant "
                    "cluster whose centroid is within the tolerance of the blob "
                    "centre"
                ),
                "centroid_tolerance_voxels": CRITERIA["C4_centroid_tolerance_voxels"],
                "evaluated_on": "the single pre-registered effect seed",
            },
            "n_seeds_per_estimator": CRITERIA["n_seeds_per_estimator"],
            "scope": CRITERIA_SCOPE,
            "ols_c1_c2": {
                "evaluable": False,
                "reason": OLS_C1_C2_NOT_EVALUABLE_REASON,
            },
            "no_tuning_statement": (
                "No criterion, seed, effect size or estimator configuration may "
                "be changed after any result exists. A failed criterion is "
                "reported as a failure."
            ),
        },
        "estimators": {
            "order": list(ESTIMATORS),
            "primary_contrast": PRIMARY_CONTRAST,
            "research_acknowledged": sorted(RESEARCH_ACKNOWLEDGED_ESTIMATORS),
            "spec_sha256": _spec_hashes(),
            "specs": ESTIMATOR_SPECS,
        },
        "tools": dict(tool_config),
        "versions": dict(versions),
        "code_hashes": dict(code_hashes),
        "execution_policy": {
            "max_parallel_workers": 4,
            "heavy_helper": "one slot, driver owns the worker pool",
            "nonfinite_policy": "mask",
            "ptfce_directions": ["positive", "negative"],
            "chunking": "none (the subvolume is small enough to fit in one chunk)",
            "mixedlm_policy": "default recorded fallback chain, reml, maxiter 200",
            "run_is_kept_on_failure": True,
        },
        "evidence_layout": {
            "per_seed_records": "records/<estimator>.jsonl",
            "raw_maps": "data/seed-<seed>/",
            "run_directories": "derivatives/<estimator>-seed-<seed>/",
            "logs": "logs/",
        },
    }
    return payload
