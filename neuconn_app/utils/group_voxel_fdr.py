"""Benjamini-Hochberg FDR on the **valid** voxels of a generic Z map.

This module exists because the Stage 2 engines produce a per-contrast ``z``
map plus a validity mask, and no generic FDR-on-Z path existed anywhere in the
repository (the only BH helpers are study-specific script functions).  The
contract is deliberately narrow:

* the two-sided p-value of a voxel is derived from ``|Z|`` against the standard
  normal distribution -- the **Z map already carries the estimator's own
  reference distribution**.  An OLS / ANCOVA / pooled ``t`` was converted to
  ``Z`` with its own ``df`` by
  :func:`neuconn_app.utils.group_voxel_model_engine.t_to_z`.  For MixedLM the
  map handed here is the **df-corrected** ``wald_ratio_df_corrected`` Z -- the
  Wald ratio referenced to a ``t`` distribution with the documented
  between-within degrees of freedom, then converted to ``Z``.  It is **not**
  the retained raw asymptotic Wald ratio (``wald_ratio_asymptotic``), which is
  reported for information only and never reaches inference;
* the BH step-up procedure runs over the **valid voxels only**.  An invalid
  voxel is never given a p-value, a q-value or a "not significant" verdict: it
  stays ``NaN`` and is excluded from ``m`` (the number of tests);
* the correction scope is a single map.  It is **not** a joint correction
  across contrasts, seeds or directions, and it is **not** a permutation
  correction.

Nothing here fits a model, reads a NIfTI or shells out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats

__all__ = [
    "FDR_VERSION",
    "FDR_METHOD",
    "VoxelFDRResult",
    "two_sided_p_from_z",
    "bh_q_values",
    "fdr_from_z",
]

#: Version of the FDR contract.
FDR_VERSION = "group-voxel-fdr/1"

#: Human-readable method label recorded in every metadata payload.
FDR_METHOD = "Benjamini-Hochberg (BH) step-up FDR over the valid voxels of one map"


@dataclass(frozen=True)
class VoxelFDRResult:
    """Per-voxel FDR outputs aligned to the masked voxel axis."""

    p: np.ndarray
    q: np.ndarray
    significant: np.ndarray
    valid: np.ndarray
    alpha: float
    n_tests: int
    n_significant: int

    def to_metadata(self) -> dict[str, Any]:
        return {
            "fdr_version": FDR_VERSION,
            "method": FDR_METHOD,
            "alpha": self.alpha,
            "n_tests": self.n_tests,
            "n_significant": self.n_significant,
            "n_invalid": int(self.valid.size - self.n_tests),
            "correction_scope": (
                "BH FDR across the valid voxels of this single map only; NOT a "
                "joint correction across contrasts, seeds or directions and NOT "
                "a permutation correction"
            ),
            "invalid_voxel_policy": (
                "invalid voxels are excluded from the test count and keep NaN "
                "p / q; they are never treated as non-significant"
            ),
            "p_value_definition": "two-sided normal p from |Z|",
        }


def two_sided_p_from_z(z: np.ndarray) -> np.ndarray:
    """Two-sided normal p-value from ``Z`` (``NaN`` stays ``NaN``)."""
    values = np.asarray(z, dtype=np.float64)
    out = np.full(values.shape, np.nan, dtype=np.float64)
    finite = np.isfinite(values)
    if finite.any():
        with np.errstate(all="ignore"):
            out[finite] = 2.0 * stats.norm.sf(np.abs(values[finite]))
    return out


def bh_q_values(p: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg step-up q-values for a 1-D array of finite p-values.

    Matches ``statsmodels.stats.multitest.multipletests(p, method="fdr_bh")[1]``
    exactly (the tests assert that against the independent reference).
    """
    values = np.asarray(p, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("bh_q_values expects a 1-D array of p-values")
    n = values.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    if not np.all(np.isfinite(values)):
        raise ValueError("bh_q_values expects finite p-values only")
    if np.any((values < 0.0) | (values > 1.0)):
        raise ValueError("p-values must lie in [0, 1]")
    order = np.argsort(values, kind="mergesort")
    ranked = values[order]
    ranks = np.arange(1, n + 1, dtype=np.float64)
    scaled = ranked * (n / ranks)
    # enforce monotonicity from the largest p-value downwards
    q_sorted = np.minimum.accumulate(scaled[::-1])[::-1]
    q_sorted = np.minimum(q_sorted, 1.0)
    q = np.empty(n, dtype=np.float64)
    q[order] = q_sorted
    return q


def fdr_from_z(
    z: np.ndarray,
    valid: np.ndarray,
    *,
    alpha: float = 0.05,
) -> VoxelFDRResult:
    """Run BH FDR over the valid voxels of one Z map.

    ``z`` and ``valid`` are aligned 1-D arrays over the masked voxel axis.
    ``valid`` is the engine validity mask; a voxel that is not valid is never
    given a p-value or a q-value.
    """
    z = np.asarray(z, dtype=np.float64)
    valid = np.asarray(valid, dtype=bool)
    if z.ndim != 1 or valid.ndim != 1:
        raise ValueError("z and valid must both be 1-D over the masked voxel axis")
    if z.shape != valid.shape:
        raise ValueError(f"z has {z.shape[0]} voxel(s) but valid has {valid.shape[0]}")
    if not isinstance(alpha, (int, float)) or isinstance(alpha, bool):
        raise ValueError("alpha must be a float")
    alpha = float(alpha)
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must satisfy 0 < alpha < 1; got {alpha}")

    p = np.full(z.shape, np.nan, dtype=np.float64)
    q = np.full(z.shape, np.nan, dtype=np.float64)
    significant = np.zeros(z.shape, dtype=bool)

    usable = valid & np.isfinite(z)
    n_tests = int(np.count_nonzero(usable))
    if n_tests:
        p_values = two_sided_p_from_z(z[usable])
        q_values = bh_q_values(p_values)
        p[usable] = p_values
        q[usable] = q_values
        significant[usable] = q_values <= alpha

    return VoxelFDRResult(
        p=p,
        q=q,
        significant=significant,
        valid=usable,
        alpha=alpha,
        n_tests=n_tests,
        n_significant=int(np.count_nonzero(significant)),
    )
