"""Generic voxelwise group-model execution engines (Stage 2).

This module is the **pure numerical** half of the custom voxelwise group
analysis.  It knows nothing about files, NIfTI, Streamlit or HPC:

* it consumes an already-compiled :class:`~neuconn_app.utils.group_model_spec.CompiledModel`
  design / rows / contrasts (converted to the small plain structures below) and
  in-memory ``(n_rows, n_voxels)`` arrays;
* it never reads or writes anything, never shells out and never installs a
  package.

The file I/O half lives in :mod:`neuconn_app.utils.group_voxel_run` and the
pTFCE adapter in :mod:`neuconn_app.utils.group_ptfce_adapter`.

Estimators
----------
``mixedlm``
    A **true** ``statsmodels.MixedLM`` with the compiled fixed-effect design
    and a random subject intercept.  Named fixed-effect contrasts are tested
    with a **Wald ratio** taken directly from the fixed-effect covariance.
    The *raw asymptotic* reference is **retained** as ``statistic`` /
    ``z_asymptotic`` under the name :data:`MIXEDLM_ASYMPTOTIC_STATISTIC`, but it
    is **never** the map handed to pTFCE / FDR: every contrast is additionally
    referenced to a **t distribution with an explicit between-within
    degrees-of-freedom value** (:func:`mixedlm_contrast_df`) and the map
    consumed downstream is the :data:`MIXEDLM_DOWNSTREAM_STATISTIC` Z produced
    by :func:`t_to_z`.  See :data:`MIXEDLM_DF_RULE` for the exact rule.

    The optimizer policy is an explicit **recorded fallback chain**
    (:class:`MixedLMPolicy`, default ``bfgs -> powell -> nm``); a method is
    abandoned and the next one tried when it raises, fails to converge or
    returns a non-finite estimate.  The successful method is recorded per
    voxel and per-method attempt / success / failure counts are reported.
    An optimizer that raises is ``optimizer_error`` -- **never**
    ``singular_fit``, which is reserved for a singular fixed-effect covariance
    at the covariance step.  A voxel whose fit does not converge, raises, or
    returns a non-finite estimate is **masked**, never turned into ``t = 0`` /
    ``p = 1``.

    Boundary classification is a property of the fitted **model**, not of the
    optimizer stopping point: a voxel is ``boundary_fit`` when the fitted
    random-effect variance is numerically on the boundary **and** the fitted
    (RE)ML log-likelihood does not beat the zero-random-effect reference model
    by more than :data:`BOUNDARY_LOGLIK_TOL`.  The rule is evaluated on the
    selected fit only, so the optimizer cannot decide validity.
``ols`` / ``ancova``
    Per-voxel ordinary least squares with ``df = N - rank(design)`` and
    ``t = effect / se``.  For ``ancova`` the baseline column(s) are **rebuilt
    at every voxel** from the per-voxel baseline values, the declared
    centering / scaling policy is recomputed per voxel, and rank / constant /
    collinearity are re-checked per voxel.  The compile-time baseline scalar is
    a cohort pre-check only and is never used as the regressor.
``pooled_delta_t``
    The validated two-group delta path: an independent **pooled**
    (equal-variance) t test on ``post - pre`` with ``df = n1 + n2 - 2``.  It is
    deliberately not a Welch test.  A zero pooled variance is **invalid**, not
    a null result.

Every named contrast produces ``effect``, ``se``, a ``statistic`` and ``z``.
Values are ``NaN`` wherever the voxel is invalid; the validity mask is returned
alongside, and the caller writes it to disk.

For ``mixedlm`` the ``z`` field is the :data:`MIXEDLM_DOWNSTREAM_STATISTIC` Z
-- the map consumed by pTFCE / FDR -- and the retained raw asymptotic Wald
ratio is available separately as ``statistic`` / ``z_asymptotic``; every other
estimator's ``z`` is already the df-aware ``t -> Z`` conversion, so
``z_asymptotic`` is ``None`` there.

t -> Z
------
:func:`t_to_z` evaluates the Student survival function in **log space** and
inverts the normal survival function, so an extreme ``|t|`` cannot underflow.
It is *not* a bare normal approximation of ``t``.  Non-finite ``t`` values map
to a large finite ``Z`` of the right sign; ``NaN`` stays ``NaN`` (an invalid
voxel is never silently zeroed).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, NamedTuple, Sequence

import numpy as np
from scipy import stats

__all__ = [
    "ENGINE_VERSION",
    "RANK_TOL",
    "CONSTANT_TOL",
    "MIN_RESIDUAL_DF",
    "MAX_ABS_Z",
    "BOUNDARY_RE_TOL",
    "BOUNDARY_LOGLIK_TOL",
    "DEFAULT_MIXEDLM_METHODS",
    "MIXEDLM_DF_RULE",
    "MIXEDLM_DOWNSTREAM_STATISTIC",
    "MIXEDLM_ASYMPTOTIC_STATISTIC",
    "SMALL_DF_WARN",
    "VoxelEngineError",
    "MixedLMPolicy",
    "MixedLMFit",
    "ContrastSpec",
    "BaselineColumn",
    "PooledTResult",
    "ContrastResult",
    "VoxelFitResult",
    "t_to_z",
    "standardize",
    "pooled_delta_t",
    "mixedlm_column_scopes",
    "mixedlm_contrast_df",
    "fit_ols_voxelwise",
    "fit_ancova_voxelwise",
    "fit_pooled_delta_t_voxelwise",
    "fit_mixedlm_voxelwise",
    "run_estimator",
]

#: Version of the numerical engine contract.  Bumped whenever a fitted number
#: or a mask semantics could change.
#:
#: ``/1`` -> ``/2``: MixedLM contrasts now carry an explicit between-within
#: degrees-of-freedom correction (the map handed to pTFCE is the df-corrected
#: Z, no longer the raw asymptotic normal Z), the optimizer is a recorded
#: fallback chain, an optimizer exception is ``optimizer_error`` (no longer
#: ``singular_fit``) and boundary classification is likelihood based.
ENGINE_VERSION = "group-voxel-engine/2"

#: Relative singular-value threshold used for the per-voxel rank test.
RANK_TOL = 1e-10

#: Relative spread below which a vector counts as constant.
CONSTANT_TOL = 1e-12

#: A voxel needs at least this many residual degrees of freedom to be fitted.
MIN_RESIDUAL_DF = 1

#: Largest ``|Z|`` produced by :func:`t_to_z` (the double-subnormal floor).
MAX_ABS_Z = 38.4

_FAILURE_REASONS = (
    "nonfinite_response",
    "constant_response",
    "nonfinite_baseline",
    "constant_baseline",
    "nonfinite_design",
    "rank_deficient",
    "insufficient_df",
    "zero_variance",
    "nonconverged",
    "optimizer_error",
    "singular_fit",
    "boundary_fit",
    "fit_error",
    "nonfinite_estimate",
)

#: Relative tolerance below which the fitted random-effect variance counts as
#: collapsed onto the boundary of the parameter space (relative to the
#: response scale).  A boundary fit is masked and reported as ``boundary_fit``;
#: it is never silently treated as a valid statistic.
BOUNDARY_RE_TOL = 1e-8

#: Log-likelihood advantage the fitted mixed model must show over the
#: **zero-random-effect** reference model (the same fixed-effect design fitted
#: by OLS, evaluated with the matching REML / ML objective) before a
#: numerically tiny random-effect variance is accepted as a real fit.
#:
#: Boundary classification is therefore a property of the fitted model --
#: variance *and* likelihood -- and never of the point where an optimizer
#: happened to stop.
BOUNDARY_LOGLIK_TOL = 1e-6

#: Recorded optimizer fallback chain used by default.  A method is abandoned
#: and the next one tried when it raises, fails to converge or returns a
#: non-finite estimate.  ``lbfgs`` is deliberately **not** the default: on a
#: well-specified synthetic model it produced 43 % optimizer-exception voxels.
DEFAULT_MIXEDLM_METHODS: tuple[str, ...] = ("bfgs", "powell", "nm")

#: Name of the between-within degrees-of-freedom rule used for every MixedLM
#: contrast.
MIXEDLM_DF_RULE = "between_within_random_intercept"

#: Name of the **downstream** MixedLM statistic -- the one that actually
#: reaches FDR / pTFCE.  It is a Wald ratio referenced to a ``t`` distribution
#: with the contrast's between-within degrees of freedom, then converted to Z.
MIXEDLM_DOWNSTREAM_STATISTIC = "wald_ratio_df_corrected"

#: Name of the **retained raw asymptotic** MixedLM statistic.  It is reported
#: for information only and is never handed to inference.
MIXEDLM_ASYMPTOTIC_STATISTIC = "wald_ratio_asymptotic"

#: Below this many degrees of freedom a contrast is flagged as small-sample.
SMALL_DF_WARN = 10

#: Relative tolerance used when checking that the two pooled-delta cell weights
#: sum to zero and have equal magnitude.
_POOLED_WEIGHT_TOL = 1e-9


def _validate_cells(
    name: str, cells: Any
) -> tuple[tuple[tuple[tuple[str, str], ...], float], ...]:
    """Validate the structural shape of ``ContrastSpec.cells``.

    ``cells`` is a sequence of ``(levels, weight)`` pairs where ``levels`` is a
    non-empty sequence of ``(variable, level)`` string pairs naming distinct
    variables, and ``weight`` is a finite float.  A malformed structure raises
    an actionable :class:`VoxelEngineError` instead of a raw ``TypeError`` /
    ``ValueError`` from a later unpacking.
    """
    if isinstance(cells, (str, bytes)) or not isinstance(cells, (list, tuple)):
        raise VoxelEngineError(
            f"contrast {name!r}: cells must be a sequence of (levels, weight) pairs"
        )
    out: list[tuple[tuple[tuple[str, str], ...], float]] = []
    for index, item in enumerate(cells):
        if isinstance(item, (str, bytes)) or not isinstance(item, (list, tuple)):
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] must be a (levels, weight) pair"
            )
        if len(item) != 2:
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] must have exactly 2 elements "
                f"(levels, weight); got {len(item)}"
            )
        levels, weight = item
        if isinstance(levels, (str, bytes)) or not isinstance(levels, (list, tuple)):
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] levels must be a sequence of "
                "[variable, level] pairs"
            )
        if not levels:
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] must name at least one "
                "variable/level"
            )
        pairs: list[tuple[str, str]] = []
        for pair_index, pair in enumerate(levels):
            if (
                isinstance(pair, (str, bytes))
                or not isinstance(pair, (list, tuple))
                or len(pair) != 2
            ):
                raise VoxelEngineError(
                    f"contrast {name!r}: cells[{index}] levels[{pair_index}] must "
                    "be a [variable, level] pair"
                )
            variable, level = pair
            if not isinstance(variable, str) or not variable.strip():
                raise VoxelEngineError(
                    f"contrast {name!r}: cells[{index}] levels[{pair_index}] "
                    "variable must be a non-empty string"
                )
            if not isinstance(level, str) or not level.strip():
                raise VoxelEngineError(
                    f"contrast {name!r}: cells[{index}] levels[{pair_index}] "
                    "level must be a non-empty string"
                )
            pairs.append((variable, level))
        variables = [pair[0] for pair in pairs]
        if len(set(variables)) != len(variables):
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] repeats a variable: {variables}"
            )
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] weight must be a finite number"
            )
        weight_value = float(weight)
        if not math.isfinite(weight_value):
            raise VoxelEngineError(
                f"contrast {name!r}: cells[{index}] weight {weight!r} is not finite"
            )
        out.append((tuple(pairs), weight_value))
    return tuple(out)


def _validate_covariate_weights(
    name: str, covariate_weights: Any
) -> tuple[tuple[str, float], ...]:
    """Validate the structural shape of ``ContrastSpec.covariate_weights``."""
    if isinstance(covariate_weights, (str, bytes)) or not isinstance(
        covariate_weights, (list, tuple)
    ):
        raise VoxelEngineError(
            f"contrast {name!r}: covariate_weights must be a sequence of "
            "[name, weight] pairs"
        )
    out: list[tuple[str, float]] = []
    for index, item in enumerate(covariate_weights):
        if (
            isinstance(item, (str, bytes))
            or not isinstance(item, (list, tuple))
            or len(item) != 2
        ):
            raise VoxelEngineError(
                f"contrast {name!r}: covariate_weights[{index}] must be a "
                "[name, weight] pair"
            )
        variable, weight = item
        if not isinstance(variable, str) or not variable.strip():
            raise VoxelEngineError(
                f"contrast {name!r}: covariate_weights[{index}] name must be a "
                "non-empty string"
            )
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise VoxelEngineError(
                f"contrast {name!r}: covariate_weights[{index}] weight must be a "
                "finite number"
            )
        weight_value = float(weight)
        if not math.isfinite(weight_value):
            raise VoxelEngineError(
                f"contrast {name!r}: covariate_weights[{index}] weight {weight!r} "
                "is not finite"
            )
        out.append((variable, weight_value))
    names = [item[0] for item in out]
    if len(set(names)) != len(names):
        raise VoxelEngineError(
            f"contrast {name!r}: covariate_weights repeats a covariate: {names}"
        )
    return tuple(out)


class VoxelEngineError(ValueError):
    """Raised for a structural problem that makes a fit impossible."""


# ---------------------------------------------------------------------------
# Small containers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MixedLMPolicy:
    """Explicit optimizer / REML policy for the per-voxel MixedLM fit.

    ``methods`` is an **ordered fallback chain**.  The engine tries each method
    in order and abandons one -- moving to the next -- when it raises, fails to
    converge or returns a non-finite estimate.  The method that produced the
    accepted fit is recorded per voxel.

    A single-method policy is allowed but is **diagnostic only**: it is
    recorded as ``single_method_diagnostic`` in every metadata payload, because
    a single fragile optimizer makes voxel validity depend on the optimizer
    rather than on the model.
    """

    reml: bool = True
    methods: tuple[str, ...] = DEFAULT_MIXEDLM_METHODS
    maxiter: int = 200

    def __post_init__(self) -> None:
        if isinstance(self.methods, (str, bytes)):
            raise VoxelEngineError(
                "MixedLMPolicy.methods must be a sequence of optimizer names, not a "
                "bare string; use MixedLMPolicy.single_method(...) for a diagnostic "
                "single-method policy"
            )
        methods = tuple(str(item).strip() for item in self.methods)
        if not methods:
            raise VoxelEngineError("MixedLMPolicy.methods must name at least one optimizer")
        if any(not item for item in methods):
            raise VoxelEngineError(f"empty optimizer name in {methods!r}")
        if len(set(methods)) != len(methods):
            raise VoxelEngineError(
                f"MixedLMPolicy.methods repeats an optimizer: {list(methods)}"
            )
        object.__setattr__(self, "methods", methods)
        if isinstance(self.maxiter, bool) or not isinstance(self.maxiter, int):
            raise VoxelEngineError("MixedLMPolicy.maxiter must be an integer")
        if self.maxiter < 1:
            raise VoxelEngineError("MixedLMPolicy.maxiter must be >= 1")
        if not isinstance(self.reml, bool):
            raise VoxelEngineError("MixedLMPolicy.reml must be a boolean")

    @classmethod
    def single_method(
        cls, method: str, *, reml: bool = True, maxiter: int = 200
    ) -> "MixedLMPolicy":
        """A **diagnostic only** single-optimizer policy.

        Never the default: a run driven by one optimizer makes voxel validity
        an artefact of that optimizer.  The resulting metadata always carries
        ``single_method_diagnostic: true``.
        """
        return cls(reml=reml, methods=(str(method),), maxiter=maxiter)

    @property
    def single_method_diagnostic(self) -> bool:
        """True when the chain is a single optimizer (diagnostic use only)."""
        return len(self.methods) == 1

    @property
    def method(self) -> str:
        """The first optimizer of the chain (kept for reporting / diagnostics)."""
        return self.methods[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "reml": self.reml,
            "methods": list(self.methods),
            "maxiter": self.maxiter,
            "chain_policy": (
                "single_method_diagnostic"
                if self.single_method_diagnostic
                else "recorded_fallback_chain"
            ),
            "single_method_diagnostic": self.single_method_diagnostic,
            "advance_on": ["exception", "nonconvergence", "nonfinite_estimate"],
        }


class MixedLMFit(NamedTuple):
    """Result of one voxelwise MixedLM attempt chain.

    A four-element positional construction ``(fe_params, fe_cov, converged,
    failure_reason)`` stays valid so a test can monkeypatch the seam with a
    plain tuple; the extra fields then keep their defaults and the caller
    treats the voxel as "method unknown".
    """

    fe_params: np.ndarray
    fe_cov: np.ndarray
    converged: bool
    failure_reason: str | None
    method: str | None = None
    loglik: float | None = None
    null_loglik: float | None = None
    boundary: bool = False
    attempts: tuple[dict[str, Any], ...] = ()
    #: ``statsmodels``' own ``llf``, kept for information only.  The boundary
    #: decision never uses it: it compares two evaluations of the profiled
    #: REML objective implemented in this module.
    statsmodels_llf: float | None = None


@dataclass(frozen=True)
class ContrastSpec:
    """One named contrast, already compiled to a design-column weight vector."""

    name: str
    vector: np.ndarray
    kind: str = "custom"
    interpretation: str = ""
    cells: tuple[tuple[tuple[str, str], ...], float] = ()
    covariate_weights: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise VoxelEngineError("contrast name must be a non-empty string")
        vector = np.asarray(self.vector, dtype=float)
        if vector.ndim != 1:
            raise VoxelEngineError(f"contrast {self.name!r} vector must be 1-D")
        if not np.all(np.isfinite(vector)):
            raise VoxelEngineError(f"contrast {self.name!r} vector is not finite")
        object.__setattr__(self, "vector", vector)
        object.__setattr__(
            self, "cells", _validate_cells(self.name, self.cells)
        )
        object.__setattr__(
            self,
            "covariate_weights",
            _validate_covariate_weights(self.name, self.covariate_weights),
        )


@dataclass(frozen=True)
class BaselineColumn:
    """A design column that must be rebuilt from the per-voxel baseline.

    ``static_factor`` is the product of the *non-baseline* components of the
    column (all ones for a plain baseline main effect, the treatment
    indicator for a ``group:baseline`` interaction).  The voxelwise column is
    ``static_factor * standardized_baseline(voxel)``.
    """

    index: int
    name: str
    static_factor: np.ndarray

    def __post_init__(self) -> None:
        factor = np.asarray(self.static_factor, dtype=float)
        if factor.ndim != 1:
            raise VoxelEngineError(f"baseline column {self.name!r} factor must be 1-D")
        object.__setattr__(self, "static_factor", factor)


@dataclass(frozen=True)
class PooledTResult:
    """Result of :func:`pooled_delta_t` (invalid voxels are ``NaN``)."""

    t: np.ndarray
    effect: np.ndarray
    se: np.ndarray
    df: int
    valid: np.ndarray


@dataclass(frozen=True)
class ContrastResult:
    """Per-contrast voxelwise outputs.  Invalid voxels are ``NaN``.

    ``z`` is always the map a downstream multiple-comparison step consumes.
    For ``mixedlm`` it is the **``wald_ratio_df_corrected``** Z -- the Wald
    ratio referenced to a ``t`` distribution with the contrast's between-within
    degrees of freedom and then converted to Z -- and the retained raw
    asymptotic Wald ratio is available separately as ``statistic`` /
    ``z_asymptotic``.  For every other estimator ``z_asymptotic`` is ``None``
    because ``z`` is already df-aware.
    """

    name: str
    kind: str
    interpretation: str
    statistic_name: str
    effect: np.ndarray
    se: np.ndarray
    statistic: np.ndarray
    z: np.ndarray
    valid: np.ndarray
    #: Retained raw asymptotic Wald ratio expressed as a normal Z (``mixedlm``
    #: only; ``None`` elsewhere).
    z_asymptotic: np.ndarray | None = None
    #: Name of the statistic actually handed to pTFCE / FDR.  For ``mixedlm``
    #: this is :data:`MIXEDLM_DOWNSTREAM_STATISTIC`.
    corrected_statistic_name: str | None = None
    #: The corrected (df-referenced) statistic; numerically identical to
    #: ``statistic`` for ``mixedlm`` -- only the reference distribution differs.
    corrected_statistic: np.ndarray | None = None
    #: Degrees of freedom of the corrected reference distribution (a single
    #: per-contrast scalar; the design is fixed across voxels).
    df: int | None = None
    #: ``between`` / ``within`` / ``interaction`` (MixedLM only).
    df_class: str | None = None
    #: Human-readable description of how ``df`` was derived.
    df_rule: str | None = None
    #: Name of the statistic behind the ``z`` map that reaches inference.
    z_map_statistic: str | None = None

    def to_metadata(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "interpretation": self.interpretation,
            "statistic_name": self.statistic_name,
            "statistic_scope": (
                "retained raw asymptotic reference; NOT the map handed to "
                "inference"
                if self.corrected_statistic_name is not None
                else "the statistic handed to inference"
            ),
            "n_voxels": int(self.valid.size),
            "n_valid": int(np.count_nonzero(self.valid)),
            "n_invalid": int(self.valid.size - np.count_nonzero(self.valid)),
            "sign_label": (
                "positive values mean the + cells of the contrast are larger "
                "than the - cells"
            ),
        }
        if self.corrected_statistic_name is not None:
            payload["corrected_statistic_name"] = self.corrected_statistic_name
        if self.df is not None:
            payload["df"] = int(self.df)
            payload["df_class"] = self.df_class
            payload["df_rule"] = self.df_rule
            payload["small_df_warning"] = bool(int(self.df) < SMALL_DF_WARN)
        if self.z_asymptotic is not None:
            payload["z_asymptotic_retained"] = True
            payload["z_map_statistic"] = (
                self.z_map_statistic or self.corrected_statistic_name
            )
            payload["z_map_is"] = (
                f"{payload['z_map_statistic']}: the Wald ratio referenced to a t "
                "distribution with this contrast's between-within degrees of "
                "freedom, converted to Z. The retained raw asymptotic Wald "
                f"ratio ({self.statistic_name}) is NOT the map handed to "
                "pTFCE / FDR."
            )
        return payload


@dataclass(frozen=True)
class VoxelFitResult:
    """The complete result of one estimator run over one voxel set."""

    estimator: str
    n_rows: int
    n_voxels: int
    contrasts: tuple[ContrastResult, ...]
    valid_mask: np.ndarray
    failure_mask: np.ndarray
    failure_reasons: Mapping[str, np.ndarray]
    converged_mask: np.ndarray | None = None
    residual_df: int | None = None
    df_per_voxel: np.ndarray | None = None
    rank_per_voxel: np.ndarray | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    #: Per-voxel code of the optimizer that produced the accepted MixedLM fit
    #: (``-1`` where no fit was accepted).  ``metadata["optimizer_method_codes"]``
    #: maps each non-negative code back to its name.
    optimizer_method_per_voxel: np.ndarray | None = None

    def contrast(self, name: str) -> ContrastResult:
        for item in self.contrasts:
            if item.name == name:
                return item
        raise KeyError(f"no contrast result named {name!r}")

    def failure_counts(self) -> dict[str, int]:
        return {
            reason: int(np.count_nonzero(mask))
            for reason, mask in sorted(self.failure_reasons.items())
            if np.count_nonzero(mask)
        }


# ---------------------------------------------------------------------------
# Numerical helpers
# ---------------------------------------------------------------------------


def t_to_z(t: np.ndarray, df: int | float) -> np.ndarray:
    """Numerically stable two-sided ``t -> Z`` conversion.

    Equivalent to ``sign(t) * norm.isf(t.sf(|t|, df))`` but the Student
    survival function is evaluated in **log space** and clipped to the
    double-subnormal floor, so an extreme ``|t|`` cannot underflow to an
    exact zero p-value and ``norm.isf`` always receives a representable
    argument.

    ``NaN`` input stays ``NaN``: an invalid voxel is never zero-substituted.
    ``+/-inf`` maps to ``+/-MAX_ABS_Z``.
    """
    t = np.asarray(t, dtype=np.float64)
    out = np.full(t.shape, np.nan, dtype=np.float64)
    finite = np.isfinite(t)
    if finite.any():
        values = t[finite]
        with np.errstate(all="ignore"):
            log_sf = stats.t.logsf(np.abs(values), df)
        log_sf = np.clip(log_sf, -744.0, 0.0)
        with np.errstate(all="ignore"):
            z = stats.norm.isf(np.exp(log_sf))
        out[finite] = np.sign(values) * z
    out[np.isposinf(t)] = MAX_ABS_Z
    out[np.isneginf(t)] = -MAX_ABS_Z
    return out


def _is_constant(values: np.ndarray) -> bool:
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return True
    spread = float(np.max(values) - np.min(values))
    return spread <= CONSTANT_TOL * max(1.0, float(np.max(np.abs(values))))


def standardize(values: np.ndarray, policy: str) -> tuple[np.ndarray, float, float]:
    """Apply the declared centering / scaling policy to one vector.

    Returns ``(transformed, center, scale)``.  A non-positive or non-finite
    scale raises :class:`VoxelEngineError`; the caller turns that into an
    invalid voxel.
    """
    values = np.asarray(values, dtype=float)
    if policy == "none":
        center, scale = 0.0, 1.0
    elif policy in ("center", "zscore"):
        center = float(np.mean(values))
        scale = 1.0
        if policy == "zscore":
            scale = float(np.std(values, ddof=1)) if values.size > 1 else 0.0
    else:  # pragma: no cover - guarded by the spec schema
        raise VoxelEngineError(f"unknown standardization policy {policy!r}")
    if not math.isfinite(center) or not math.isfinite(scale) or scale <= 0.0:
        raise VoxelEngineError(
            f"standardization {policy!r} produced a non-positive / non-finite scale"
        )
    return (values - center) / scale, center, scale


def _svd_solve(design: np.ndarray) -> tuple[np.ndarray, int]:
    """Return ``(pseudo_inverse, rank)`` of a design matrix."""
    u, s, vt = np.linalg.svd(design, full_matrices=False)
    if s.size == 0 or not np.all(np.isfinite(s)):
        return np.zeros((design.shape[1], design.shape[0])), 0
    threshold = RANK_TOL * s[0] if s[0] > 0 else 0.0
    rank = int(np.sum(s > threshold))
    if rank < design.shape[1]:
        # rank deficient: the caller masks the voxel, the inverse is not used
        return np.zeros((design.shape[1], design.shape[0])), rank
    inverse = (vt.T * (1.0 / s)) @ u.T
    return inverse, rank


def _contrast_arrays(
    contrasts: Sequence[ContrastSpec], n_columns: int
) -> np.ndarray:
    if not contrasts:
        raise VoxelEngineError("at least one named contrast is required")
    matrix = np.vstack([c.vector for c in contrasts])
    if matrix.shape[1] != n_columns:
        raise VoxelEngineError(
            f"contrast vectors have {matrix.shape[1]} column(s) but the design has "
            f"{n_columns}"
        )
    return matrix


# ---------------------------------------------------------------------------
# Pooled two-group delta t
# ---------------------------------------------------------------------------


def pooled_delta_t(delta: np.ndarray, n_first: int) -> "PooledTResult":
    """Pooled (equal-variance) independent two-sample t on per-subject deltas.

    Parameters
    ----------
    delta
        ``(n_subjects, n_voxels)`` array; the first ``n_first`` rows are the
        target group, the remainder the reference group.
    n_first
        number of leading target-group rows.

    Returns
    -------
    :class:`PooledTResult`.  ``valid`` is ``False`` wherever the data are
    non-finite or the pooled variance is zero; ``t`` / ``effect`` / ``se`` are
    ``NaN`` there.  A zero pooled variance is **invalid**, never a null result.
    """
    delta = np.asarray(delta, dtype=np.float64)
    if delta.ndim != 2:
        raise VoxelEngineError("delta must be a 2-D (n_subjects, n_voxels) array")
    n_subjects, n_voxels = delta.shape
    n_second = n_subjects - n_first
    if n_first < 2 or n_second < 2:
        raise VoxelEngineError(
            f"the pooled two-group delta test needs at least 2 observations per "
            f"group; got {n_first} / {n_second}"
        )
    df = n_first + n_second - 2

    finite = np.all(np.isfinite(delta), axis=0)
    first = delta[:n_first]
    second = delta[n_first:]
    mean_first = np.mean(first, axis=0)
    mean_second = np.mean(second, axis=0)
    var_first = np.var(first, axis=0, ddof=1)
    var_second = np.var(second, axis=0, ddof=1)
    pooled = ((n_first - 1) * var_first + (n_second - 1) * var_second) / df
    denom = np.sqrt(np.maximum(pooled, 0.0) * (1.0 / n_first + 1.0 / n_second))

    raw_effect = mean_first - mean_second
    valid = finite & np.isfinite(pooled) & (pooled > 0.0) & (denom > 0.0)

    effect = np.where(valid, raw_effect, np.nan)
    se = np.where(valid, denom, np.nan)
    t = np.full(n_voxels, np.nan, dtype=np.float64)
    with np.errstate(all="ignore"):
        t[valid] = raw_effect[valid] / denom[valid]
    return PooledTResult(t=t, effect=effect, se=se, df=int(df), valid=valid)


def _pooled_contrast_levels(
    contrast: ContrastSpec, group_variable: str
) -> tuple[str, str, float]:
    """Validate a contrast as a two-group difference and return its levels.

    The contrast must be **exactly two cells naming only the grouping
    variable**, with finite weights that sum to zero *and* have equal
    magnitude on the positive and the negative side (e.g. ``(+2, -2)`` or
    ``(+1, -1)``).  An unequal pair such as ``(+2, -1)`` is rejected: it is
    not a group difference and its statistic would not be interpretable.

    Returns ``(target_level, reference_level, weight)`` where ``weight`` is the
    positive magnitude.  The caller scales effect and standard error by the
    same factor and derives ``t = effect / se``, so the statistic is invariant
    to any zero-sum rescaling of the weights.
    """
    if contrast.covariate_weights:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} weights a covariate; the pooled two-group "
            "delta path supports only the grouping contrast"
        )
    if len(contrast.cells) != 2:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} must be exactly two group cells for the "
            f"pooled two-group delta path; got {len(contrast.cells)}"
        )
    target: str | None = None
    reference: str | None = None
    positive_weight: float | None = None
    negative_weight: float | None = None
    for levels, weight in contrast.cells:
        names = {variable for variable, _level in levels}
        if names != {group_variable}:
            raise VoxelEngineError(
                f"contrast {contrast.name!r} names {sorted(names)}; the pooled "
                f"two-group delta path supports only {group_variable!r}"
            )
        level = dict(levels)[group_variable]
        if not math.isfinite(weight):
            raise VoxelEngineError(
                f"contrast {contrast.name!r} has a non-finite cell weight {weight!r}"
            )
        if weight > 0:
            if positive_weight is not None:
                raise VoxelEngineError(
                    f"contrast {contrast.name!r} has two positive cells; exactly one "
                    "positive and one negative cell are required"
                )
            target, positive_weight = level, float(weight)
        elif weight < 0:
            if negative_weight is not None:
                raise VoxelEngineError(
                    f"contrast {contrast.name!r} has two negative cells; exactly one "
                    "positive and one negative cell are required"
                )
            reference, negative_weight = level, float(weight)
        else:
            raise VoxelEngineError(
                f"contrast {contrast.name!r} has a zero-weight cell"
            )
    if target is None or reference is None:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} must have exactly one positive and one "
            "negative cell"
        )
    assert positive_weight is not None and negative_weight is not None
    if target == reference:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} compares level {target!r} with itself"
        )
    scale = max(1.0, abs(positive_weight), abs(negative_weight))
    if abs(abs(positive_weight) - abs(negative_weight)) > _POOLED_WEIGHT_TOL * scale:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} cell weights {positive_weight!r} and "
            f"{negative_weight!r} do not have equal magnitude on the positive and "
            "the negative side; the pooled two-group path requires a balanced "
            "pair such as (+1, -1) or (+2, -2)"
        )
    total = positive_weight + negative_weight
    if abs(total) > _POOLED_WEIGHT_TOL * scale:
        raise VoxelEngineError(
            f"contrast {contrast.name!r} cell weights {positive_weight!r} and "
            f"{negative_weight!r} do not sum to zero (sum {total!r}); a pooled "
            "two-group comparison must be a zero-sum contrast"
        )
    return target, reference, positive_weight


def fit_pooled_delta_t_voxelwise(
    delta: np.ndarray,
    group_values: Sequence[str],
    grouping_levels: Sequence[str],
    group_variable: str,
    contrasts: Sequence[ContrastSpec],
) -> VoxelFitResult:
    """Voxelwise pooled two-group delta t for every named contrast."""
    delta = np.asarray(delta, dtype=np.float64)
    if delta.ndim != 2:
        raise VoxelEngineError("delta must be a 2-D (n_subjects, n_voxels) array")
    group_values = [str(value) for value in group_values]
    if len(group_values) != delta.shape[0]:
        raise VoxelEngineError(
            f"{len(group_values)} group label(s) for {delta.shape[0]} delta row(s)"
        )
    unknown = sorted(set(group_values) - set(grouping_levels))
    if unknown:
        raise VoxelEngineError(f"unknown grouping level(s) {unknown}")
    if len(set(grouping_levels)) != 2:
        raise VoxelEngineError(
            "the pooled two-group delta path requires exactly two grouping levels"
        )

    n_voxels = delta.shape[1]
    failure = {reason: np.zeros(n_voxels, dtype=bool) for reason in _FAILURE_REASONS}
    nonfinite = ~np.all(np.isfinite(delta), axis=0)
    failure["nonfinite_response"] = nonfinite

    results: list[ContrastResult] = []
    per_contrast_valid: list[np.ndarray] = []
    zero_variance = np.zeros(n_voxels, dtype=bool)
    contrast_weights: list[tuple[ContrastSpec, float]] = []
    shared_df: int | None = None
    for contrast in contrasts:
        target, reference, weight = _pooled_contrast_levels(contrast, group_variable)
        contrast_weights.append((contrast, weight))
        target_rows = [i for i, value in enumerate(group_values) if value == target]
        reference_rows = [i for i, value in enumerate(group_values) if value == reference]
        if len(target_rows) < 2 or len(reference_rows) < 2:
            raise VoxelEngineError(
                f"contrast {contrast.name!r}: group sizes "
                f"{len(target_rows)} / {len(reference_rows)}; at least 2 per group "
                "are required"
            )
        stacked = np.vstack([delta[target_rows], delta[reference_rows]])
        pooled = pooled_delta_t(stacked, len(target_rows))
        shared_df = pooled.df
        zero_variance |= ~pooled.valid & ~nonfinite

        effect = np.full(n_voxels, np.nan)
        se = np.full(n_voxels, np.nan)
        statistic = np.full(n_voxels, np.nan)
        z = np.full(n_voxels, np.nan)
        # The positive cell weight means "target larger than reference".  Both
        # the effect and the standard error are scaled by the SAME factor, and
        # the statistic is derived as ``effect / se`` -- never by multiplying a
        # pre-computed ``t``.  The statistic and the Z are therefore invariant
        # to any zero-sum rescaling of the weights ((+1, -1) and (+2, -2) give
        # the identical t and Z).
        effect[pooled.valid] = weight * pooled.effect[pooled.valid]
        se[pooled.valid] = abs(weight) * pooled.se[pooled.valid]
        with np.errstate(all="ignore"):
            ratio = effect[pooled.valid] / se[pooled.valid]
        statistic[pooled.valid] = ratio
        z[pooled.valid] = t_to_z(ratio, pooled.df)
        per_contrast_valid.append(pooled.valid)
        results.append(
            ContrastResult(
                name=contrast.name,
                kind=contrast.kind,
                interpretation=contrast.interpretation,
                statistic_name="pooled_t",
                effect=effect,
                se=se,
                statistic=statistic,
                z=z,
                valid=pooled.valid.copy(),
            )
        )

    valid_mask = np.logical_and.reduce(per_contrast_valid)
    failure["zero_variance"] = zero_variance
    failure_mask = ~valid_mask
    return VoxelFitResult(
        estimator="pooled_delta_t",
        n_rows=int(delta.shape[0]),
        n_voxels=int(n_voxels),
        contrasts=tuple(results),
        valid_mask=valid_mask,
        failure_mask=failure_mask,
        failure_reasons=failure,
        converged_mask=None,
        residual_df=shared_df,
        df_per_voxel=None,
        rank_per_voxel=None,
        metadata={
            "engine_version": ENGINE_VERSION,
            "estimator": "pooled_delta_t",
            "statistic": "pooled_t",
            "df_rule": "n1 + n2 - 2",
            "equal_variances": True,
            "welch": False,
            "residual_df": shared_df,
            "approximation_labels": ["parametric/analytic"],
            "statistic_conversion": {
                "from": "t",
                "to": "z",
                "method": "log-space Student survival -> normal inverse survival",
                "df": shared_df,
            },
            "n_rows": int(delta.shape[0]),
            "n_voxels": int(n_voxels),
            "n_valid": int(np.count_nonzero(valid_mask)),
            "n_invalid": int(n_voxels - np.count_nonzero(valid_mask)),
            "group_variable": group_variable,
            "grouping_levels": list(grouping_levels),
            "n_subjects_by_group": {
                level: int(sum(1 for value in group_values if value == level))
                for level in grouping_levels
            },
            "failure_counts": {
                reason: int(np.count_nonzero(mask))
                for reason, mask in sorted(failure.items())
                if np.count_nonzero(mask)
            },
            "failure_policy": "exclude_and_report",
            "contrast_weights": {
                contrast.name: float(weight) for contrast, weight in contrast_weights
            },
            "notes": [
                "A zero pooled variance is an INVALID voxel, never a null result.",
                "Group minimum is 2 per group; a smaller group is a hard error.",
                "Cell weights must be finite, sum to zero and have equal magnitude "
                "on the positive and the negative side.",
                "t is always derived as effect / se, so the statistic and the Z are "
                "invariant to any zero-sum rescaling of the weights: (+1, -1) and "
                "(+2, -2) give the identical t and Z.",
                "n_subjects_by_group counts analysis rows, which for the collapsed "
                "delta unit is exactly one row per subject.",
            ],
        },
    )


# ---------------------------------------------------------------------------
# OLS / ANCOVA
# ---------------------------------------------------------------------------


def _fit_ols_one(
    design: np.ndarray, y: np.ndarray
) -> tuple[np.ndarray, np.ndarray, int, int, str | None]:
    """Fit one voxel.  Returns ``(beta, cov, df, rank, failure_reason)``."""
    if not np.all(np.isfinite(y)):
        return np.empty(0), np.empty((0, 0)), 0, 0, "nonfinite_response"
    if _is_constant(y):
        return np.empty(0), np.empty((0, 0)), 0, 0, "constant_response"
    if not np.all(np.isfinite(design)):
        # a non-finite design entry is NOT a rank problem: report it as such
        return np.empty(0), np.empty((0, 0)), 0, 0, "nonfinite_design"
    inverse, rank = _svd_solve(design)
    if rank < design.shape[1]:
        return np.empty(0), np.empty((0, 0)), 0, rank, "rank_deficient"
    df = int(design.shape[0] - rank)
    if df < MIN_RESIDUAL_DF:
        return np.empty(0), np.empty((0, 0)), df, rank, "insufficient_df"
    beta = inverse @ y
    residual = y - design @ beta
    sigma2 = float(residual @ residual) / df
    if not math.isfinite(sigma2) or sigma2 <= 0.0:
        return np.empty(0), np.empty((0, 0)), df, rank, "zero_variance"
    cov = sigma2 * (inverse @ inverse.T)
    if not np.all(np.isfinite(beta)) or not np.all(np.isfinite(cov)):
        return np.empty(0), np.empty((0, 0)), df, rank, "nonfinite_estimate"
    return beta, cov, df, rank, None


def _ols_loop(
    design_builder,
    response: np.ndarray,
    contrast_matrix: np.ndarray,
    contrasts: Sequence[ContrastSpec],
    *,
    estimator: str,
    statistic_name: str,
) -> VoxelFitResult:
    n_rows, n_voxels = response.shape
    n_columns = contrast_matrix.shape[1]
    effect = np.full((len(contrasts), n_voxels), np.nan)
    se = np.full((len(contrasts), n_voxels), np.nan)
    statistic = np.full((len(contrasts), n_voxels), np.nan)
    z = np.full((len(contrasts), n_voxels), np.nan)
    valid = np.zeros(n_voxels, dtype=bool)
    failure = {reason: np.zeros(n_voxels, dtype=bool) for reason in _FAILURE_REASONS}
    rank_per_voxel = np.zeros(n_voxels, dtype=np.int64)
    df_per_voxel = np.zeros(n_voxels, dtype=np.int64)

    for voxel in range(n_voxels):
        design, reason = design_builder(voxel)
        if reason is not None:
            failure[reason][voxel] = True
            continue
        beta, cov, df, rank, reason = _fit_ols_one(design, response[:, voxel])
        rank_per_voxel[voxel] = int(rank)
        df_per_voxel[voxel] = int(df)
        if reason is not None:
            failure[reason][voxel] = True
            continue
        effects = contrast_matrix @ beta
        variances = np.einsum("ij,jk,ik->i", contrast_matrix, cov, contrast_matrix)
        standard_errors = np.sqrt(np.maximum(variances, 0.0))
        if np.any(~np.isfinite(standard_errors)) or np.any(standard_errors <= 0.0):
            failure["zero_variance"][voxel] = True
            continue
        t_values = effects / standard_errors
        if not np.all(np.isfinite(t_values)):
            failure["nonfinite_estimate"][voxel] = True
            continue
        effect[:, voxel] = effects
        se[:, voxel] = standard_errors
        statistic[:, voxel] = t_values
        z[:, voxel] = t_to_z(t_values, df)
        valid[voxel] = True

    results = tuple(
        ContrastResult(
            name=contrast.name,
            kind=contrast.kind,
            interpretation=contrast.interpretation,
            statistic_name=statistic_name,
            effect=effect[index],
            se=se[index],
            statistic=statistic[index],
            z=z[index],
            valid=valid.copy(),
        )
        for index, contrast in enumerate(contrasts)
    )
    return VoxelFitResult(
        estimator=estimator,
        n_rows=int(n_rows),
        n_voxels=int(n_voxels),
        contrasts=results,
        valid_mask=valid,
        failure_mask=~valid,
        failure_reasons=failure,
        converged_mask=None,
        residual_df=None,
        df_per_voxel=df_per_voxel,
        rank_per_voxel=rank_per_voxel,
        metadata={
            "engine_version": ENGINE_VERSION,
            "estimator": estimator,
            "statistic": statistic_name,
            "df_rule": "N - rank(design)",
            "df_is_per_voxel": True,
            "min_residual_df": MIN_RESIDUAL_DF,
            "rank_tolerance": RANK_TOL,
            "approximation_labels": ["parametric/analytic"],
            "statistic_conversion": {
                "from": "t",
                "to": "z",
                "method": "log-space Student survival -> normal inverse survival",
                "df_rule": "N - rank(design)",
            },
            "n_rows": int(n_rows),
            "n_columns": int(n_columns),
            "n_voxels": int(n_voxels),
            "n_valid": int(np.count_nonzero(valid)),
            "n_invalid": int(n_voxels - np.count_nonzero(valid)),
            "failure_counts": {
                reason: int(np.count_nonzero(mask))
                for reason, mask in sorted(failure.items())
                if np.count_nonzero(mask)
            },
            "failure_policy": "exclude_and_report",
            "notes": [
                "Rank, residual df, constant response and zero variance are "
                "re-checked at every voxel; an invalid voxel is masked and "
                "reported, never converted to t = 0 / p = 1.",
            ],
        },
    )


def fit_ols_voxelwise(
    design: np.ndarray,
    response: np.ndarray,
    contrasts: Sequence[ContrastSpec],
) -> VoxelFitResult:
    """Voxelwise OLS on a fixed design (``response`` is ``(n_rows, n_voxels)``)."""
    design = np.asarray(design, dtype=float)
    response = np.asarray(response, dtype=float)
    if design.ndim != 2 or response.ndim != 2:
        raise VoxelEngineError("design and response must both be 2-D")
    if design.shape[0] != response.shape[0]:
        raise VoxelEngineError(
            f"design has {design.shape[0]} row(s) but the response has "
            f"{response.shape[0]}"
        )
    contrast_matrix = _contrast_arrays(contrasts, design.shape[1])

    def builder(voxel: int):
        return design, None

    return _ols_loop(
        builder, response, contrast_matrix, contrasts, estimator="ols", statistic_name="ols_t"
    )


def fit_ancova_voxelwise(
    base_design: np.ndarray,
    response: np.ndarray,
    baseline_values: np.ndarray,
    baseline_columns: Sequence[BaselineColumn],
    contrasts: Sequence[ContrastSpec],
    *,
    standardization: str = "center",
) -> VoxelFitResult:
    """Voxelwise baseline-adjusted ANCOVA.

    ``base_design`` is the compiled design.  Every column listed in
    ``baseline_columns`` is **replaced at every voxel** by
    ``static_factor * standardized_baseline(voxel)``; the compile-time scalar
    baseline column is therefore never used as the regressor.  The declared
    centering / scaling policy is recomputed per voxel, and a constant,
    non-finite or rank-breaking baseline masks the voxel.
    """
    base_design = np.asarray(base_design, dtype=float)
    response = np.asarray(response, dtype=float)
    baseline_values = np.asarray(baseline_values, dtype=float)
    if base_design.ndim != 2 or response.ndim != 2 or baseline_values.ndim != 2:
        raise VoxelEngineError("design, response and baseline must all be 2-D")
    if not (
        base_design.shape[0] == response.shape[0] == baseline_values.shape[0]
    ):
        raise VoxelEngineError("design, response and baseline must share the row axis")
    if response.shape != baseline_values.shape:
        raise VoxelEngineError(
            "baseline_values must have the same shape as the response "
            f"({baseline_values.shape} vs {response.shape})"
        )
    if not baseline_columns:
        raise VoxelEngineError(
            "a baseline-adjusted ANCOVA needs at least one baseline design column"
        )
    contrast_matrix = _contrast_arrays(contrasts, base_design.shape[1])

    n_rows = base_design.shape[0]
    for column in baseline_columns:
        if column.static_factor.shape != (n_rows,):
            raise VoxelEngineError(
                f"baseline column {column.name!r} static factor has "
                f"{column.static_factor.shape[0]} row(s), expected {n_rows}"
            )
        if not 0 <= column.index < base_design.shape[1]:
            raise VoxelEngineError(
                f"baseline column {column.name!r} index {column.index} is out of range"
            )

    centers = np.full(response.shape[1], np.nan)
    scales = np.full(response.shape[1], np.nan)

    def builder(voxel: int):
        values = baseline_values[:, voxel]
        if not np.all(np.isfinite(values)):
            return None, "nonfinite_baseline"
        if _is_constant(values):
            return None, "constant_baseline"
        try:
            standardized, center, scale = standardize(values, standardization)
        except VoxelEngineError:
            return None, "constant_baseline"
        centers[voxel] = center
        scales[voxel] = scale
        design = base_design.copy()
        for column in baseline_columns:
            design[:, column.index] = column.static_factor * standardized
        return design, None

    result = _ols_loop(
        builder,
        response,
        contrast_matrix,
        contrasts,
        estimator="ancova",
        statistic_name="ols_t",
    )
    result.metadata.update(
        {
            "baseline_standardization": standardization,
            "baseline_rebuilt_per_voxel": True,
            "baseline_scalar_is_cohort_precheck_only": True,
            "baseline_design_columns": [column.name for column in baseline_columns],
            "baseline_center_min": (
                float(np.nanmin(centers)) if np.any(np.isfinite(centers)) else None
            ),
            "baseline_center_max": (
                float(np.nanmax(centers)) if np.any(np.isfinite(centers)) else None
            ),
            "baseline_scale_min": (
                float(np.nanmin(scales)) if np.any(np.isfinite(scales)) else None
            ),
            "baseline_scale_max": (
                float(np.nanmax(scales)) if np.any(np.isfinite(scales)) else None
            ),
        }
    )
    result.metadata["notes"] = list(result.metadata["notes"]) + [
        "The compiled scalar baseline column is a cohort pre-check only; the "
        "regressor is rebuilt from the per-voxel baseline map values and the "
        "centering / scaling is recomputed at every voxel.",
    ]
    return result


# ---------------------------------------------------------------------------
# MixedLM -- between-within degrees of freedom
# ---------------------------------------------------------------------------


def _column_varies_within_subject(
    column: np.ndarray, groups: Sequence[str]
) -> bool:
    """True when ``column`` is not constant within at least one subject."""
    by_subject: dict[str, list[float]] = {}
    for value, subject in zip(np.asarray(column, dtype=float), groups):
        by_subject.setdefault(str(subject), []).append(float(value))
    for values in by_subject.values():
        if len(values) < 2:
            continue
        spread = max(values) - min(values)
        if spread > CONSTANT_TOL * max(1.0, max(abs(v) for v in values)):
            return True
    return False


def mixedlm_column_scopes(
    design: np.ndarray,
    groups: Sequence[str],
    column_names: Sequence[str],
    design_column_specs: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """Classify every design column as ``between`` / ``within`` / ``interaction``.

    The numeric part is exact: a column is ``within`` when it varies inside at
    least one subject and ``between`` when it is constant within every subject
    (the intercept is therefore always ``between``).

    When the compiled ``design_column_specs`` are supplied, a column of kind
    ``interaction`` whose components mix a between-subject variable with a
    within-subject variable is classified ``interaction`` (the conservative
    class), because such a term carries both sources of information.  A
    component variable whose own main-effect column cannot be located is
    treated as *both* and therefore also yields ``interaction`` -- an unknown
    scope is never assumed to be the cheap one.
    """
    design = np.asarray(design, dtype=float)
    if design.ndim != 2:
        raise VoxelEngineError("design must be 2-D")
    if len(column_names) != design.shape[1]:
        raise VoxelEngineError("one column name per design column is required")
    if len(groups) != design.shape[0]:
        raise VoxelEngineError("one grouping label per design row is required")

    numeric: dict[str, str] = {
        str(name): (
            "within" if _column_varies_within_subject(design[:, index], groups) else "between"
        )
        for index, name in enumerate(column_names)
    }

    specs_by_name: dict[str, Mapping[str, Any]] = {}
    if design_column_specs:
        for entry in design_column_specs:
            name = entry.get("name")
            if isinstance(name, str):
                specs_by_name[name] = entry

    def _variable_scope(variable: str) -> set[str]:
        """Scope of a variable, from its own main-effect design column."""
        for entry in specs_by_name.values():
            if entry.get("kind") in ("treatment", "continuous") and list(
                entry.get("variables", ())
            ) == [variable]:
                return {numeric.get(str(entry.get("name")), "unknown")}
        return {"between", "within"}  # unknown -> conservative

    scopes: dict[str, str] = {}
    for name in column_names:
        key = str(name)
        entry = specs_by_name.get(key)
        if entry is not None and entry.get("kind") == "interaction":
            component_scopes: set[str] = set()
            for component in entry.get("components", ()):
                try:
                    _kind, variable, _level = component
                except (TypeError, ValueError):  # pragma: no cover - defensive
                    component_scopes |= {"between", "within"}
                    continue
                component_scopes |= _variable_scope(str(variable))
            if "between" in component_scopes and "within" in component_scopes:
                scopes[key] = "interaction"
                continue
        scopes[key] = numeric[key]
    return scopes


def mixedlm_contrast_df(
    design: np.ndarray,
    groups: Sequence[str],
    column_names: Sequence[str],
    contrasts: Sequence["ContrastSpec"],
    *,
    design_column_specs: Sequence[Mapping[str, Any]] | None = None,
    session_values: Sequence[str] | None = None,
    declared_sessions: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Explicit between-within degrees of freedom for every MixedLM contrast.

    Rule (:data:`MIXEDLM_DF_RULE`), for a random-intercept model:

    * ``p_between`` = number of design columns constant within every subject;
    * ``p_within``  = number of design columns that vary within a subject;
    * ``df_between = n_subjects_used - p_between``;
    * ``df_within  = n_rows_used - n_subjects_used - p_within``;

    where ``used`` counts **complete subjects only**.  A subject is complete
    when it contributes a row for every declared session; when the per-row
    session labels are not supplied the conservative fallback keeps only the
    subjects with the maximum observed row count.  Dropping an incomplete
    subject can only *lower* df, so the rule is conservative under imbalance
    and the counts are always reported.

    A contrast takes ``df_between`` when every non-zero weight sits on a
    between-subject column, ``df_within`` when every non-zero weight sits on a
    within-subject column, and ``min(df_between, df_within)`` when it mixes the
    two or touches a between x within interaction column.

    A non-positive df is a hard :class:`VoxelEngineError`: the contrast is not
    testable and must never be silently reported.
    """
    design = np.asarray(design, dtype=float)
    groups = [str(value) for value in groups]
    if design.ndim != 2:
        raise VoxelEngineError("design must be 2-D")
    if len(groups) != design.shape[0]:
        raise VoxelEngineError("one grouping label per design row is required")

    scopes = mixedlm_column_scopes(design, groups, column_names, design_column_specs)
    p_between = sum(1 for scope in scopes.values() if scope == "between")
    p_interaction = sum(1 for scope in scopes.values() if scope == "interaction")
    # A between x within interaction column still *varies within a subject*, so
    # it consumes a within-subject parameter even though a contrast that touches
    # it takes the conservative min() df.
    p_within = sum(1 for scope in scopes.values() if scope in ("within", "interaction"))

    rows_by_subject: dict[str, list[int]] = {}
    for index, subject in enumerate(groups):
        rows_by_subject.setdefault(subject, []).append(index)

    completeness_rule = "all_subjects"
    complete: set[str] = set(rows_by_subject)
    if session_values is not None:
        sessions = [str(value) for value in session_values]
        if len(sessions) != design.shape[0]:
            raise VoxelEngineError("one session label per design row is required")
        declared = (
            tuple(str(item) for item in declared_sessions)
            if declared_sessions
            else tuple(sorted(set(sessions)))
        )
        completeness_rule = "declared_session_pair_complete"
        per_subject_sessions: dict[str, set[str]] = {}
        for index, subject in enumerate(groups):
            per_subject_sessions.setdefault(subject, set()).add(sessions[index])
        complete = {
            subject
            for subject, present in per_subject_sessions.items()
            if set(declared) <= present
        }
    else:
        counts = [len(rows) for rows in rows_by_subject.values()]
        if counts:
            maximum = max(counts)
            if _has_unbalanced_row_counts(counts):
                completeness_rule = "maximum_row_count_fallback"
                complete = {
                    subject
                    for subject, rows in rows_by_subject.items()
                    if len(rows) == maximum
                }

    if not complete:
        raise VoxelEngineError(
            "no subject contributes a complete set of rows; the between-within "
            "degrees of freedom cannot be formed"
        )

    n_subjects_total = len(rows_by_subject)
    n_subjects_used = len(complete)
    n_rows_used = sum(len(rows_by_subject[subject]) for subject in complete)
    dropped = sorted(set(rows_by_subject) - complete)

    df_between = int(n_subjects_used - p_between)
    df_within = int(n_rows_used - n_subjects_used - p_within)

    per_contrast: dict[str, dict[str, Any]] = {}
    for contrast in contrasts:
        vector = np.asarray(contrast.vector, dtype=float)
        if vector.shape[0] != len(column_names):
            raise VoxelEngineError(
                f"contrast {contrast.name!r} has {vector.shape[0]} weight(s) for "
                f"{len(column_names)} design column(s)"
            )
        touched = [
            str(column_names[index])
            for index in range(len(column_names))
            if vector[index] != 0.0
        ]
        if not touched:
            raise VoxelEngineError(
                f"contrast {contrast.name!r} touches no design column; a "
                "degrees-of-freedom value cannot be assigned"
            )
        touched_scopes = {scopes[name] for name in touched}
        if "interaction" in touched_scopes or (
            "between" in touched_scopes and "within" in touched_scopes
        ):
            df_class = "interaction"
            df = min(df_between, df_within)
            rule = "min(df_between, df_within)"
        elif touched_scopes == {"between"}:
            df_class = "between"
            df = df_between
            rule = "n_subjects_used - p_between"
        else:
            df_class = "within"
            df = df_within
            rule = "n_rows_used - n_subjects_used - p_within"
        if int(df) <= 0:
            raise VoxelEngineError(
                f"contrast {contrast.name!r}: the between-within degrees of freedom "
                f"is {int(df)} ({df_class}, {rule}); df <= 0 is refused. "
                f"n_subjects_used={n_subjects_used}, n_rows_used={n_rows_used}, "
                f"p_between={p_between}, p_within={p_within}"
            )
        per_contrast[contrast.name] = {
            "df": int(df),
            "df_class": df_class,
            "df_rule": rule,
            "columns": touched,
            "column_scopes": {name: scopes[name] for name in touched},
        }

    return {
        "df_rule": MIXEDLM_DF_RULE,
        "completeness_rule": completeness_rule,
        "n_subjects_total": int(n_subjects_total),
        "n_subjects_used": int(n_subjects_used),
        "n_subjects_dropped_incomplete": int(len(dropped)),
        "dropped_subjects": dropped[:50],
        "n_rows_total": int(design.shape[0]),
        "n_rows_used": int(n_rows_used),
        "p_between": int(p_between),
        "p_within": int(p_within),
        "p_interaction": int(p_interaction),
        "df_between": int(df_between),
        "df_within": int(df_within),
        "column_scopes": dict(scopes),
        "per_contrast": per_contrast,
        "small_df_threshold": SMALL_DF_WARN,
    }


def _has_unbalanced_row_counts(counts: Sequence[int]) -> bool:
    """True when at least one subject contributes fewer rows than another."""
    values = [int(item) for item in counts]
    return bool(values) and min(values) < max(values)


# ---------------------------------------------------------------------------
# MixedLM -- single voxel fit with a recorded optimizer chain
# ---------------------------------------------------------------------------


def _reml_profile_loglik(
    y: np.ndarray,
    design: np.ndarray,
    groups: Sequence[str],
    lam: float,
) -> float | None:
    """Profiled REML log-likelihood of a random-intercept model at ratio ``lam``.

    ``lam`` is ``sigma2_random / sigma2_residual``.  The residual variance is
    profiled out, so this is a function of ``lam`` alone and the **same**
    objective is evaluated for the fitted ratio and for ``lam = 0`` (the
    zero-random-effect reference model).  Comparing two evaluations of one
    objective is what makes the boundary rule a property of the model rather
    than of an optimizer stopping point: no additive constant can differ
    between the two sides.

    For a random intercept the covariance is ``sigma2_e * (I + lam * G)`` with
    ``G`` the block indicator matrix, so ``(I + lam * G)^-1`` and its
    determinant are available in closed form block by block.

    Returns ``None`` when the objective cannot be evaluated (too few rows, a
    singular ``X' V^-1 X`` or a non-positive residual quadratic form); the
    caller then falls back to the conservative numeric boundary rule.
    """
    y = np.asarray(y, dtype=float)
    design = np.asarray(design, dtype=float)
    if design.ndim != 2:
        return None
    n_rows, n_columns = design.shape
    if n_rows <= n_columns:
        return None
    if not math.isfinite(lam) or lam < 0.0:
        return None

    blocks: dict[str, list[int]] = {}
    for index, label in enumerate(groups):
        blocks.setdefault(str(label), []).append(index)

    vinv_x = np.empty_like(design)
    vinv_y = np.empty_like(y)
    logdet_v = 0.0
    for indices in blocks.values():
        k = len(indices)
        factor = lam / (1.0 + k * lam)
        x_block = design[indices]
        y_block = y[indices]
        vinv_x[indices] = x_block - factor * x_block.sum(axis=0, keepdims=True)
        vinv_y[indices] = y_block - factor * y_block.sum()
        logdet_v += math.log(1.0 + k * lam)

    xt_vinv_x = design.T @ vinv_x
    sign, logdet_xt_vinv_x = np.linalg.slogdet(xt_vinv_x)
    if sign <= 0 or not math.isfinite(float(logdet_xt_vinv_x)):
        return None
    try:
        beta = np.linalg.solve(xt_vinv_x, design.T @ vinv_y)
    except np.linalg.LinAlgError:  # pragma: no cover - guarded by the slogdet
        return None
    residual = y - design @ beta

    quadratic = 0.0
    for indices in blocks.values():
        k = len(indices)
        factor = lam / (1.0 + k * lam)
        r_block = residual[indices]
        quadratic += float(r_block @ r_block) - factor * float(r_block.sum()) ** 2
    if not math.isfinite(quadratic) or quadratic <= 0.0:
        return None

    df = n_rows - n_columns
    sigma2 = quadratic / df
    return -0.5 * (
        df * math.log(2.0 * math.pi)
        + df * math.log(sigma2)
        + logdet_v
        + float(logdet_xt_vinv_x)
        + df
    )


def _zero_random_effect_loglik(
    y: np.ndarray, design: np.ndarray, groups: Sequence[str]
) -> float | None:
    """The reference objective evaluated at ``lam = 0`` (no random effect)."""
    return _reml_profile_loglik(y, design, groups, 0.0)


def _random_effect_ratio(result: Any) -> float | None:
    """``sigma2_random / sigma2_residual`` of a fitted ``statsmodels`` result."""
    unscaled = getattr(result, "cov_re_unscaled", None)
    if unscaled is not None:
        try:
            values = np.asarray(unscaled, dtype=float).ravel()
        except (TypeError, ValueError):  # pragma: no cover - defensive
            values = np.empty(0)
        if values.size and np.all(np.isfinite(values)):
            return float(np.max(values))
    cov_re = getattr(result, "cov_re", None)
    scale = getattr(result, "scale", None)
    if cov_re is None or scale is None:
        return None
    try:
        values = np.asarray(cov_re, dtype=float).ravel()
        scale_value = float(scale)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None
    if not values.size or not np.all(np.isfinite(values)):
        return None
    if not math.isfinite(scale_value) or scale_value <= 0.0:
        return None
    return float(np.max(values)) / scale_value


def _fit_mixedlm_one(
    y: np.ndarray,
    design: np.ndarray,
    groups: Sequence[str],
    column_names: Sequence[str],
    policy: MixedLMPolicy,
) -> MixedLMFit:
    """Fit one voxel with ``statsmodels.MixedLM`` over the recorded chain.

    This is the single seam a test monkeypatches to exercise non-convergence.

    Each optimizer in ``policy.methods`` is attempted in order and abandoned --
    moving to the next -- when it **raises**, **fails to converge** or returns
    a **non-finite** estimate.  The first method that produces a usable fit is
    accepted and recorded; the per-method attempts are returned so the caller
    can build the attempt / success / failure counts.

    Failure classification:

    ``optimizer_error``
        every optimizer in the chain raised.  An optimizer exception is an
        **optimizer** problem and is never reported as ``singular_fit``.
    ``nonconverged``
        the chain produced fits but none converged.
    ``singular_fit``
        a converged fit whose fixed-effect covariance step raised
        ``numpy.linalg.LinAlgError`` (a singular covariance matrix).
    ``boundary_fit``
        a converged, finite fit whose random-effect variance is numerically on
        the boundary **and** whose profiled REML log-likelihood (evaluated with
        :func:`_reml_profile_loglik` at the fitted variance ratio) does not beat
        the same objective evaluated at ratio ``0`` by more than
        :data:`BOUNDARY_LOGLIK_TOL`.
    ``nonfinite_estimate``
        a converged fit with a non-finite parameter or covariance.
    """
    import pandas as pd
    import statsmodels.api as sm

    frame = pd.DataFrame(np.asarray(design, dtype=float), columns=list(column_names))
    model = sm.MixedLM(
        np.asarray(y, dtype=float),
        frame,
        groups=list(groups),
    )

    attempts: list[dict[str, Any]] = []
    last_reason: str | None = None
    saw_nonconvergence = False
    saw_exception = False

    for method in policy.methods:
        try:
            result = model.fit(
                reml=policy.reml,
                method=method,
                maxiter=policy.maxiter,
                disp=False,
            )
        except Exception:  # noqa: BLE001 - any optimizer blow-up advances the chain
            saw_exception = True
            last_reason = "optimizer_error"
            attempts.append({"method": method, "status": "exception"})
            continue

        converged = bool(getattr(result, "converged", False))
        if not converged:
            saw_nonconvergence = True
            last_reason = "nonconverged"
            attempts.append({"method": method, "status": "nonconverged"})
            continue

        fe_params = np.asarray(result.fe_params, dtype=float)
        try:
            cov_frame = result.cov_params()
        except np.linalg.LinAlgError:
            last_reason = "singular_fit"
            attempts.append({"method": method, "status": "singular_covariance"})
            continue
        if hasattr(cov_frame, "loc"):
            fe_cov = np.asarray(
                cov_frame.loc[list(column_names), list(column_names)], dtype=float
            )
        else:  # pragma: no cover - statsmodels returns a frame for named exog
            fe_cov = np.asarray(cov_frame, dtype=float)[
                : len(column_names), : len(column_names)
            ]
        if not np.all(np.isfinite(fe_params)) or not np.all(np.isfinite(fe_cov)):
            last_reason = "nonfinite_estimate"
            attempts.append({"method": method, "status": "nonfinite"})
            continue

        # The boundary decision compares TWO EVALUATIONS OF ONE OBJECTIVE
        # (the profiled REML log-likelihood at the fitted ratio and at 0), so
        # no additive constant can differ between the two sides and the
        # verdict cannot depend on where an optimizer stopped.
        statsmodels_llf = getattr(result, "llf", None)
        statsmodels_llf_value = (
            float(statsmodels_llf)
            if statsmodels_llf is not None and math.isfinite(float(statsmodels_llf))
            else None
        )
        lam = _random_effect_ratio(result)
        null_loglik = _zero_random_effect_loglik(y, design, groups)
        loglik_value = (
            _reml_profile_loglik(y, design, groups, lam)
            if lam is not None
            else None
        )
        boundary = _is_boundary_fit(
            result, y, loglik=loglik_value, null_loglik=null_loglik
        )
        attempts.append(
            {
                "method": method,
                "status": "boundary" if boundary else "accepted",
            }
        )
        if boundary:
            # The model itself says there is no estimable random effect.  The
            # chain does NOT shop for another optimizer: doing so would let
            # the optimizer decide validity.
            return MixedLMFit(
                fe_params=np.empty(0),
                fe_cov=np.empty((0, 0)),
                converged=False,
                failure_reason="boundary_fit",
                method=method,
                loglik=loglik_value,
                null_loglik=null_loglik,
                boundary=True,
                attempts=tuple(attempts),
                statsmodels_llf=statsmodels_llf_value,
            )
        return MixedLMFit(
            fe_params=fe_params,
            fe_cov=fe_cov,
            converged=True,
            failure_reason=None,
            method=method,
            loglik=loglik_value,
            null_loglik=null_loglik,
            boundary=False,
            attempts=tuple(attempts),
            statsmodels_llf=statsmodels_llf_value,
        )

    if saw_nonconvergence and not saw_exception:
        reason = "nonconverged"
    elif saw_exception and not saw_nonconvergence:
        reason = "optimizer_error"
    else:
        reason = last_reason or "optimizer_error"
    return MixedLMFit(
        fe_params=np.empty(0),
        fe_cov=np.empty((0, 0)),
        converged=False,
        failure_reason=reason,
        method=None,
        loglik=None,
        null_loglik=None,
        boundary=False,
        attempts=tuple(attempts),
    )


def _random_effects_on_boundary(result: Any, y: np.ndarray) -> bool:
    """True when the fitted random-effect variance collapsed onto the boundary.

    This is the *numeric* half of the boundary rule: it is deterministic and
    independent of the warning filter.  A non-finite ``cov_re`` is **not** a
    boundary fit (the caller reports it as ``nonfinite_estimate`` instead).
    """
    cov_re = getattr(result, "cov_re", None)
    if cov_re is None:  # pragma: no cover - statsmodels always exposes cov_re
        return False
    try:
        values = np.asarray(cov_re, dtype=float).ravel()
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return False
    if values.size == 0 or not np.all(np.isfinite(values)):
        return False
    scale = max(1.0, float(np.var(np.asarray(y, dtype=float))))
    return bool(np.max(np.abs(values)) <= BOUNDARY_RE_TOL * scale)


def _is_boundary_fit(
    result: Any,
    y: np.ndarray,
    *,
    loglik: float | None,
    null_loglik: float | None,
) -> bool:
    """Deterministic, optimizer-independent boundary classification.

    A voxel is a boundary fit when **both** hold:

    1. the fitted random-effect variance is numerically on the boundary
       (:func:`_random_effects_on_boundary`); and
    2. the fitted (RE)ML log-likelihood does not exceed the zero-random-effect
       reference model by more than :data:`BOUNDARY_LOGLIK_TOL`.

    Condition 2 is what makes the rule a property of the *model* rather than of
    the point where an optimizer happened to stop.  ``loglik`` and
    ``null_loglik`` must be two evaluations of the **same** objective
    (:func:`_reml_profile_loglik`) at the fitted variance ratio and at ratio
    ``0``; comparing values from different conventions would make the rule
    meaningless.  When either value is unavailable the rule falls back to the
    conservative numeric condition alone (mask the voxel).
    """
    if not _random_effects_on_boundary(result, y):
        return False
    if loglik is None or null_loglik is None:
        return True
    return bool(float(loglik) - float(null_loglik) <= BOUNDARY_LOGLIK_TOL)


def fit_mixedlm_voxelwise(
    design: np.ndarray,
    response: np.ndarray,
    groups: Sequence[str],
    column_names: Sequence[str],
    contrasts: Sequence[ContrastSpec],
    *,
    policy: MixedLMPolicy | None = None,
    group_values: Sequence[str] | None = None,
    grouping_levels: Sequence[str] | None = None,
    group_variable: str | None = None,
    design_column_specs: Sequence[Mapping[str, Any]] | None = None,
    session_values: Sequence[str] | None = None,
    declared_sessions: Sequence[str] | None = None,
) -> VoxelFitResult:
    """Voxelwise ``statsmodels.MixedLM`` with a random subject intercept.

    Named fixed-effect contrasts are tested with a **Wald ratio** computed
    directly from the fixed-effect covariance.  The retained asymptotic normal
    reference (``statistic`` / ``z_asymptotic``) is reported but is **not** the
    map handed downstream: every contrast is referenced to a ``t`` distribution
    with the explicit between-within degrees of freedom from
    :func:`mixedlm_contrast_df`, and ``z`` is that df-corrected Z.

    ``groups`` holds the **random-effect** labels (the subject identifier), one
    per row.  ``group_values`` holds the **experimental** group label of each
    row; when supplied, ``metadata["n_subjects_by_group"]`` reports the actual
    number of distinct subjects per experimental group.  When it is omitted the
    key is ``None`` (never a ``{subject: 1}`` placeholder) and
    ``metadata["rows_per_subject"]`` is always reported.

    ``design_column_specs`` (from the compiled model) sharpens the interaction
    classification; ``session_values`` / ``declared_sessions`` make the
    complete-subject rule exact instead of falling back to the maximum
    row-count heuristic.
    """
    design = np.asarray(design, dtype=float)
    response = np.asarray(response, dtype=float)
    if design.ndim != 2 or response.ndim != 2:
        raise VoxelEngineError("design and response must both be 2-D")
    if design.shape[0] != response.shape[0]:
        raise VoxelEngineError("design and response must share the row axis")
    if len(groups) != design.shape[0]:
        raise VoxelEngineError("one random-effect grouping label per row is required")
    if len(column_names) != design.shape[1]:
        raise VoxelEngineError("one column name per design column is required")
    groups = [str(value) for value in groups]

    experimental_values: list[str] | None = None
    if group_values is not None:
        experimental_values = [str(value) for value in group_values]
        if len(experimental_values) != design.shape[0]:
            raise VoxelEngineError(
                f"{len(experimental_values)} experimental group label(s) for "
                f"{design.shape[0]} row(s)"
            )
        if grouping_levels is not None:
            unknown = sorted(set(experimental_values) - set(grouping_levels))
            if unknown:
                raise VoxelEngineError(f"unknown grouping level(s) {unknown}")

    policy = policy or MixedLMPolicy()
    contrast_matrix = _contrast_arrays(contrasts, design.shape[1])

    df_report = mixedlm_contrast_df(
        design,
        groups,
        column_names,
        contrasts,
        design_column_specs=design_column_specs,
        session_values=session_values,
        declared_sessions=declared_sessions,
    )

    n_rows, n_voxels = response.shape
    effect = np.full((len(contrasts), n_voxels), np.nan)
    se = np.full((len(contrasts), n_voxels), np.nan)
    statistic = np.full((len(contrasts), n_voxels), np.nan)
    z = np.full((len(contrasts), n_voxels), np.nan)
    z_asymptotic = np.full((len(contrasts), n_voxels), np.nan)
    valid = np.zeros(n_voxels, dtype=bool)
    converged = np.zeros(n_voxels, dtype=bool)
    method_code = np.full(n_voxels, -1, dtype=np.int64)
    failure = {reason: np.zeros(n_voxels, dtype=bool) for reason in _FAILURE_REASONS}

    method_codes = {name: index for index, name in enumerate(policy.methods)}
    attempts_count = {name: 0 for name in policy.methods}
    success_count = {name: 0 for name in policy.methods}
    failure_count = {name: 0 for name in policy.methods}

    for voxel in range(n_voxels):
        y = response[:, voxel]
        if not np.all(np.isfinite(y)):
            failure["nonfinite_response"][voxel] = True
            continue
        if _is_constant(y):
            failure["constant_response"][voxel] = True
            continue
        try:
            fit = _fit_mixedlm_one(y, design, groups, column_names, policy)
        except Exception:  # noqa: BLE001 - any fitter failure masks the voxel
            failure["fit_error"][voxel] = True
            continue
        if not isinstance(fit, MixedLMFit):
            # a monkeypatched seam may still return a bare 4-tuple
            fe_params, fe_cov, did_converge, reason = fit
            fit = MixedLMFit(
                fe_params=fe_params,
                fe_cov=fe_cov,
                converged=bool(did_converge),
                failure_reason=reason,
            )
        for attempt in fit.attempts:
            name = str(attempt.get("method", ""))
            if name in attempts_count:
                attempts_count[name] += 1
                if attempt.get("status") == "accepted":
                    success_count[name] += 1
                else:
                    failure_count[name] += 1
        if fit.failure_reason is not None:
            reason = fit.failure_reason
            if reason not in failure:  # pragma: no cover - defensive
                reason = "fit_error"
            failure[reason][voxel] = True
            continue
        converged[voxel] = bool(fit.converged)
        if fit.method is not None and fit.method in method_codes:
            method_code[voxel] = method_codes[fit.method]
        effects = contrast_matrix @ fit.fe_params
        variances = np.einsum("ij,jk,ik->i", contrast_matrix, fit.fe_cov, contrast_matrix)
        standard_errors = np.sqrt(np.maximum(variances, 0.0))
        if np.any(~np.isfinite(standard_errors)) or np.any(standard_errors <= 0.0):
            failure["zero_variance"][voxel] = True
            continue
        wald = effects / standard_errors
        if not np.all(np.isfinite(wald)):
            failure["nonfinite_estimate"][voxel] = True
            continue
        effect[:, voxel] = effects
        se[:, voxel] = standard_errors
        statistic[:, voxel] = wald
        z_asymptotic[:, voxel] = wald
        for index, contrast in enumerate(contrasts):
            z[index, voxel] = t_to_z(
                np.asarray([wald[index]], dtype=np.float64),
                df_report["per_contrast"][contrast.name]["df"],
            )[0]
        valid[voxel] = True

    results = tuple(
        ContrastResult(
            name=contrast.name,
            kind=contrast.kind,
            interpretation=contrast.interpretation,
            statistic_name=MIXEDLM_ASYMPTOTIC_STATISTIC,
            effect=effect[index],
            se=se[index],
            statistic=statistic[index],
            z=z[index],
            valid=valid.copy(),
            z_asymptotic=z_asymptotic[index].copy(),
            corrected_statistic_name=MIXEDLM_DOWNSTREAM_STATISTIC,
            corrected_statistic=statistic[index].copy(),
            df=int(df_report["per_contrast"][contrast.name]["df"]),
            df_class=str(df_report["per_contrast"][contrast.name]["df_class"]),
            df_rule=str(df_report["per_contrast"][contrast.name]["df_rule"]),
            z_map_statistic=MIXEDLM_DOWNSTREAM_STATISTIC,
        )
        for index, contrast in enumerate(contrasts)
    )

    # ``rows_per_subject`` is a property of the random-effect grouping (the
    # subject identifier).  ``n_subjects_by_group`` is a property of the
    # EXPERIMENTAL group and is only reported when the per-row experimental
    # labels were supplied; it is never a {subject: 1} placeholder.
    rows_per_subject: dict[str, int] = {}
    for label in groups:
        rows_per_subject[label] = rows_per_subject.get(label, 0) + 1

    subjects_by_group: dict[str, int] | None = None
    if experimental_values is not None:
        levels = (
            [str(level) for level in grouping_levels]
            if grouping_levels is not None
            else sorted(set(experimental_values))
        )
        subjects_by_group = {}
        for level in levels:
            subjects_by_group[level] = len(
                {
                    groups[index]
                    for index, value in enumerate(experimental_values)
                    if value == level
                }
            )

    small_df = sorted(
        name
        for name, entry in df_report["per_contrast"].items()
        if int(entry["df"]) < SMALL_DF_WARN
    )

    return VoxelFitResult(
        estimator="mixedlm",
        n_rows=int(n_rows),
        n_voxels=int(n_voxels),
        contrasts=results,
        valid_mask=valid,
        failure_mask=~valid,
        failure_reasons=failure,
        converged_mask=converged,
        residual_df=None,
        df_per_voxel=None,
        rank_per_voxel=None,
        optimizer_method_per_voxel=method_code,
        metadata={
            "engine_version": ENGINE_VERSION,
            "estimator": "mixedlm",
            "statistic": MIXEDLM_DOWNSTREAM_STATISTIC,
            "statistic_scope": (
                "downstream: this is the statistic behind the Z map handed to "
                "FDR / pTFCE"
            ),
            "retained_asymptotic_statistic": MIXEDLM_ASYMPTOTIC_STATISTIC,
            "retained_asymptotic_scope": (
                "retained for information only; never handed to inference"
            ),
            "distribution": (
                "t with an explicit between-within degrees-of-freedom value, "
                "converted to Z"
            ),
            "df_rule": MIXEDLM_DF_RULE,
            "t_to_z_applied": True,
            "t_to_z_scope": (
                f"the retained raw asymptotic Wald ratio "
                f"({MIXEDLM_ASYMPTOTIC_STATISTIC}) is referenced to a t "
                "distribution with the per-contrast between-within degrees of "
                f"freedom and converted to Z; that "
                f"{MIXEDLM_DOWNSTREAM_STATISTIC} Z -- never the raw "
                "asymptotic normal Z -- is the map handed to pTFCE / FDR"
            ),
            "asymptotic_fields_retained": True,
            "approximation_labels": [
                "parametric/analytic",
                "large-sample approximation (raw asymptotic Wald ratio retained)",
                "between-within degrees-of-freedom correction (approximate)",
                "RESEARCH ONLY / NOT CALIBRATED",
            ],
            "large_sample_warning": (
                f"The retained raw asymptotic Wald ratio "
                f"({MIXEDLM_ASYMPTOTIC_STATISTIC}) is anti-conservative in a "
                "small cohort. Every contrast is therefore additionally "
                "referenced to a t distribution with an explicit between-within "
                f"degrees-of-freedom value, producing the downstream "
                f"{MIXEDLM_DOWNSTREAM_STATISTIC} statistic; that correction is "
                "a documented approximation, not a Satterthwaite / "
                "Kenward-Roger exact solution, and it has NOT been calibrated "
                "on real-cohort-like data."
            ),
            "df_report": df_report,
            "small_df_contrasts": small_df,
            "small_df_threshold": SMALL_DF_WARN,
            "policy": policy.to_dict(),
            "optimizer_method_codes": {
                str(index): name for name, index in sorted(method_codes.items())
            },
            "optimizer_attempts": attempts_count,
            "optimizer_successes": success_count,
            "optimizer_failures": failure_count,
            "optimizer_method_used": {
                name: int(np.count_nonzero(method_code == index))
                for name, index in sorted(method_codes.items())
            },
            "boundary_rule": (
                "boundary_fit when the fitted random-effect variance is "
                "numerically on the boundary AND the profiled REML "
                "log-likelihood at the fitted variance ratio does not beat the "
                "same objective evaluated at ratio 0 by more than "
                f"{BOUNDARY_LOGLIK_TOL}"
            ),
            "boundary_is_optimizer_independent": True,
            "random_effects": {"kind": "subject_intercept"},
            "n_rows": int(n_rows),
            "n_columns": int(design.shape[1]),
            "n_subjects": len(set(groups)),
            "rows_per_subject": rows_per_subject,
            "n_rows_by_group": (
                {
                    level: int(
                        sum(1 for value in experimental_values if value == level)
                    )
                    for level in (
                        [str(item) for item in grouping_levels]
                        if grouping_levels is not None
                        else sorted(set(experimental_values))
                    )
                }
                if experimental_values is not None
                else None
            ),
            "group_variable": group_variable,
            "grouping_levels": (
                [str(item) for item in grouping_levels]
                if grouping_levels is not None
                else None
            ),
            "n_subjects_by_group": subjects_by_group,
            "n_subjects_by_group_available": experimental_values is not None,
            "n_voxels": int(n_voxels),
            "n_valid": int(np.count_nonzero(valid)),
            "n_invalid": int(n_voxels - np.count_nonzero(valid)),
            "n_converged": int(np.count_nonzero(converged)),
            "n_nonconverged": int(np.count_nonzero(failure["nonconverged"])),
            "n_optimizer_error": int(np.count_nonzero(failure["optimizer_error"])),
            "n_singular_fit": int(np.count_nonzero(failure["singular_fit"])),
            "n_boundary_fit": int(np.count_nonzero(failure["boundary_fit"])),
            "n_fit_error": int(np.count_nonzero(failure["fit_error"])),
            "failure_counts": {
                reason: int(np.count_nonzero(mask))
                for reason, mask in sorted(failure.items())
                if np.count_nonzero(mask)
            },
            "failure_policy": "exclude_and_report",
            "notes": [
                "A voxel whose MixedLM fit fails to converge, raises or returns "
                "a non-finite estimate is masked and reported; it is never "
                "converted to t = 0 / p = 1.",
                "An optimizer exception is optimizer_error, never singular_fit; "
                "singular_fit is reserved for a singular fixed-effect covariance "
                "at the covariance step.",
                "The optimizer is a recorded fallback chain; the method that "
                "produced each accepted fit is recorded per voxel and the "
                "per-method attempt / success / failure counts are reported.",
                "Boundary classification is likelihood based and therefore a "
                "property of the fitted model, not of the optimizer stopping "
                "point; the chain never shops for a non-boundary optimizer.",
                f"The {MIXEDLM_DOWNSTREAM_STATISTIC} Z is the map handed to "
                f"pTFCE / FDR; the retained {MIXEDLM_ASYMPTOTIC_STATISTIC} is "
                "never used downstream.",
                "n_subjects_by_group counts distinct SUBJECTS per experimental "
                "group; it is None when the per-row experimental labels were not "
                "supplied. rows_per_subject always reports the random-effect "
                "grouping (the subject identifier).",
            ],
        },
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def run_estimator(
    estimator: str,
    *,
    contrasts: Sequence[ContrastSpec],
    response: np.ndarray | None = None,
    design: np.ndarray | None = None,
    column_names: Sequence[str] | None = None,
    groups: Sequence[str] | None = None,
    baseline_values: np.ndarray | None = None,
    baseline_columns: Sequence[BaselineColumn] | None = None,
    baseline_standardization: str = "center",
    group_values: Sequence[str] | None = None,
    grouping_levels: Sequence[str] | None = None,
    group_variable: str | None = None,
    policy: MixedLMPolicy | None = None,
    design_column_specs: Sequence[Mapping[str, Any]] | None = None,
    session_values: Sequence[str] | None = None,
    declared_sessions: Sequence[str] | None = None,
) -> VoxelFitResult:
    """Dispatch to the estimator implementation.  Fails closed on a mismatch."""
    if estimator == "ols":
        if design is None or response is None:
            raise VoxelEngineError("ols requires design and response")
        return fit_ols_voxelwise(design, response, contrasts)
    if estimator == "ancova":
        if design is None or response is None or baseline_values is None:
            raise VoxelEngineError(
                "ancova requires design, response and per-voxel baseline values"
            )
        if not baseline_columns:
            raise VoxelEngineError("ancova requires the baseline column specs")
        return fit_ancova_voxelwise(
            design,
            response,
            baseline_values,
            baseline_columns,
            contrasts,
            standardization=baseline_standardization,
        )
    if estimator == "pooled_delta_t":
        if response is None:
            raise VoxelEngineError("pooled_delta_t requires the delta response")
        if group_values is None or grouping_levels is None or group_variable is None:
            raise VoxelEngineError(
                "pooled_delta_t requires group_values, grouping_levels and "
                "group_variable"
            )
        return fit_pooled_delta_t_voxelwise(
            response, group_values, grouping_levels, group_variable, contrasts
        )
    if estimator == "mixedlm":
        if design is None or response is None or groups is None or column_names is None:
            raise VoxelEngineError(
                "mixedlm requires design, response, groups and column_names"
            )
        return fit_mixedlm_voxelwise(
            design,
            response,
            groups,
            column_names,
            contrasts,
            policy=policy,
            group_values=group_values,
            grouping_levels=grouping_levels,
            group_variable=group_variable,
            design_column_specs=design_column_specs,
            session_values=session_values,
            declared_sessions=declared_sessions,
        )
    raise VoxelEngineError(f"unsupported estimator {estimator!r}")
