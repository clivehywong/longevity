"""Pure, versioned group-analysis model specification and compiler.

Stage 1 of the customizable group-analysis model builder.  This module is the
*safe foundation only*:

* no Streamlit, no NIfTI, no HPC, no subprocess, no fitters;
* no ``statsmodels`` / ``patsy`` import -- fixed-effect coding is done here so
  that column names, reference levels and contrast vectors are explicit and
  deterministic;
* nothing here ever fits a model, writes a file or touches real data.

What it does provide:

* :class:`ModelSpec` -- a versioned, structured description of a group model
  (response unit, identifiers, grouping factor, main effects, structured
  interaction pairs, continuous covariates, categorical nuisances, an optional
  baseline covariate, a random subject intercept, an estimator, named
  structured contrasts and an inference method).
* :class:`CompiledModel` -- the compiled artefact: exact analysis rows with
  participant / session / map identifiers, the named design matrix, contrast
  vectors with a worded sign interpretation, reference levels, cohort counts,
  an explicit exclusion report, rank / conditioning / collinearity
  diagnostics, contrast estimability, deterministic hashes and canonical JSON.

Fail-closed rules implemented here (all of them produce actionable diagnostics
rather than silent fallbacks):

* missing values **exclude** rows / subjects and are reported; there is no
  mean / mode imputation anywhere in this module;
* duplicate participant/session rows, duplicate map ids, unknown sessions,
  invalid factor levels, constant covariates, rank deficiency and
  non-estimable contrasts are errors;
* unsupported estimator / response / inference combinations are errors;
* a random subject intercept is *required* for a session MixedLM and rejected
  where it is meaningless;
* after collapsing to ``delta`` or ``subject_mean`` a session/time main effect
  and any ``group:session`` interaction are rejected with an actionable
  message -- use a long-format session MixedLM instead.

Baseline-adjusted ANCOVA
------------------------
``response_unit="delta"`` with ``estimator="ancova"`` compiles the design
``change ~ group + baseline + age`` (plus any prespecified nuisance terms),
where ``change = post - pre`` and ``baseline`` is the *same subject's*
pre-session measure.  The adjusted group coefficient of that model is
numerically identical to the adjusted group coefficient of
``post ~ group + baseline + age`` because the two designs share the same
predictor columns and the two responses differ by exactly the baseline column,
which is itself in the design.  This module records that equivalence as a
documented property; it does **not** claim that the baseline-adjusted model is
universally more powerful.

**The compiled baseline scalar is a cohort pre-check only.**  It is read from
the *table* column named by ``BaselineCovariate.name`` so that the compiler can
reject a cohort whose baseline is missing, non-numeric or constant.  A
voxelwise engine must **never** use that scalar column as the actual baseline
regressor.  At every voxel the engine has to

1. load the baseline values from ``baseline_map_id`` (the pre-session map of
   the *same* subject, on the *same* grid as ``map_id_pre`` / ``map_id_post``);
2. rebuild the baseline design column(s) from those per-voxel values;
3. recompute the centering / scaling implied by
   ``BaselineCovariate.standardization`` **per voxel** (the compiled
   ``covariate_transforms`` centre / scale describe the table scalars, not the
   voxelwise maps);
4. re-check rank, constant columns and collinearity **per voxel** and mask the
   voxels whose baseline is constant, non-finite or rank deficient.

``CompiledModel.diagnostics`` therefore carries
``baseline_scalar_is_cohort_precheck_only = True`` together with the
``baseline_design_columns`` / ``baseline_column_specs`` a voxelwise engine
needs to rebuild the columns.  See
``neuconn_app/utils/group_voxel_model_engine.py``.

Single-wave subjects and subject-level covariates
-------------------------------------------------
For ``response_unit="session"`` a subject that only has one of the two declared
sessions is **not** excluded merely because the other wave is absent; a
long-format MixedLM handles unbalanced repeated measures.  The missing session
is recorded separately (``missing_session_retained`` warning plus
``cohort_counts["single_wave_subjects"]``).

* A **subject-level** covariate (a ``ContinuousCovariate`` with
  ``subject_constant=True`` and ``temporal_scope != "delta"``, or a
  ``CategoricalNuisance`` with ``temporal_scope="subject_mean"``) may take its
  value from **any available row** of that subject.  A blank on one row but a
  value on another row uses the available value and emits the explicit
  ``covariate_from_available_session`` warning; a blank on **every** row
  excludes the subject.
* A non-constant ``subject_mean`` / ``delta`` scoped covariate still needs both
  sessions, because the mean / change cannot be formed from one wave.
* ``response_unit="delta"`` and ``response_unit="subject_mean"`` still require
  **both** sessions; the collapsed units exclude a single-wave subject with the
  ``missing_session`` exclusion record.

Sign conventions
----------------
Every structured contrast is expressed as weights over *cells* (factor level
combinations) plus optional weights over continuous covariate slopes.  Cell
weights must sum to zero, which makes the contrast invariant to the intercept
and makes the sign unambiguous: positive values mean the ``+1`` cells are
larger than the ``-1`` cells.  With the canonical factories this gives exactly
``post - pre`` for a session contrast and ``Walking - Control`` for a group
contrast.  The level order inside a cell is semantically irrelevant, so
duplicate-cell detection uses a normalised key.

Inference paths
---------------
``inference="ptfce"`` is representable (never executed here) for

* ``mixedlm`` -- ``voxelwise_mixedlm_wald_ratio_df_corrected`` (strict
  convergence mask);
* ``ancova`` -- ``voxelwise_ancova_t_to_z`` with ``df = N - rank(design)``;
* ``pooled_delta_t`` -- ``validated_two_group_delta``, a **pooled**
  (equal-variance) independent t with ``df = n1 + n2 - 2``, never Welch.

Plain ``ols`` has no pTFCE path.

Privacy
-------
No real subject identifiers, no filesystem paths and no study data appear in
this module or in its tests.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_ESTIMABILITY_TOL",
    "HIGH_CONDITION_NUMBER_WARN",
    "SMALL_RESIDUAL_DF_WARN",
    "SAFE_NAME_PATTERN",
    "validate_safe_name",
    "RESPONSE_UNITS",
    "ESTIMATORS",
    "INFERENCE_METHODS",
    "TEMPORAL_SCOPES",
    "STANDARDIZATIONS",
    "CONTRAST_KINDS",
    "GroupModelError",
    "ModelSpecError",
    "ModelCompileError",
    "Diagnostic",
    "Identifiers",
    "GroupingFactor",
    "ContinuousCovariate",
    "CategoricalNuisance",
    "BaselineCovariate",
    "InteractionTerm",
    "RandomIntercept",
    "CellWeight",
    "Contrast",
    "ModelSpec",
    "CompiledContrast",
    "ExclusionRecord",
    "CompiledModel",
    "compile_model",
    "compile_model_strict",
    "canonical_json",
    "group_contrast",
    "session_contrast",
    "interaction_contrast",
    "covariate_contrast",
    "custom_contrast",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Version of the spec / compiled-model schema.  Unknown versions are rejected.
SCHEMA_VERSION = "group-model-spec/1"

#: Relative tolerance used for the row-space estimability projection.
DEFAULT_ESTIMABILITY_TOL = 1e-8

_RANK_TOL = 1e-10
_ZERO_TOL = 1e-12
_ZERO_SUM_TOL = 1e-9

#: Practical (non-fatal) warning thresholds.  These never replace the exact
#: rank / non-estimable errors; they only flag a design whose numerics are
#: uncomfortable so that the run is reported honestly.
#:
#: ``HIGH_CONDITION_NUMBER_WARN``
#:     condition number of the full-rank design above which a
#:     ``high_condition_number`` warning is emitted.  At 1e4 a double-precision
#:     least-squares solve loses roughly four significant digits.
#: ``SMALL_RESIDUAL_DF_WARN``
#:     residual degrees of freedom strictly below which a ``small_residual_df``
#:     warning is emitted (OLS / ANCOVA ``N - rank``, pooled delta
#:     ``n1 + n2 - 2``).  MixedLM uses an asymptotic Wald-Z and has no residual
#:     degrees of freedom, so it is never flagged here.
#:
#:     The threshold is **20**, not 10.  A two-wave cohort of roughly forty
#:     subjects loses one degree of freedom per design column; a design that
#:     adds a group factor, a session factor, an interaction and two nuisance
#:     terms already sits in the low thirties, so anything below 20 means the
#:     t reference distribution is being driven by a handful of observations
#:     and the resulting Z conversion (and any downstream GRF / pTFCE
#:     threshold) should be read with caution.  The warning is advisory only:
#:     it never replaces the exact rank / non-estimability errors.
HIGH_CONDITION_NUMBER_WARN = 1.0e4
SMALL_RESIDUAL_DF_WARN = 20

#: A contrast name becomes a directory name under ``model_outputs/`` and
#: ``ptfce_outputs/``.  It must therefore be a safe single path component: the
#: first character is ``A-Za-z0-9`` (so a name can never start with a dot or a
#: separator) and the remainder may add ``_``, ``.`` and ``-``.  This rejects
#: ``../escape``, ``a/b``, ``.hidden`` and any absolute path.
SAFE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def validate_safe_name(value: Any, path: str) -> str:
    """Return ``value`` when it is a safe single path component.

    Raises :class:`ModelSpecError` (a ``ValueError``) otherwise, so a
    traversal attempt is rejected before anything is written to disk.
    """
    if not isinstance(value, str) or not value:
        raise ModelSpecError(f"{path} must be a non-empty string")
    if not SAFE_NAME_PATTERN.fullmatch(value):
        raise ModelSpecError(
            f"{path} {value!r} is not a safe path component; it must match "
            f"{SAFE_NAME_PATTERN.pattern} (first character A-Za-z0-9, then "
            "A-Za-z0-9_.- only; no leading dot, no path separator, no traversal)"
        )
    return value

RESPONSE_UNITS = ("session", "delta", "subject_mean")
ESTIMATORS = ("mixedlm", "ols", "ancova", "pooled_delta_t")
INFERENCE_METHODS = ("none", "fdr", "ptfce")
TEMPORAL_SCOPES = ("session", "subject_mean", "delta")
STANDARDIZATIONS = ("none", "center", "zscore")
CONTRAST_KINDS = ("group", "session", "interaction", "covariate", "custom")

#: Name of the intercept design column.  Reserved: no variable may use it.
RESERVED_DESIGN_COLUMN = "intercept"

#: Columns the compiler adds to the analysis table.  Reserved as variable names.
RESERVED_OUTPUT_COLUMNS = ("map_id_pre", "map_id_post", "baseline_map_id")

#: estimator -> supported response units
SUPPORTED_ESTIMATOR_RESPONSE: dict[str, tuple[str, ...]] = {
    "mixedlm": ("session",),
    "ols": ("session", "delta", "subject_mean"),
    "ancova": ("delta",),
    "pooled_delta_t": ("delta",),
}

#: estimator -> supported inference methods
#:
#: pTFCE is available for
#:
#: * ``mixedlm``  -- voxelwise ``wald_ratio_df_corrected``
#:   (``voxelwise_mixedlm_wald_ratio_df_corrected``);
#: * ``ancova``   -- voxelwise baseline-adjusted t converted to Z with
#:   ``df = N - rank(design)`` (``voxelwise_ancova_t_to_z``);
#: * ``pooled_delta_t`` -- the already validated two-group delta
#:   (``validated_two_group_delta``).
#:
#: Plain ``ols`` has no validated pTFCE input and stays without pTFCE.
SUPPORTED_ESTIMATOR_INFERENCE: dict[str, tuple[str, ...]] = {
    "mixedlm": ("none", "fdr", "ptfce"),
    "ols": ("none", "fdr"),
    "ancova": ("none", "fdr", "ptfce"),
    "pooled_delta_t": ("none", "fdr", "ptfce"),
}

#: Response units that collapse the two sessions into one row per subject.
COLLAPSED_RESPONSE_UNITS = ("delta", "subject_mean")


# ---------------------------------------------------------------------------
# Errors and diagnostics
# ---------------------------------------------------------------------------


class GroupModelError(ValueError):
    """Base class for every error raised by this module.

    It derives from :class:`ValueError` so that a malformed payload coming from
    JSON / YAML parsing surfaces as an ordinary, actionable ``ValueError``.
    """


class ModelSpecError(GroupModelError):
    """Raised for structural spec problems (schema, unknown keys, enums)."""


class ModelCompileError(GroupModelError):
    """Raised by :func:`compile_model_strict` when compilation produced errors."""

    def __init__(self, diagnostics: Sequence["Diagnostic"]) -> None:
        self.diagnostics = tuple(diagnostics)
        text = "; ".join(f"[{d.code}] {d.message}" for d in self.diagnostics)
        super().__init__(text or "model compilation failed")


@dataclass(frozen=True)
class Diagnostic:
    """One actionable compile diagnostic."""

    code: str
    message: str
    context: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "context": list(self.context),
        }


class _Diagnostics:
    def __init__(self) -> None:
        self.errors: list[Diagnostic] = []
        self.warnings: list[Diagnostic] = []

    def error(self, code: str, message: str, context: Iterable[str] = ()) -> None:
        self.errors.append(Diagnostic(code, message, tuple(context)))

    def warn(self, code: str, message: str, context: Iterable[str] = ()) -> None:
        self.warnings.append(Diagnostic(code, message, tuple(context)))


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _require_text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelSpecError(f"{path} must be a non-empty string")
    return value


def _require_choice(value: Any, choices: Sequence[str], path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ModelSpecError(
            f"{path} must be one of {list(choices)}; got {value!r}"
        )
    return value


def _require_finite(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
        raise ModelSpecError(f"{path} must be a finite number; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ModelSpecError(f"{path} must be a finite number; got {value!r}")
    return out


def _require_str_tuple(value: Any, path: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ModelSpecError(f"{path} must be a list of strings")
    out: list[str] = []
    for index, item in enumerate(value):
        out.append(_require_text(item, f"{path}[{index}]"))
    if not out and not allow_empty:
        raise ModelSpecError(f"{path} must not be empty")
    if len(set(out)) != len(out):
        raise ModelSpecError(f"{path} must not contain duplicates: {out}")
    return tuple(out)


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ModelSpecError(f"{path} must be an object/mapping")
    for key in value:
        if not isinstance(key, str):
            raise ModelSpecError(f"{path} keys must be strings; got {key!r}")
    return value


def _require_sequence(value: Any, path: str) -> list[Any]:
    """Return ``value`` as a list, rejecting anything that is not a JSON array.

    ``from_dict`` must validate container *types* before coercing.  Without
    this guard ``tuple("ab")`` silently becomes ``("a", "b")`` and a two
    character string is accepted as a two element list.
    """
    if isinstance(value, (str, bytes)) or isinstance(value, Mapping):
        raise ModelSpecError(
            f"{path} must be a JSON array/list of items; got "
            f"{type(value).__name__} {value!r}"
        )
    if not isinstance(value, (list, tuple)):
        raise ModelSpecError(
            f"{path} must be a JSON array/list of items; got {type(value).__name__}"
        )
    return list(value)


def _require_pair(value: Any, path: str) -> tuple[Any, Any]:
    """Return a two element ``[a, b]`` pair, rejecting strings and other types."""
    if isinstance(value, (str, bytes)) or isinstance(value, Mapping):
        raise ModelSpecError(
            f"{path} must be a two element [a, b] pair; got "
            f"{type(value).__name__} {value!r}"
        )
    if not isinstance(value, (list, tuple)):
        raise ModelSpecError(
            f"{path} must be a two element [a, b] pair; got {type(value).__name__}"
        )
    items = list(value)
    if len(items) != 2:
        raise ModelSpecError(
            f"{path} must be a two element [a, b] pair; got {len(items)} item(s)"
        )
    return items[0], items[1]


def _reject_unknown_keys(
    mapping: Mapping[str, Any], allowed: Sequence[str], required: Sequence[str], path: str
) -> None:
    unknown = sorted(set(mapping) - set(allowed))
    if unknown:
        raise ModelSpecError(
            f"{path} contains unknown key(s) {unknown}; allowed keys are {sorted(allowed)}"
        )
    missing = sorted(set(required) - set(mapping))
    if missing:
        raise ModelSpecError(f"{path} is missing required key(s) {missing}")


def _is_missing(value: Any) -> bool:
    """True for NaN / inf / blank / null values (never imputed)."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (bool, np.bool_)):
        return False
    if isinstance(value, (int, np.integer)):
        return False
    if isinstance(value, (float, np.floating)):
        return not math.isfinite(float(value))
    try:
        result = pd.isna(value)
    except (TypeError, ValueError):
        return False
    if isinstance(result, bool):
        return result
    return False


def _as_text(value: Any) -> str:
    return str(value).strip()


def _as_float(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("boolean is not a numeric covariate value")
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value)
    if isinstance(value, str):
        return float(value.strip())
    raise ValueError(f"cannot read {value!r} as a number")


def _jsonable(value: Any) -> Any:
    """Convert to plain JSON-safe Python types (floats stay floats)."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value)
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_jsonable(v) for v in value.tolist()]
    if isinstance(value, pd.DataFrame):
        return [_jsonable(rec) for rec in value.to_dict(orient="records")]
    if isinstance(value, pd.Series):
        return [_jsonable(v) for v in value.tolist()]
    return str(value)


def _canonical(value: Any) -> Any:
    """Canonical form: floats become fixed-format strings, keys sorted later."""
    plain = _jsonable(value)
    if isinstance(plain, float):
        return f"{plain:.12g}"
    if isinstance(plain, Mapping):
        return {str(k): _canonical(v) for k, v in plain.items()}
    if isinstance(plain, list):
        return [_canonical(v) for v in plain]
    return plain


def canonical_json(value: Any) -> str:
    """Deterministic canonical JSON for hashing and round-tripping.

    Floats are rendered with a fixed ``%.12g`` format and keys are sorted, so
    the result never depends on dictionary ordering or on platform float
    repr differences.
    """
    return json.dumps(
        _canonical(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Spec dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Identifiers:
    """Subject / session / map identifier columns and the ordered session pair."""

    subject: str
    session: str
    map_id: str
    session_pair: tuple[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "subject", _require_text(self.subject, "identifiers.subject"))
        object.__setattr__(self, "session", _require_text(self.session, "identifiers.session"))
        object.__setattr__(self, "map_id", _require_text(self.map_id, "identifiers.map_id"))
        pair = _require_str_tuple(self.session_pair, "identifiers.session_pair")
        if len(pair) != 2:
            raise ModelSpecError(
                "identifiers.session_pair must contain exactly two ordered labels "
                "(pre, post)"
            )
        object.__setattr__(self, "session_pair", pair)
        names = (self.subject, self.session, self.map_id)
        if len(set(names)) != 3:
            raise ModelSpecError(
                f"identifiers.subject/session/map_id must be distinct; got {names}"
            )

    @property
    def pre_session(self) -> str:
        return self.session_pair[0]

    @property
    def post_session(self) -> str:
        return self.session_pair[1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "session": self.session,
            "map_id": self.map_id,
            "session_pair": list(self.session_pair),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str = "identifiers") -> "Identifiers":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(
            mapping,
            ("subject", "session", "map_id", "session_pair"),
            ("subject", "session", "map_id", "session_pair"),
            path,
        )
        return cls(
            subject=mapping["subject"],
            session=mapping["session"],
            map_id=mapping["map_id"],
            session_pair=tuple(
                _require_sequence(mapping["session_pair"], f"{path}.session_pair")
            ),
        )


@dataclass(frozen=True)
class GroupingFactor:
    """Grouping factor with explicit levels and explicit reference level."""

    variable: str
    levels: tuple[str, ...]
    reference: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "variable", _require_text(self.variable, "grouping.variable"))
        levels = _require_str_tuple(self.levels, "grouping.levels")
        object.__setattr__(self, "levels", levels)
        reference = _require_text(self.reference, "grouping.reference")
        if reference not in levels:
            raise ModelSpecError(
                f"grouping.reference {reference!r} must be one of grouping.levels {list(levels)}"
            )
        object.__setattr__(self, "reference", reference)
        if len(levels) < 2:
            raise ModelSpecError("grouping.levels must declare at least two levels")

    def to_dict(self) -> dict[str, Any]:
        return {
            "variable": self.variable,
            "levels": list(self.levels),
            "reference": self.reference,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str = "grouping") -> "GroupingFactor":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(
            mapping, ("variable", "levels", "reference"), ("variable", "levels", "reference"), path
        )
        return cls(
            variable=mapping["variable"],
            levels=tuple(_require_sequence(mapping["levels"], f"{path}.levels")),
            reference=mapping["reference"],
        )


@dataclass(frozen=True)
class ContinuousCovariate:
    """Continuous covariate / nuisance with a centering + scaling policy.

    ``temporal_scope``:

    ``session``
        the value is taken per analysis row and may vary within a subject;
    ``subject_mean``
        the per-subject mean over the declared session pair;
    ``delta``
        the per-subject ``post - pre`` change.

    ``subject_constant`` additionally *validates* that the raw values are
    identical within a subject (a subject-level covariate must not drift).
    """

    name: str
    standardization: str = "center"
    temporal_scope: str = "session"
    subject_constant: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _require_text(self.name, "continuous_covariates.name"))
        object.__setattr__(
            self,
            "standardization",
            _require_choice(
                self.standardization, STANDARDIZATIONS, f"continuous_covariates[{self.name}].standardization"
            ),
        )
        object.__setattr__(
            self,
            "temporal_scope",
            _require_choice(
                self.temporal_scope, TEMPORAL_SCOPES, f"continuous_covariates[{self.name}].temporal_scope"
            ),
        )
        if not isinstance(self.subject_constant, bool):
            raise ModelSpecError(
                f"continuous_covariates[{self.name}].subject_constant must be a boolean"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "standardization": self.standardization,
            "temporal_scope": self.temporal_scope,
            "subject_constant": self.subject_constant,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str) -> "ContinuousCovariate":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(
            mapping,
            ("name", "standardization", "temporal_scope", "subject_constant"),
            ("name",),
            path,
        )
        return cls(
            name=mapping["name"],
            standardization=mapping.get("standardization", "center"),
            temporal_scope=mapping.get("temporal_scope", "session"),
            subject_constant=mapping.get("subject_constant", False),
        )


@dataclass(frozen=True)
class CategoricalNuisance:
    """Categorical nuisance factor with an explicit reference level.

    ``levels`` may be left empty to discover the observed levels at compile
    time; a declared level that never occurs is an error.
    """

    name: str
    reference: str
    levels: tuple[str, ...] = ()
    temporal_scope: str = "subject_mean"

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _require_text(self.name, "categorical_nuisances.name"))
        object.__setattr__(
            self, "reference", _require_text(self.reference, f"categorical_nuisances[{self.name}].reference")
        )
        levels = _require_str_tuple(
            self.levels, f"categorical_nuisances[{self.name}].levels", allow_empty=True
        )
        object.__setattr__(self, "levels", levels)
        if levels and self.reference not in levels:
            raise ModelSpecError(
                f"categorical_nuisances[{self.name}].reference {self.reference!r} "
                f"must be one of the declared levels {list(levels)}"
            )
        object.__setattr__(
            self,
            "temporal_scope",
            _require_choice(
                self.temporal_scope,
                ("session", "subject_mean"),
                f"categorical_nuisances[{self.name}].temporal_scope",
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "reference": self.reference,
            "levels": list(self.levels),
            "temporal_scope": self.temporal_scope,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str) -> "CategoricalNuisance":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(
            mapping,
            ("name", "reference", "levels", "temporal_scope"),
            ("name", "reference"),
            path,
        )
        return cls(
            name=mapping["name"],
            reference=mapping["reference"],
            levels=tuple(
                _require_sequence(mapping.get("levels", ()), f"{path}.levels")
            ),
            temporal_scope=mapping.get("temporal_scope", "subject_mean"),
        )


@dataclass(frozen=True)
class BaselineCovariate:
    """Baseline covariate for a baseline-adjusted change (ANCOVA) model.

    The value is always read from the *same subject's* pre-session
    (``identifiers.session_pair[0]``) row, and the baseline map identifier of
    that row is preserved in the compiled analysis table.  Only
    ``response_unit="delta"`` is supported.
    """

    name: str
    standardization: str = "center"

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _require_text(self.name, "baseline.name"))
        object.__setattr__(
            self,
            "standardization",
            _require_choice(self.standardization, STANDARDIZATIONS, "baseline.standardization"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "standardization": self.standardization}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str = "baseline") -> "BaselineCovariate":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(mapping, ("name", "standardization"), ("name",), path)
        return cls(name=mapping["name"], standardization=mapping.get("standardization", "center"))


@dataclass(frozen=True)
class InteractionTerm:
    """A structured interaction pair.  At least one side must be categorical."""

    left: str
    right: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "left", _require_text(self.left, "interactions.left"))
        object.__setattr__(self, "right", _require_text(self.right, "interactions.right"))
        if self.left == self.right:
            raise ModelSpecError("interactions must pair two different variables")

    def to_dict(self) -> dict[str, Any]:
        return {"left": self.left, "right": self.right}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str) -> "InteractionTerm":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(mapping, ("left", "right"), ("left", "right"), path)
        return cls(left=mapping["left"], right=mapping["right"])


@dataclass(frozen=True)
class RandomIntercept:
    """Random subject intercept specification (session MixedLM only)."""

    grouping: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "grouping", _require_text(self.grouping, "random_intercept.grouping"))

    def to_dict(self) -> dict[str, Any]:
        return {"grouping": self.grouping}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str = "random_intercept") -> "RandomIntercept":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(mapping, ("grouping",), ("grouping",), path)
        return cls(grouping=mapping["grouping"])


@dataclass(frozen=True)
class CellWeight:
    """One weighted cell of a contrast.

    ``levels`` is an ordered tuple of ``(variable, level)`` pairs.  Any model
    factor not mentioned defaults to its reference level, which is how a
    "simple effect at the reference level of the other factors" is expressed.
    """

    levels: tuple[tuple[str, str], ...]
    weight: float

    def __post_init__(self) -> None:
        if isinstance(self.levels, (str, bytes)) or not isinstance(self.levels, (list, tuple)):
            raise ModelSpecError("contrast cell levels must be a list of [variable, level] pairs")
        pairs: list[tuple[str, str]] = []
        for index, item in enumerate(self.levels):
            if isinstance(item, (str, bytes)) or not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ModelSpecError(
                    f"contrast cell levels[{index}] must be a [variable, level] pair"
                )
            var = _require_text(item[0], f"contrast cell levels[{index}][0]")
            lvl = _require_text(item[1], f"contrast cell levels[{index}][1]")
            pairs.append((var, lvl))
        names = [p[0] for p in pairs]
        if len(set(names)) != len(names):
            raise ModelSpecError(f"contrast cell repeats a variable: {names}")
        if not pairs:
            raise ModelSpecError("contrast cell must name at least one variable/level")
        object.__setattr__(self, "levels", tuple(pairs))
        object.__setattr__(self, "weight", _require_finite(self.weight, "contrast cell weight"))

    def to_dict(self) -> dict[str, Any]:
        return {"levels": [[var, lvl] for var, lvl in self.levels], "weight": self.weight}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str) -> "CellWeight":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(mapping, ("levels", "weight"), ("levels", "weight"), path)
        raw_levels = _require_sequence(mapping["levels"], f"{path}.levels")
        pairs = [
            _require_pair(pair, f"{path}.levels[{index}]")
            for index, pair in enumerate(raw_levels)
        ]
        return cls(levels=tuple(pairs), weight=mapping["weight"])


@dataclass(frozen=True)
class Contrast:
    """A named structured contrast.

    A contrast is a linear function of the fixed-effect coefficients built
    from

    * ``cells`` -- weights over factor level combinations (must sum to zero);
    * ``covariate_weights`` -- weights over continuous covariate slopes.

    Arbitrary design-column weights are deliberately **not** accepted: this is
    the safe custom-linear-weight space.  ``kind`` is informational and is
    used for reporting.

    ``name`` becomes a directory name in the Stage 2 run layout, so it must be
    a safe single path component (see :func:`validate_safe_name`): the first
    character is ``A-Za-z0-9`` and the remainder may add ``_``, ``.`` and
    ``-``.  A traversal attempt such as ``../../escape`` is rejected here,
    before anything is ever written.
    """

    name: str
    kind: str = "custom"
    cells: tuple[CellWeight, ...] = ()
    covariate_weights: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _require_text(self.name, "contrast.name"))
        validate_safe_name(self.name, "contrast.name")
        object.__setattr__(self, "kind", _require_choice(self.kind, CONTRAST_KINDS, f"contrast[{self.name}].kind"))
        if isinstance(self.cells, (str, bytes)) or not isinstance(self.cells, (list, tuple)):
            raise ModelSpecError(f"contrast[{self.name}].cells must be a list")
        object.__setattr__(self, "cells", tuple(self.cells))
        if isinstance(self.covariate_weights, (str, bytes)) or not isinstance(
            self.covariate_weights, (list, tuple)
        ):
            raise ModelSpecError(f"contrast[{self.name}].covariate_weights must be a list")
        weights: list[tuple[str, float]] = []
        for index, item in enumerate(self.covariate_weights):
            if isinstance(item, (str, bytes)) or not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ModelSpecError(
                    f"contrast[{self.name}].covariate_weights[{index}] must be a [name, weight] pair"
                )
            var = _require_text(item[0], f"contrast[{self.name}].covariate_weights[{index}][0]")
            value = _require_finite(
                item[1], f"contrast[{self.name}].covariate_weights[{index}][1]"
            )
            weights.append((var, value))
        names = [w[0] for w in weights]
        if len(set(names)) != len(names):
            raise ModelSpecError(
                f"contrast[{self.name}].covariate_weights repeats a covariate: {names}"
            )
        object.__setattr__(self, "covariate_weights", tuple(weights))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "cells": [cell.to_dict() for cell in self.cells],
            "covariate_weights": [[name, weight] for name, weight in self.covariate_weights],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str) -> "Contrast":
        mapping = _require_mapping(data, path)
        _reject_unknown_keys(
            mapping,
            ("name", "kind", "cells", "covariate_weights"),
            ("name",),
            path,
        )
        raw_cells = _require_sequence(mapping.get("cells", ()), f"{path}.cells")
        raw_weights = _require_sequence(
            mapping.get("covariate_weights", ()), f"{path}.covariate_weights"
        )
        return cls(
            name=mapping["name"],
            kind=mapping.get("kind", "custom"),
            cells=tuple(
                CellWeight.from_dict(cell, f"{path}.cells[{i}]")
                for i, cell in enumerate(raw_cells)
            ),
            covariate_weights=tuple(
                _require_pair(item, f"{path}.covariate_weights[{i}]")
                for i, item in enumerate(raw_weights)
            ),
        )


# ---------------------------------------------------------------------------
# Contrast factories (structured, sign-exact)
# ---------------------------------------------------------------------------


def group_contrast(name: str, *, variable: str, target: str, reference: str) -> Contrast:
    """``target - reference`` at the reference level of every other factor.

    With the canonical grouping factor this is exactly ``Walking - Control``.
    """
    return Contrast(
        name=name,
        kind="group",
        cells=(
            CellWeight(((variable, target),), 1.0),
            CellWeight(((variable, reference),), -1.0),
        ),
    )


def session_contrast(name: str, *, variable: str, post: str, pre: str) -> Contrast:
    """``post - pre`` at the reference level of every other factor."""
    return Contrast(
        name=name,
        kind="session",
        cells=(
            CellWeight(((variable, post),), 1.0),
            CellWeight(((variable, pre),), -1.0),
        ),
    )


def interaction_contrast(
    name: str,
    *,
    left: str,
    right: str,
    left_target: str,
    left_reference: str,
    right_target: str,
    right_reference: str,
) -> Contrast:
    """Difference-in-differences over the two factor pairs.

    ``(left_target/right_target - left_target/right_reference)
    - (left_reference/right_target - left_reference/right_reference)``
    """
    return Contrast(
        name=name,
        kind="interaction",
        cells=(
            CellWeight(((left, left_target), (right, right_target)), 1.0),
            CellWeight(((left, left_target), (right, right_reference)), -1.0),
            CellWeight(((left, left_reference), (right, right_target)), -1.0),
            CellWeight(((left, left_reference), (right, right_reference)), 1.0),
        ),
    )


def covariate_contrast(name: str, *, variable: str, per_unit: float = 1.0) -> Contrast:
    """Slope of a continuous covariate (``per_unit`` units of the design column)."""
    return Contrast(name=name, kind="covariate", covariate_weights=((variable, per_unit),))


def custom_contrast(
    name: str,
    *,
    cells: Sequence[CellWeight],
    covariate_weights: Sequence[tuple[str, float]] = (),
) -> Contrast:
    """Custom contrast restricted to cell weights + covariate slopes."""
    return Contrast(
        name=name,
        kind="custom",
        cells=tuple(cells),
        covariate_weights=tuple(covariate_weights),
    )


# ---------------------------------------------------------------------------
# ModelSpec
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelSpec:
    """Versioned, structured group-model specification.

    Fixed effects are declared structurally (``main_effects`` +
    ``interactions``); no formula string is ever evaluated.
    """

    response_unit: str
    identifiers: Identifiers
    grouping: GroupingFactor
    main_effects: tuple[str, ...]
    estimator: str = "ols"
    inference: str = "none"
    alpha: float = 0.05
    continuous_covariates: tuple[ContinuousCovariate, ...] = ()
    categorical_nuisances: tuple[CategoricalNuisance, ...] = ()
    baseline: BaselineCovariate | None = None
    interactions: tuple[InteractionTerm, ...] = ()
    random_intercept: RandomIntercept | None = None
    contrasts: tuple[Contrast, ...] = ()
    delta_label: str = "delta"
    subject_mean_label: str = "subject_mean"
    name: str = ""
    description: str = ""
    schema_version: str = SCHEMA_VERSION

    # -- validation -----------------------------------------------------

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ModelSpecError(
                f"unsupported schema_version {self.schema_version!r}; "
                f"this module implements {SCHEMA_VERSION!r}"
            )
        object.__setattr__(
            self, "response_unit", _require_choice(self.response_unit, RESPONSE_UNITS, "response_unit")
        )
        object.__setattr__(self, "estimator", _require_choice(self.estimator, ESTIMATORS, "estimator"))
        object.__setattr__(
            self, "inference", _require_choice(self.inference, INFERENCE_METHODS, "inference")
        )
        alpha = _require_finite(self.alpha, "alpha")
        if not 0.0 < alpha < 1.0:
            raise ModelSpecError(f"alpha must satisfy 0 < alpha < 1; got {alpha}")
        object.__setattr__(self, "alpha", alpha)

        if not isinstance(self.identifiers, Identifiers):
            raise ModelSpecError("identifiers must be an Identifiers instance")
        if not isinstance(self.grouping, GroupingFactor):
            raise ModelSpecError("grouping must be a GroupingFactor instance")

        main_effects = _require_str_tuple(self.main_effects, "main_effects")
        object.__setattr__(self, "main_effects", main_effects)

        object.__setattr__(self, "continuous_covariates", tuple(self.continuous_covariates))
        object.__setattr__(self, "categorical_nuisances", tuple(self.categorical_nuisances))
        object.__setattr__(self, "interactions", tuple(self.interactions))
        object.__setattr__(self, "contrasts", tuple(self.contrasts))

        for index, cov in enumerate(self.continuous_covariates):
            if not isinstance(cov, ContinuousCovariate):
                raise ModelSpecError(f"continuous_covariates[{index}] must be a ContinuousCovariate")
        for index, nuis in enumerate(self.categorical_nuisances):
            if not isinstance(nuis, CategoricalNuisance):
                raise ModelSpecError(f"categorical_nuisances[{index}] must be a CategoricalNuisance")
        for index, term in enumerate(self.interactions):
            if not isinstance(term, InteractionTerm):
                raise ModelSpecError(f"interactions[{index}] must be an InteractionTerm")
        for index, contrast in enumerate(self.contrasts):
            if not isinstance(contrast, Contrast):
                raise ModelSpecError(f"contrasts[{index}] must be a Contrast")
        if self.baseline is not None and not isinstance(self.baseline, BaselineCovariate):
            raise ModelSpecError("baseline must be a BaselineCovariate or None")
        if self.random_intercept is not None and not isinstance(self.random_intercept, RandomIntercept):
            raise ModelSpecError("random_intercept must be a RandomIntercept or None")

        object.__setattr__(self, "delta_label", _require_text(self.delta_label, "delta_label"))
        object.__setattr__(
            self, "subject_mean_label", _require_text(self.subject_mean_label, "subject_mean_label")
        )
        if self.delta_label == self.subject_mean_label:
            raise ModelSpecError("delta_label and subject_mean_label must differ")
        for label, path in (
            (self.delta_label, "delta_label"),
            (self.subject_mean_label, "subject_mean_label"),
        ):
            if label in self.identifiers.session_pair:
                raise ModelSpecError(f"{path} {label!r} collides with a declared session label")
        object.__setattr__(self, "name", str(self.name))
        object.__setattr__(self, "description", str(self.description))

        self._validate_names()

    def _validate_names(self) -> None:
        ident = self.identifiers
        declared: list[tuple[str, str]] = [
            (ident.subject, "identifiers.subject"),
            (ident.session, "identifiers.session"),
            (ident.map_id, "identifiers.map_id"),
            (self.grouping.variable, "grouping.variable"),
        ]
        for cov in self.continuous_covariates:
            declared.append((cov.name, "continuous_covariates"))
        for nuis in self.categorical_nuisances:
            declared.append((nuis.name, "categorical_nuisances"))
        if self.baseline is not None:
            declared.append((self.baseline.name, "baseline"))

        seen: dict[str, str] = {}
        for name, path in declared:
            if name == RESERVED_DESIGN_COLUMN:
                raise ModelSpecError(
                    f"{path}: {name!r} is reserved for the intercept design column"
                )
            if name in RESERVED_OUTPUT_COLUMNS:
                raise ModelSpecError(
                    f"{path}: {name!r} is reserved for a compiler output column"
                )
            if name in seen:
                raise ModelSpecError(
                    f"variable {name!r} is declared twice ({seen[name]} and {path})"
                )
            seen[name] = path

        known = set(seen)
        for effect in self.main_effects:
            if effect not in known:
                raise ModelSpecError(
                    f"main_effects references unknown variable {effect!r}; "
                    f"declared variables are {sorted(known)}"
                )
        for term in self.interactions:
            for side, value in (("left", term.left), ("right", term.right)):
                if value not in known:
                    raise ModelSpecError(
                        f"interactions.{side} references unknown variable {value!r}; "
                        f"declared variables are {sorted(known)}"
                    )
        contrast_names = [c.name for c in self.contrasts]
        if len(set(contrast_names)) != len(contrast_names):
            raise ModelSpecError(f"contrast names must be unique; got {contrast_names}")

    # -- convenience ----------------------------------------------------

    @property
    def session_variable(self) -> str:
        return self.identifiers.session

    def categorical_variables(self) -> dict[str, tuple[tuple[str, ...], str]]:
        """Categorical model variables -> (levels, reference).

        The session reference is always the first element of the ordered
        session pair (the pre session).
        """
        out: dict[str, tuple[tuple[str, ...], str]] = {
            self.grouping.variable: (self.grouping.levels, self.grouping.reference)
        }
        out[self.identifiers.session] = (self.identifiers.session_pair, self.identifiers.session_pair[0])
        for nuis in self.categorical_nuisances:
            out[nuis.name] = (nuis.levels, nuis.reference)
        return out

    def continuous_variables(self) -> dict[str, ContinuousCovariate | BaselineCovariate]:
        out: dict[str, ContinuousCovariate | BaselineCovariate] = {
            cov.name: cov for cov in self.continuous_covariates
        }
        if self.baseline is not None:
            out[self.baseline.name] = self.baseline
        return out

    def is_categorical(self, variable: str) -> bool:
        return variable in self.categorical_variables()

    def is_continuous(self, variable: str) -> bool:
        return variable in self.continuous_variables()

    # -- serialization --------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "description": self.description,
            "response_unit": self.response_unit,
            "estimator": self.estimator,
            "inference": self.inference,
            "alpha": self.alpha,
            "identifiers": self.identifiers.to_dict(),
            "grouping": self.grouping.to_dict(),
            "main_effects": list(self.main_effects),
            "continuous_covariates": [c.to_dict() for c in self.continuous_covariates],
            "categorical_nuisances": [n.to_dict() for n in self.categorical_nuisances],
            "baseline": self.baseline.to_dict() if self.baseline is not None else None,
            "interactions": [t.to_dict() for t in self.interactions],
            "random_intercept": (
                self.random_intercept.to_dict() if self.random_intercept is not None else None
            ),
            "contrasts": [c.to_dict() for c in self.contrasts],
            "delta_label": self.delta_label,
            "subject_mean_label": self.subject_mean_label,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], path: str = "spec") -> "ModelSpec":
        mapping = _require_mapping(data, path)
        allowed = (
            "schema_version",
            "name",
            "description",
            "response_unit",
            "estimator",
            "inference",
            "alpha",
            "identifiers",
            "grouping",
            "main_effects",
            "continuous_covariates",
            "categorical_nuisances",
            "baseline",
            "interactions",
            "random_intercept",
            "contrasts",
            "delta_label",
            "subject_mean_label",
        )
        required = (
            "schema_version",
            "response_unit",
            "identifiers",
            "grouping",
            "main_effects",
        )
        _reject_unknown_keys(mapping, allowed, required, path)
        if mapping["schema_version"] != SCHEMA_VERSION:
            raise ModelSpecError(
                f"unsupported schema_version {mapping['schema_version']!r}; "
                f"this module implements {SCHEMA_VERSION!r}"
            )
        baseline_raw = mapping.get("baseline")
        random_raw = mapping.get("random_intercept")
        main_effects = _require_sequence(mapping["main_effects"], f"{path}.main_effects")
        continuous_raw = _require_sequence(
            mapping.get("continuous_covariates", ()), f"{path}.continuous_covariates"
        )
        nuisance_raw = _require_sequence(
            mapping.get("categorical_nuisances", ()), f"{path}.categorical_nuisances"
        )
        interaction_raw = _require_sequence(
            mapping.get("interactions", ()), f"{path}.interactions"
        )
        contrast_raw = _require_sequence(mapping.get("contrasts", ()), f"{path}.contrasts")
        return cls(
            response_unit=mapping["response_unit"],
            identifiers=Identifiers.from_dict(mapping["identifiers"], f"{path}.identifiers"),
            grouping=GroupingFactor.from_dict(mapping["grouping"], f"{path}.grouping"),
            main_effects=tuple(main_effects),
            estimator=mapping.get("estimator", "ols"),
            inference=mapping.get("inference", "none"),
            alpha=mapping.get("alpha", 0.05),
            continuous_covariates=tuple(
                ContinuousCovariate.from_dict(item, f"{path}.continuous_covariates[{i}]")
                for i, item in enumerate(continuous_raw)
            ),
            categorical_nuisances=tuple(
                CategoricalNuisance.from_dict(item, f"{path}.categorical_nuisances[{i}]")
                for i, item in enumerate(nuisance_raw)
            ),
            baseline=(
                BaselineCovariate.from_dict(baseline_raw, f"{path}.baseline")
                if baseline_raw is not None
                else None
            ),
            interactions=tuple(
                InteractionTerm.from_dict(item, f"{path}.interactions[{i}]")
                for i, item in enumerate(interaction_raw)
            ),
            random_intercept=(
                RandomIntercept.from_dict(random_raw, f"{path}.random_intercept")
                if random_raw is not None
                else None
            ),
            contrasts=tuple(
                Contrast.from_dict(item, f"{path}.contrasts[{i}]")
                for i, item in enumerate(contrast_raw)
            ),
            delta_label=mapping.get("delta_label", "delta"),
            subject_mean_label=mapping.get("subject_mean_label", "subject_mean"),
            name=mapping.get("name", ""),
            description=mapping.get("description", ""),
            schema_version=mapping["schema_version"],
        )

    def canonical_json(self) -> str:
        return canonical_json(self.to_dict())

    @property
    def spec_hash(self) -> str:
        """Hash of the **full** spec payload, free-text ``name`` / ``description``
        included.  Kept for backward compatibility; run identity uses
        :attr:`statistical_hash`."""
        return _sha256(self.canonical_json())

    def statistical_dict(self) -> dict[str, Any]:
        """The spec payload that defines the *statistics*, without free text.

        ``name`` and ``description`` are human labels.  They never change a
        design, a contrast or a fitted number, so they are excluded here: two
        specs that differ only in their label share a statistical identity and
        may share a cached run.
        """
        payload = self.to_dict()
        payload.pop("name", None)
        payload.pop("description", None)
        return payload

    def statistical_json(self) -> str:
        return canonical_json(self.statistical_dict())

    @property
    def statistical_hash(self) -> str:
        """Hash of the statistical identity of the spec (no free text)."""
        return _sha256(self.statistical_json())


# ---------------------------------------------------------------------------
# Compiled artefacts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExclusionRecord:
    """One excluded row / subject with an explicit reason."""

    subject: str
    sessions: tuple[str, ...]
    reason: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "sessions": list(self.sessions),
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class CompiledContrast:
    """A contrast compiled to an explicit weight vector over design columns."""

    name: str
    kind: str
    column_names: tuple[str, ...]
    weights: tuple[float, ...]
    estimable: bool
    interpretation: str
    cells: tuple[CellWeight, ...] = ()
    covariate_weights: tuple[tuple[str, float], ...] = ()

    @property
    def vector(self) -> np.ndarray:
        return np.asarray(self.weights, dtype=float)

    @property
    def weight_map(self) -> dict[str, float]:
        return {
            name: weight
            for name, weight in zip(self.column_names, self.weights)
            if weight != 0.0
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "column_names": list(self.column_names),
            "weights": list(self.weights),
            "estimable": self.estimable,
            "interpretation": self.interpretation,
            "cells": [cell.to_dict() for cell in self.cells],
            "covariate_weights": [[n, w] for n, w in self.covariate_weights],
        }


@dataclass(frozen=True, eq=False)
class CompiledModel:
    """The compiled, validated group-model artefact (no fitting performed)."""

    schema_version: str
    spec: ModelSpec
    response_unit: str
    estimator: str
    analysis_table: pd.DataFrame
    design_columns: tuple[str, ...]
    design_matrix: np.ndarray
    contrasts: tuple[CompiledContrast, ...]
    reference_levels: dict[str, str]
    covariate_transforms: dict[str, dict[str, Any]]
    random_effects: tuple[dict[str, Any], ...]
    residual_df_policy: dict[str, Any]
    inference_plan: dict[str, Any]
    cohort_counts: dict[str, Any]
    exclusions: tuple[ExclusionRecord, ...]
    diagnostics: dict[str, Any]
    errors: tuple[Diagnostic, ...]
    warnings: tuple[Diagnostic, ...]
    hashes: dict[str, str]
    #: Structural description of every design column (name, kind, variables,
    #: levels, components).  A voxelwise engine needs it to rebuild the
    #: baseline-dependent columns from per-voxel map values.
    design_column_specs: tuple[dict[str, Any], ...] = ()

    # -- convenience ----------------------------------------------------

    @property
    def is_valid(self) -> bool:
        return not self.errors

    @property
    def error_codes(self) -> tuple[str, ...]:
        return tuple(d.code for d in self.errors)

    @property
    def warning_codes(self) -> tuple[str, ...]:
        return tuple(d.code for d in self.warnings)

    @property
    def n_rows(self) -> int:
        return int(self.design_matrix.shape[0])

    @property
    def n_columns(self) -> int:
        return int(self.design_matrix.shape[1])

    @property
    def design_table(self) -> pd.DataFrame:
        return pd.DataFrame(
            np.asarray(self.design_matrix, dtype=float), columns=list(self.design_columns)
        )

    def contrast(self, name: str) -> CompiledContrast:
        for contrast in self.contrasts:
            if contrast.name == name:
                return contrast
        raise KeyError(f"no compiled contrast named {name!r}")

    @property
    def baseline_variable(self) -> str | None:
        return self.spec.baseline.name if self.spec.baseline is not None else None

    def baseline_column_specs(self) -> tuple[dict[str, Any], ...]:
        """Design columns that depend on the baseline variable.

        Each entry carries ``index``, ``name``, ``kind`` and ``components``
        (a tuple of ``(kind, variable, level)`` triples).  A voxelwise engine
        rebuilds such a column as
        ``static_factor(row) * standardized_baseline(row, voxel)`` where the
        static factor is the product of the *non-baseline* components.
        """
        variable = self.baseline_variable
        if variable is None:
            return ()
        return tuple(
            spec
            for spec in self.design_column_specs
            if variable in tuple(spec.get("variables", ()))
        )

    def contrast_matrix(self) -> np.ndarray:
        """Stacked contrast vectors (rows) in declaration order."""
        if not self.contrasts:
            return np.zeros((0, self.n_columns), dtype=float)
        return np.vstack([c.vector for c in self.contrasts])

    def raise_for_errors(self) -> "CompiledModel":
        if self.errors:
            raise ModelCompileError(self.errors)
        return self

    # -- serialization --------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "spec": self.spec.to_dict(),
            "response_unit": self.response_unit,
            "estimator": self.estimator,
            "analysis_rows": _jsonable(self.analysis_table),
            "design_columns": list(self.design_columns),
            "design_matrix": _jsonable(self.design_matrix),
            "contrasts": [c.to_dict() for c in self.contrasts],
            "reference_levels": dict(self.reference_levels),
            "covariate_transforms": _jsonable(self.covariate_transforms),
            "random_effects": _jsonable(self.random_effects),
            "residual_df_policy": _jsonable(self.residual_df_policy),
            "inference_plan": _jsonable(self.inference_plan),
            "cohort_counts": _jsonable(self.cohort_counts),
            "exclusions": [e.to_dict() for e in self.exclusions],
            "diagnostics": _jsonable(self.diagnostics),
            "errors": [d.to_dict() for d in self.errors],
            "warnings": [d.to_dict() for d in self.warnings],
            "hashes": dict(self.hashes),
            "design_column_specs": [dict(spec) for spec in self.design_column_specs],
        }

    def canonical_json(self) -> str:
        return canonical_json(self.to_dict())


# ---------------------------------------------------------------------------
# Design layout
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ColumnSpec:
    """One design column.

    ``kind``:

    ``intercept``            constant 1
    ``treatment``            indicator for ``variable == level``
    ``continuous``           standardized value of a continuous variable
    ``interaction``          product of two component terms
    """

    name: str
    kind: str
    variables: tuple[str, ...] = ()
    levels: tuple[str, ...] = ()
    components: tuple[tuple[str, str, str], ...] = ()
    # component tuple: (kind, variable, level) with kind in {treatment, continuous}


class _Layout:
    """Deterministic fixed-effect column layout and row encoder."""

    def __init__(
        self,
        columns: Sequence[_ColumnSpec],
        transforms: Mapping[str, tuple[float, float]],
        categorical: Mapping[str, tuple[tuple[str, ...], str]],
    ) -> None:
        self.columns = tuple(columns)
        self.transforms = dict(transforms)
        self.categorical = dict(categorical)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    def _component_value(self, kind: str, variable: str, level: str, values: Mapping[str, Any]) -> float:
        if kind == "treatment":
            return 1.0 if _as_text(values[variable]) == level else 0.0
        if kind == "continuous":
            center, scale = self.transforms[variable]
            return (float(values[variable]) - center) / scale
        raise ModelSpecError(f"unknown design component kind {kind!r}")

    def encode(self, values: Mapping[str, Any]) -> np.ndarray:
        out = np.empty(len(self.columns), dtype=float)
        for index, column in enumerate(self.columns):
            if column.kind == "intercept":
                out[index] = 1.0
            elif column.kind == "treatment":
                out[index] = self._component_value(
                    "treatment", column.variables[0], column.levels[0], values
                )
            elif column.kind == "continuous":
                out[index] = self._component_value(
                    "continuous", column.variables[0], "", values
                )
            elif column.kind == "interaction":
                total = 1.0
                for kind, variable, level in column.components:
                    total *= self._component_value(kind, variable, level, values)
                out[index] = total
            else:  # pragma: no cover - guarded by construction
                raise ModelSpecError(f"unknown design column kind {column.kind!r}")
        return out

    def default_values(self) -> dict[str, Any]:
        """Reference cell values: categorical at reference, continuous at centre."""
        values: dict[str, Any] = {}
        for variable, (_levels, reference) in self.categorical.items():
            values[variable] = reference
        for variable, (center, _scale) in self.transforms.items():
            values[variable] = center
        return values


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------


def _as_frame(data: Any) -> pd.DataFrame:
    if isinstance(data, pd.DataFrame):
        return data.copy()
    if isinstance(data, Sequence) and not isinstance(data, (str, bytes)):
        return pd.DataFrame(list(data))
    raise ModelSpecError("data must be a pandas DataFrame or a sequence of row mappings")


def _used_variables(spec: ModelSpec) -> tuple[str, ...]:
    """Variables the compiled model actually requires from the input table.

    Variables that a contrast mentions but the spec never declares are *not*
    required columns: the contrast itself is reported as an error instead.
    """
    ident = spec.identifiers
    declared = {ident.subject, ident.session, ident.map_id, spec.grouping.variable}
    declared.update(cov.name for cov in spec.continuous_covariates)
    declared.update(nuis.name for nuis in spec.categorical_nuisances)
    if spec.baseline is not None:
        declared.add(spec.baseline.name)

    used: list[str] = [spec.grouping.variable]
    for effect in spec.main_effects:
        if effect in declared and effect not in used:
            used.append(effect)
    for contrast in spec.contrasts:
        for cell in contrast.cells:
            for variable, _level in cell.levels:
                if variable in declared and variable not in used:
                    used.append(variable)
        for variable, _weight in contrast.covariate_weights:
            if variable in declared and variable not in used:
                used.append(variable)
    return tuple(used)


def _declared_covariate_order(spec: ModelSpec) -> tuple[str, ...]:
    order: list[str] = [cov.name for cov in spec.continuous_covariates]
    if spec.baseline is not None:
        order.append(spec.baseline.name)
    order.extend(nuis.name for nuis in spec.categorical_nuisances)
    return tuple(order)


def _check_support(spec: ModelSpec, diag: _Diagnostics) -> None:
    """Estimator / response / inference / random-effect / term support."""
    estimator = spec.estimator
    response = spec.response_unit
    session_var = spec.identifiers.session
    collapsed = response in COLLAPSED_RESPONSE_UNITS

    supported_responses = SUPPORTED_ESTIMATOR_RESPONSE[estimator]
    if response not in supported_responses:
        diag.error(
            "unsupported_estimator_response",
            f"estimator {estimator!r} does not support response_unit {response!r}; "
            f"supported response units are {list(supported_responses)}",
        )

    supported_inference = SUPPORTED_ESTIMATOR_INFERENCE[estimator]
    if spec.inference not in supported_inference:
        diag.error(
            "unsupported_inference",
            f"inference {spec.inference!r} is not supported for estimator {estimator!r}; "
            f"supported methods are {list(supported_inference)}",
        )

    # -- random subject intercept ---------------------------------------
    if spec.random_intercept is not None:
        if response != "session":
            diag.error(
                "random_intercept_meaningless",
                "a random subject intercept is meaningless for response_unit "
                f"{response!r} (one row per subject); remove random_intercept or use "
                "response_unit='session' with estimator='mixedlm'",
            )
        elif estimator != "mixedlm":
            diag.error(
                "random_intercept_not_supported",
                f"estimator {estimator!r} does not support a random subject intercept; "
                "use estimator='mixedlm' or remove random_intercept",
            )
        elif spec.random_intercept.grouping != spec.identifiers.subject:
            diag.error(
                "random_intercept_grouping_mismatch",
                f"random_intercept.grouping {spec.random_intercept.grouping!r} must equal "
                f"identifiers.subject {spec.identifiers.subject!r}",
            )
    elif estimator == "mixedlm":
        diag.error(
            "random_intercept_required",
            "estimator 'mixedlm' requires a random subject intercept "
            "(random_intercept=RandomIntercept(grouping=identifiers.subject))",
        )

    # -- baseline covariate ---------------------------------------------
    if spec.baseline is not None:
        if response != "delta":
            diag.error(
                "baseline_requires_delta",
                "a baseline covariate is only supported with response_unit='delta' "
                f"(baseline-adjusted change); got response_unit={response!r}. "
                "Use response_unit='delta' with estimator='ancova', or drop the baseline term.",
            )
        if spec.baseline.name not in spec.main_effects:
            diag.error(
                "baseline_not_in_model",
                f"baseline covariate {spec.baseline.name!r} must also be listed in main_effects",
            )
    if estimator == "ancova" and spec.baseline is None:
        diag.error(
            "ancova_requires_baseline",
            "estimator 'ancova' requires a declared baseline covariate "
            "(spec.baseline=BaselineCovariate(name=...))",
        )

    # -- collapsed units must not carry session / time terms -------------
    if collapsed:
        if session_var in spec.main_effects:
            diag.error(
                "session_term_in_collapsed_unit",
                f"response_unit {response!r} already collapses the session pair, so the "
                f"session/time main effect {session_var!r} must not be in main_effects. "
                "If a group:session (group*time) effect is wanted, use a long-format "
                "session MixedLM (response_unit='session', estimator='mixedlm').",
            )
        for term in spec.interactions:
            if session_var in (term.left, term.right):
                diag.error(
                    "session_interaction_in_collapsed_unit",
                    f"interaction {term.left}:{term.right} involves the session/time variable "
                    f"{session_var!r}, which does not exist after collapsing to "
                    f"response_unit {response!r}. Use a long-format session MixedLM instead.",
                )

    # -- interactions ---------------------------------------------------
    for term in spec.interactions:
        for side, variable in (("left", term.left), ("right", term.right)):
            if variable not in spec.main_effects:
                diag.error(
                    "interaction_variable_not_in_model",
                    f"interaction {term.left}:{term.right} requires {side} variable "
                    f"{variable!r} to be in main_effects",
                )
        if spec.is_continuous(term.left) and spec.is_continuous(term.right):
            diag.error(
                "unsupported_interaction",
                f"interaction {term.left}:{term.right} pairs two continuous variables; "
                "at least one side of a structured interaction must be categorical",
            )

    # -- pooled two-group delta -----------------------------------------
    if estimator == "pooled_delta_t":
        if len(spec.grouping.levels) != 2:
            diag.error(
                "pooled_delta_t_requires_two_groups",
                "estimator 'pooled_delta_t' is the validated two-group delta path and "
                f"requires exactly two grouping levels; got {list(spec.grouping.levels)}",
            )
        extra = [name for name in spec.main_effects if name != spec.grouping.variable]
        if extra:
            diag.error(
                "pooled_delta_t_unsupported_term",
                "estimator 'pooled_delta_t' supports only the grouping main effect; "
                f"remove {extra} or use estimator='ancova'/'ols'",
            )
        if spec.continuous_covariates or spec.categorical_nuisances or spec.baseline:
            diag.error(
                "pooled_delta_t_unsupported_term",
                "estimator 'pooled_delta_t' does not support covariates, nuisances or a "
                "baseline term; use estimator='ancova' for baseline-adjusted change",
            )
        if spec.interactions:
            diag.error(
                "pooled_delta_t_unsupported_term",
                "estimator 'pooled_delta_t' does not support interaction terms",
            )


def _coerce_identifiers(frame: pd.DataFrame, spec: ModelSpec, diag: _Diagnostics) -> bool:
    """Validate and coerce identifier columns.  Returns False on fatal errors."""
    ident = spec.identifiers
    ok = True
    for column in (ident.subject, ident.session, ident.map_id):
        if column not in frame.columns:
            diag.error(
                "missing_column",
                f"identifier column {column!r} is not present in the analysis table",
            )
            ok = False
    if not ok:
        return False

    for column in (ident.subject, ident.session, ident.map_id):
        series = frame[column]
        missing_positions = [i for i, value in enumerate(series) if _is_missing(value)]
        if missing_positions:
            diag.error(
                "missing_identifier",
                f"identifier column {column!r} has {len(missing_positions)} missing/blank "
                f"value(s) at row position(s) {missing_positions[:10]}; identifiers are "
                "required and are never imputed",
            )
            ok = False
    if not ok:
        return False

    frame[ident.subject] = [_as_text(v) for v in frame[ident.subject]]
    frame[ident.session] = [_as_text(v) for v in frame[ident.session]]
    frame[ident.map_id] = [_as_text(v) for v in frame[ident.map_id]]

    unknown = sorted(set(frame[ident.session]) - set(ident.session_pair))
    if unknown:
        diag.error(
            "unknown_session",
            f"session column {ident.session!r} contains value(s) {unknown} outside the "
            f"declared ordered pair {list(ident.session_pair)}",
        )
        ok = False

    dup = frame.duplicated(subset=[ident.subject, ident.session], keep=False)
    if bool(dup.any()):
        pairs = sorted(
            {
                (row[ident.subject], row[ident.session])
                for _, row in frame.loc[dup].iterrows()
            }
        )
        diag.error(
            "duplicate_rows",
            f"duplicate participant/session row(s) {pairs[:10]}; each subject may appear "
            "at most once per session",
        )
        ok = False

    dup_map = frame.duplicated(subset=[ident.map_id], keep=False)
    if bool(dup_map.any()):
        ids = sorted(set(frame.loc[dup_map, ident.map_id]))
        diag.error(
            "duplicate_map_id",
            f"map identifier(s) {ids[:10]} appear on more than one row; a map id must "
            "identify exactly one analysis row",
        )
        ok = False

    return ok


def _validate_levels(frame: pd.DataFrame, spec: ModelSpec, diag: _Diagnostics) -> None:
    group_var = spec.grouping.variable
    if group_var not in frame.columns:
        diag.error(
            "missing_column", f"grouping column {group_var!r} is not present in the analysis table"
        )
        return
    values = [_as_text(v) if not _is_missing(v) else None for v in frame[group_var]]
    invalid = sorted({v for v in values if v is not None and v not in spec.grouping.levels})
    if invalid:
        diag.error(
            "invalid_level",
            f"grouping column {group_var!r} contains value(s) {invalid} outside the "
            f"declared levels {list(spec.grouping.levels)}",
        )

    subject = spec.identifiers.subject
    per_subject: dict[str, set[str]] = {}
    for subj, value in zip(frame[subject], values):
        if value is None:
            continue
        per_subject.setdefault(subj, set()).add(value)
    drifting = sorted(subj for subj, levels in per_subject.items() if len(levels) > 1)
    if drifting:
        diag.error(
            "group_not_constant_within_subject",
            f"grouping column {group_var!r} changes within subject for {drifting[:10]}; "
            "the grouping factor must be a subject-level variable",
        )

    for nuis in spec.categorical_nuisances:
        if nuis.name not in frame.columns:
            continue
        if not nuis.levels:
            continue
        observed = {
            _as_text(v) for v in frame[nuis.name] if not _is_missing(v)
        }
        invalid = sorted(observed - set(nuis.levels))
        if invalid:
            diag.error(
                "invalid_level",
                f"categorical nuisance {nuis.name!r} contains value(s) {invalid} outside "
                f"the declared levels {list(nuis.levels)}",
            )


def _resolve_covariate_values(
    spec: ModelSpec,
    rows: Mapping[str, Mapping[str, dict[str, Any]]],
    used: Sequence[str],
    diag: _Diagnostics,
) -> dict[str, dict[str, Any]]:
    """Resolve per-subject / per-row covariate values.

    Returns ``{subject: {variable: {"per_session": {session: value},
    "subject_value": value | None}}}``.
    """
    ident = spec.identifiers
    continuous = spec.continuous_variables()
    nuisances = {n.name: n for n in spec.categorical_nuisances}
    resolved: dict[str, dict[str, Any]] = {}

    for subject in sorted(rows):
        per_session = rows[subject]
        entry: dict[str, Any] = {}
        for variable in used:
            if variable in (ident.subject, ident.session, ident.map_id, spec.grouping.variable):
                continue
            if variable in nuisances:
                nuis = nuisances[variable]
                values = {
                    session: record.get(variable)
                    for session, record in per_session.items()
                }
                present = {s: v for s, v in values.items() if not _is_missing(v)}
                entry[variable] = {"kind": "categorical", "per_session": present}
                if nuis.temporal_scope == "subject_mean":
                    distinct = {_as_text(v) for v in present.values()}
                    if len(distinct) > 1:
                        diag.error(
                            "categorical_not_constant_within_subject",
                            f"categorical nuisance {variable!r} takes several values "
                            f"{sorted(distinct)} within subject {subject!r}; a "
                            "subject-level categorical nuisance must be constant",
                        )
                continue

            if variable not in continuous:
                continue
            cov = continuous[variable]
            values = {
                session: record.get(variable)
                for session, record in per_session.items()
            }
            present = {s: v for s, v in values.items() if not _is_missing(v)}
            entry[variable] = {"kind": "continuous", "per_session": present}

            if isinstance(cov, ContinuousCovariate) and cov.subject_constant:
                numeric: list[float] = []
                bad = False
                for value in present.values():
                    try:
                        numeric.append(_as_float(value))
                    except (TypeError, ValueError):
                        bad = True
                        break
                if not bad and len(numeric) > 1:
                    spread = max(numeric) - min(numeric)
                    if spread > _ZERO_TOL * max(1.0, max(abs(v) for v in numeric)):
                        diag.error(
                            "covariate_not_constant_within_subject",
                            f"covariate {variable!r} is declared subject_constant but varies "
                            f"within subject {subject!r} (spread {spread!r})",
                        )
            elif (
                isinstance(cov, ContinuousCovariate)
                and cov.temporal_scope == "session"
                and len(present) > 1
            ):
                # The declaration says "this varies per session".  Verify it:
                # a session-scoped covariate that never actually varies within a
                # subject is a between-subject column wearing a session label,
                # which changes its degrees-of-freedom class.
                numeric = []
                bad = False
                for value in present.values():
                    try:
                        numeric.append(_as_float(value))
                    except (TypeError, ValueError):
                        bad = True
                        break
                if not bad and len(numeric) > 1:
                    spread = max(numeric) - min(numeric)
                    if spread <= _ZERO_TOL * max(1.0, max(abs(v) for v in numeric)):
                        diag.warn(
                            "session_covariate_constant_within_subject",
                            f"covariate {variable!r} is declared temporal_scope='session' "
                            f"but is constant within subject {subject!r}; it behaves as a "
                            "between-subject covariate (and takes between-subject "
                            "degrees of freedom)",
                        )
        resolved[subject] = entry
    return resolved


def _resolvable_from_any_row(spec: ModelSpec, variable: str) -> bool:
    """True when a subject-level variable may take its value from any row.

    Such a variable is constant within a subject by construction, so a blank on
    one row can safely be filled from another row of the same subject (with an
    explicit report).  A variable whose subject-level value is a *mean* or a
    *change* over the session pair and that is not declared subject-constant
    still needs both rows, because the aggregate cannot be formed otherwise.
    """
    for nuis in spec.categorical_nuisances:
        if nuis.name == variable:
            return nuis.temporal_scope == "subject_mean"
    cov = spec.continuous_variables().get(variable)
    if isinstance(cov, ContinuousCovariate):
        return bool(cov.subject_constant) and cov.temporal_scope == "subject_mean"
    return False


def _numeric_check(
    values: Iterable[Any], variable: str, subject: str, diag: _Diagnostics
) -> list[float] | None:
    out: list[float] = []
    for value in values:
        try:
            out.append(_as_float(value))
        except (TypeError, ValueError):
            diag.error(
                "non_numeric_covariate",
                f"continuous covariate {variable!r} has a non-numeric value {value!r} "
                f"for subject {subject!r}",
            )
            return None
    return out


def _subject_covariate_value(
    spec: ModelSpec,
    subject: str,
    variable: str,
    entry: Mapping[str, Any],
    diag: _Diagnostics,
) -> tuple[float | str | None, str | None]:
    """Resolve one subject-level covariate value.

    Returns ``(value, missing_reason)``; ``missing_reason`` is not None when the
    value cannot be formed and the subject must be excluded.
    """
    ident = spec.identifiers
    pre, post = ident.session_pair
    per_session: Mapping[str, Any] = entry["per_session"]

    if entry["kind"] == "categorical":
        present = {_as_text(v) for v in per_session.values()}
        if not present:
            return None, f"missing {variable}"
        return sorted(present)[0], None

    if variable == (spec.baseline.name if spec.baseline is not None else None):
        if pre not in per_session:
            return None, f"missing baseline {variable} at {pre}"
        numeric = _numeric_check([per_session[pre]], variable, subject, diag)
        if numeric is None:
            return None, f"non-numeric baseline {variable}"
        return numeric[0], None

    cov = spec.continuous_variables()[variable]
    scope = cov.temporal_scope if isinstance(cov, ContinuousCovariate) else "session"

    if scope == "session":
        # handled per row by the caller
        return None, None

    if _resolvable_from_any_row(spec, variable):
        available = list(per_session.values())
        if not available:
            return None, f"missing {variable} on every available row"
        numeric = _numeric_check(available, variable, subject, diag)
        if numeric is None:
            return None, f"non-numeric {variable}"
        # the covariate is declared constant within the subject, so the mean of
        # the available rows *is* the subject value (it also absorbs a
        # last-digit difference that the constancy check already rejected).
        return float(np.mean(numeric)), None

    for session in (pre, post):
        if session not in per_session:
            return None, f"missing {variable} at {session} (scope {scope})"
    pre_values = _numeric_check([per_session[pre]], variable, subject, diag)
    post_values = _numeric_check([per_session[post]], variable, subject, diag)
    if pre_values is None or post_values is None:
        return None, f"non-numeric {variable}"
    if scope == "subject_mean":
        return (pre_values[0] + post_values[0]) / 2.0, None
    if scope == "delta":
        return post_values[0] - pre_values[0], None
    return None, f"unsupported temporal scope {scope}"  # pragma: no cover


def _build_analysis_rows(
    spec: ModelSpec,
    rows_by_subject: Mapping[str, Mapping[str, dict[str, Any]]],
    resolved: Mapping[str, Mapping[str, Any]],
    used: Sequence[str],
    declared_covariates: Sequence[str],
    diag: _Diagnostics,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[ExclusionRecord], list[str], list[str]]:
    """Build the analysis records, design values and exclusion report.

    Complete-case only: a row (session unit) or a whole subject (collapsed
    unit) is excluded with an explicit reason when a required variable is
    missing.  Nothing is imputed.

    The single documented exception is a *subject-level* covariate (see
    :func:`_resolvable_from_any_row`): it is constant within a subject, so a
    blank on one row borrows the value from another row of the same subject.
    Every such borrow is returned in ``borrowed_values`` so the caller can
    report it explicitly.
    """
    ident = spec.identifiers
    collapsed = spec.response_unit in COLLAPSED_RESPONSE_UNITS
    exclusions: list[ExclusionRecord] = []
    analysis_records: list[dict[str, Any]] = []
    design_values: list[dict[str, Any]] = []

    session_order = {label: index for index, label in enumerate(ident.session_pair)}
    covariates_used = [name for name in declared_covariates if name in used]
    baseline_name = spec.baseline.name if spec.baseline is not None else None
    nuisance_by_name = {nuis.name: nuis for nuis in spec.categorical_nuisances}
    continuous_by_name = spec.continuous_variables()
    resolvable = {name for name in used if _resolvable_from_any_row(spec, name)}
    borrowed_values: list[str] = []

    def _is_per_row(variable: str) -> bool:
        """True when the variable must be resolved per analysis row."""
        nuis = nuisance_by_name.get(variable)
        if nuis is not None:
            return nuis.temporal_scope == "session"
        cov = continuous_by_name.get(variable)
        if isinstance(cov, ContinuousCovariate) and variable != baseline_name:
            return cov.temporal_scope == "session"
        return False

    # A collapsed response unit cannot carry session-scoped covariates.
    if collapsed:
        invalid_scope: set[str] = set()
        for variable in covariates_used:
            if not _is_per_row(variable):
                continue
            diag.error(
                "session_scope_in_collapsed_unit",
                f"covariate {variable!r} has temporal_scope='session' but "
                f"response_unit={spec.response_unit!r} collapses the session pair; "
                "declare temporal_scope='subject_mean' or 'delta'",
            )
            invalid_scope.add(variable)
        covariates_used = [name for name in covariates_used if name not in invalid_scope]

    for subject in sorted(rows_by_subject):
        per_session = rows_by_subject[subject]
        pair_sessions = [s for s in ident.session_pair if s in per_session]
        entry = resolved[subject]

        # ---- missingness ------------------------------------------------
        row_missing: dict[str, list[str]] = {}
        for session in pair_sessions:
            missing_vars: list[str] = []
            for variable in used:
                if variable in (ident.subject, ident.session, ident.map_id):
                    continue
                record = per_session[session]
                if _is_missing(record.get(variable)):
                    if variable in resolvable:
                        cov_entry = entry.get(variable)
                        available = (
                            cov_entry["per_session"] if cov_entry is not None else {}
                        )
                        if available:
                            # a subject-level value exists on another row of the
                            # same subject: keep this row and report the borrow
                            borrowed_values.append(f"{subject}:{variable}@{session}")
                            continue
                    missing_vars.append(variable)
            row_missing[session] = missing_vars

        # subject-level covariate availability
        subject_values: dict[str, Any] = {}
        subject_missing: list[str] = []
        for variable in covariates_used:
            cov_entry = entry.get(variable)
            if cov_entry is None:
                continue
            if _is_per_row(variable):
                continue  # resolved per row below
            value, reason = _subject_covariate_value(spec, subject, variable, cov_entry, diag)
            if reason is not None:
                subject_missing.append(reason)
            else:
                subject_values[variable] = value

        if collapsed:
            missing_sessions = [s for s in ident.session_pair if s not in per_session]
            if missing_sessions:
                exclusions.append(
                    ExclusionRecord(
                        subject=subject,
                        sessions=tuple(sorted(per_session)),
                        reason="missing_session",
                        detail=(
                            f"response_unit {spec.response_unit!r} requires both sessions "
                            f"{list(ident.session_pair)}; missing {missing_sessions}"
                        ),
                    )
                )
                continue
            bad_rows = [s for s in ident.session_pair if row_missing.get(s)]
            if bad_rows:
                detail = "; ".join(
                    f"{s}: missing {row_missing[s]}" for s in bad_rows
                )
                exclusions.append(
                    ExclusionRecord(
                        subject=subject,
                        sessions=tuple(ident.session_pair),
                        reason="missing_value",
                        detail=f"complete-case required; {detail}",
                    )
                )
                continue
            if subject_missing:
                exclusions.append(
                    ExclusionRecord(
                        subject=subject,
                        sessions=tuple(ident.session_pair),
                        reason="missing_value",
                        detail="complete-case required; " + "; ".join(sorted(subject_missing)),
                    )
                )
                continue

            pre_record = per_session[ident.pre_session]
            post_record = per_session[ident.post_session]
            label = (
                spec.delta_label
                if spec.response_unit == "delta"
                else spec.subject_mean_label
            )
            pre_map = _as_text(pre_record[ident.map_id])
            post_map = _as_text(post_record[ident.map_id])
            record: dict[str, Any] = {
                ident.subject: subject,
                ident.session: label,
                ident.map_id: f"{pre_map}|{post_map}",
                "map_id_pre": pre_map,
                "map_id_post": post_map,
                spec.grouping.variable: _as_text(pre_record[spec.grouping.variable]),
            }
            if spec.baseline is not None:
                record["baseline_map_id"] = pre_map
            values: dict[str, Any] = {
                spec.grouping.variable: _as_text(pre_record[spec.grouping.variable]),
                # A collapsed row has no real session; the label keeps a wrongly
                # declared session term all-zero (constant column) instead of
                # crashing. The session term itself is already rejected.
                ident.session: label,
            }
            for variable in covariates_used:
                record[variable] = subject_values[variable]
                values[variable] = subject_values[variable]
            analysis_records.append(record)
            design_values.append(values)
            continue

        # ---- session response unit -------------------------------------
        if subject_missing:
            exclusions.append(
                ExclusionRecord(
                    subject=subject,
                    sessions=tuple(sorted(per_session)),
                    reason="missing_value",
                    detail="complete-case required; " + "; ".join(sorted(subject_missing)),
                )
            )
            continue
        for session in sorted(per_session, key=lambda s: session_order.get(s, 99)):
            record_in = per_session[session]
            if row_missing.get(session):
                exclusions.append(
                    ExclusionRecord(
                        subject=subject,
                        sessions=(session,),
                        reason="missing_value",
                        detail=(
                            "complete-case required; missing "
                            + ", ".join(row_missing[session])
                        ),
                    )
                )
                continue
            record = {
                ident.subject: subject,
                ident.session: session,
                ident.map_id: _as_text(record_in[ident.map_id]),
                spec.grouping.variable: _as_text(record_in[spec.grouping.variable]),
            }
            values = {
                spec.grouping.variable: _as_text(record_in[spec.grouping.variable]),
                ident.session: session,
            }
            row_ok = True
            for variable in covariates_used:
                cov_entry = entry.get(variable)
                if cov_entry is not None and _is_per_row(variable):
                    raw = record_in[variable]
                    if cov_entry["kind"] == "categorical":
                        record[variable] = _as_text(raw)
                        values[variable] = _as_text(raw)
                        continue
                    numeric = _numeric_check([raw], variable, subject, diag)
                    if numeric is None:
                        exclusions.append(
                            ExclusionRecord(
                                subject=subject,
                                sessions=(session,),
                                reason="non_numeric_covariate",
                                detail=f"covariate {variable!r} is not numeric",
                            )
                        )
                        row_ok = False
                        break
                    record[variable] = numeric[0]
                    values[variable] = numeric[0]
                else:
                    record[variable] = subject_values[variable]
                    values[variable] = subject_values[variable]
            if not row_ok:
                continue
            analysis_records.append(record)
            design_values.append(values)

    return analysis_records, design_values, exclusions, covariates_used, borrowed_values


def compile_model(
    spec: ModelSpec,
    data: Any,
    *,
    estimability_tol: float = DEFAULT_ESTIMABILITY_TOL,
) -> CompiledModel:
    """Compile ``spec`` against an analysis table.

    Never raises for data or model problems: every problem is returned as an
    actionable :class:`Diagnostic` in ``CompiledModel.errors``.  Structural spec
    problems raise :class:`ModelSpecError` when the spec is built.

    Use :func:`compile_model_strict` (or ``CompiledModel.raise_for_errors()``)
    before any downstream fitting: compilation is fail-closed, not fail-open.
    """
    if not isinstance(spec, ModelSpec):
        raise ModelSpecError("spec must be a ModelSpec instance")
    if not isinstance(estimability_tol, (int, float)) or not 0 < float(estimability_tol) < 1:
        raise ModelSpecError("estimability_tol must be a float in (0, 1)")
    estimability_tol = float(estimability_tol)

    diag = _Diagnostics()
    _check_support(spec, diag)

    frame = _as_frame(data)
    ident = spec.identifiers
    used = _used_variables(spec)

    empty_table = pd.DataFrame()
    fatal = not _coerce_identifiers(frame, spec, diag)

    if not fatal:
        for variable in used:
            if variable in (ident.subject, ident.session, ident.map_id):
                continue
            if variable not in frame.columns:
                diag.error(
                    "missing_column",
                    f"model variable {variable!r} is not present in the analysis table",
                )
                fatal = True

    declared_covariates = _declared_covariate_order(spec)
    for name in declared_covariates:
        if name not in used:
            diag.warn(
                "unused_variable",
                f"declared covariate {name!r} is not used by main_effects or any contrast; "
                "it is not required and is not retained in the analysis table",
            )

    if fatal:
        return _empty_compiled(spec, diag, estimability_tol, empty_table)

    _validate_levels(frame, spec, diag)

    # -- group rows by subject ------------------------------------------
    records: list[dict[str, Any]] = []
    for position, row in enumerate(frame.to_dict(orient="records")):
        record = dict(row)
        record["__position"] = position
        records.append(record)

    rows_by_subject: dict[str, dict[str, dict[str, Any]]] = {}
    for record in records:
        subject = _as_text(record[ident.subject])
        session = _as_text(record[ident.session])
        rows_by_subject.setdefault(subject, {})[session] = record

    resolved = _resolve_covariate_values(spec, rows_by_subject, used, diag)

    collapsed = spec.response_unit in COLLAPSED_RESPONSE_UNITS
    (
        analysis_records,
        design_values,
        exclusions,
        covariates_used,
        borrowed_values,
    ) = _build_analysis_rows(
        spec, rows_by_subject, resolved, used, declared_covariates, diag
    )

    if borrowed_values:
        diag.warn(
            "covariate_from_available_session",
            "a subject-level covariate was blank on some row(s) and took its value "
            f"from another row of the same subject: {sorted(borrowed_values)[:20]}",
        )

    # -- cohort counts ---------------------------------------------------
    group_var = spec.grouping.variable
    by_group: dict[str, int] = {level: 0 for level in spec.grouping.levels}
    by_session: dict[str, int] = {}
    by_group_session: dict[str, int] = {}
    subjects_by_group: dict[str, set[str]] = {level: set() for level in spec.grouping.levels}
    for record in analysis_records:
        group_value = record[group_var]
        session_value = record[ident.session]
        by_group[group_value] = by_group.get(group_value, 0) + 1
        by_session[session_value] = by_session.get(session_value, 0) + 1
        key = f"{group_var}={group_value}|{ident.session}={session_value}"
        by_group_session[key] = by_group_session.get(key, 0) + 1
        subjects_by_group.setdefault(group_value, set()).add(record[ident.subject])

    cohort_counts = {
        "n_rows": len(analysis_records),
        "n_subjects": len({r[ident.subject] for r in analysis_records}),
        "by_group": by_group,
        "by_session": by_session,
        "by_group_session": by_group_session,
        "n_subjects_by_group": {k: len(v) for k, v in subjects_by_group.items()},
        "excluded_records": len(exclusions),
        "excluded_subjects": len({e.subject for e in exclusions}),
    }

    # -- single-wave subjects (session unit only) ------------------------
    # A subject that contributes only one of the two declared sessions is NOT
    # excluded: a long-format MixedLM handles unbalanced repeated measures.
    # The missing wave is reported separately so it is never silent.
    rows_per_subject: dict[str, int] = {}
    for record in analysis_records:
        rows_per_subject[record[ident.subject]] = (
            rows_per_subject.get(record[ident.subject], 0) + 1
        )
    single_wave_subjects = (
        sorted(subject for subject, count in rows_per_subject.items() if count < 2)
        if not collapsed
        else []
    )
    cohort_counts["single_wave_subjects"] = single_wave_subjects
    if single_wave_subjects:
        diag.warn(
            "missing_session_retained",
            "subject(s) contribute only one of the declared sessions "
            f"{list(ident.session_pair)} and are retained: {single_wave_subjects[:20]}; "
            "the absent wave is not imputed and no row is created for it",
        )

    present_groups = [level for level in spec.grouping.levels if by_group.get(level, 0) > 0]
    if len(present_groups) < 2:
        diag.error(
            "too_few_groups",
            f"only {len(present_groups)} grouping level(s) present in the analysis rows "
            f"({present_groups}); at least two are required",
        )

    # -- empty cells -----------------------------------------------------
    cell_levels: list[tuple[str, str]] = []
    if spec.response_unit == "session":
        for level in spec.grouping.levels:
            for session in ident.session_pair:
                cell_levels.append((level, session))
    else:
        label = spec.delta_label if spec.response_unit == "delta" else spec.subject_mean_label
        for level in spec.grouping.levels:
            cell_levels.append((level, label))

    empty_cells: list[str] = []
    for level, session in cell_levels:
        key = f"{group_var}={level}|{ident.session}={session}"
        if by_group_session.get(key, 0) == 0:
            empty_cells.append(key)
    session_in_model = ident.session in spec.main_effects or any(
        ident.session in (t.left, t.right) for t in spec.interactions
    )
    group_in_model = group_var in spec.main_effects or any(
        group_var in (t.left, t.right) for t in spec.interactions
    )
    for key in empty_cells:
        if group_in_model and (session_in_model or collapsed):
            diag.error(
                "empty_cell",
                f"design cell {key} has no observations; the cell is not estimable",
            )
        else:
            diag.warn("empty_cell", f"cell {key} has no observations")

    if not collapsed:
        counts = list(by_group_session.values())
        if counts and len(set(counts)) > 1:
            diag.warn(
                "unbalanced_design",
                "group x session cell counts are unbalanced: "
                + ", ".join(f"{k}={v}" for k, v in sorted(by_group_session.items())),
            )
    for key, count in sorted(by_group_session.items()):
        if count < 3:
            diag.warn("small_cell", f"cell {key} has only {count} observation(s)")

    # -- transforms ------------------------------------------------------
    transforms: dict[str, tuple[float, float]] = {}
    transform_report: dict[str, dict[str, Any]] = {}
    constant_reported: set[str] = set()
    for variable in covariates_used:
        cov = spec.continuous_variables().get(variable)
        if cov is None:
            continue
        column = [values[variable] for values in design_values]
        numeric = _numeric_check(column, variable, "<analysis rows>", diag)
        if numeric is None:
            continue
        array = np.asarray(numeric, dtype=float)
        policy = cov.standardization
        center = 0.0
        scale = 1.0
        if array.size:
            spread = float(np.max(array) - np.min(array))
            if spread <= _ZERO_TOL * max(1.0, float(np.max(np.abs(array)))):
                diag.error(
                    "constant_covariate",
                    f"continuous covariate {variable!r} is constant across the analysis rows "
                    f"(value {float(array[0])!r}); it cannot be adjusted for",
                )
                constant_reported.add(variable)
                center = float(array[0])
                scale = 1.0
            elif policy in ("center", "zscore"):
                center = float(np.mean(array))
                if policy == "zscore":
                    sd = float(np.std(array, ddof=1))
                    if sd <= 0:
                        diag.error(
                            "constant_covariate",
                            f"continuous covariate {variable!r} has zero variance; "
                            "zscore standardization is undefined",
                        )
                        constant_reported.add(variable)
                    else:
                        scale = sd
        transforms[variable] = (center, scale)
        transform_report[variable] = {
            "standardization": policy,
            "center": center,
            "scale": scale,
        }

    # -- design layout ---------------------------------------------------
    categorical = {
        name: (levels, reference)
        for name, (levels, reference) in spec.categorical_variables().items()
        if levels or name in (group_var, ident.session)
    }
    # discover levels for nuisances that did not declare any
    for nuis in spec.categorical_nuisances:
        if nuis.levels:
            continue
        observed = sorted(
            {_as_text(values[nuis.name]) for values in design_values if nuis.name in values}
        )
        if nuis.reference not in observed:
            diag.error(
                "invalid_level",
                f"categorical nuisance {nuis.name!r} reference level {nuis.reference!r} "
                f"does not occur in the analysis rows (observed {observed})",
            )
        if not observed:
            observed = [nuis.reference]
        categorical[nuis.name] = (tuple(observed), nuis.reference)

    columns: list[_ColumnSpec] = [_ColumnSpec(name=RESERVED_DESIGN_COLUMN, kind="intercept")]
    for effect in spec.main_effects:
        if effect in categorical:
            levels, reference = categorical[effect]
            for level in levels:
                if level == reference:
                    continue
                columns.append(
                    _ColumnSpec(
                        name=f"{effect}[T.{level}]",
                        kind="treatment",
                        variables=(effect,),
                        levels=(level,),
                    )
                )
        elif effect in transforms:
            columns.append(
                _ColumnSpec(name=effect, kind="continuous", variables=(effect,))
            )
        else:
            diag.error(
                "unknown_variable",
                f"main effect {effect!r} is neither a categorical factor nor a "
                "continuous covariate of the compiled design",
            )

    for term in spec.interactions:
        components: list[tuple[str, str, str]] = []
        for variable in (term.left, term.right):
            if variable in categorical:
                levels, reference = categorical[variable]
                for level in levels:
                    if level == reference:
                        continue
                    components.append(("treatment", variable, level))
            elif variable in transforms:
                components.append(("continuous", variable, ""))
            else:
                diag.error(
                    "unknown_variable",
                    f"interaction variable {variable!r} is not part of the compiled design",
                )
        if len(components) < 2:
            continue
        # product of the two component blocks
        left_components = [
            c for c in components if c[1] == term.left
        ]
        right_components = [
            c for c in components if c[1] == term.right
        ]
        for left_component in left_components:
            for right_component in right_components:
                left_name = (
                    f"{left_component[1]}[T.{left_component[2]}]"
                    if left_component[0] == "treatment"
                    else left_component[1]
                )
                right_name = (
                    f"{right_component[1]}[T.{right_component[2]}]"
                    if right_component[0] == "treatment"
                    else right_component[1]
                )
                columns.append(
                    _ColumnSpec(
                        name=f"{left_name}:{right_name}",
                        kind="interaction",
                        variables=(term.left, term.right),
                        components=(left_component, right_component),
                    )
                )

    names = [column.name for column in columns]
    if len(set(names)) != len(names):
        duplicated = sorted({n for n in names if names.count(n) > 1})
        diag.error(
            "duplicate_columns",
            f"design column name(s) {duplicated} are produced more than once",
        )

    layout = _Layout(columns, transforms, categorical)

    design_column_specs: tuple[dict[str, Any], ...] = tuple(
        {
            "index": index,
            "name": column.name,
            "kind": column.kind,
            "variables": list(column.variables),
            "levels": list(column.levels),
            "components": [list(component) for component in column.components],
        }
        for index, column in enumerate(columns)
    )

    if design_values:
        matrix = np.vstack([layout.encode(values) for values in design_values])
    else:
        matrix = np.zeros((0, len(columns)), dtype=float)

    # -- numeric diagnostics --------------------------------------------
    diagnostics = _design_diagnostics(matrix, columns, diag, estimability_tol, constant_reported)

    if spec.baseline is not None:
        baseline_variable = spec.baseline.name
        baseline_columns = [
            spec_entry
            for spec_entry in design_column_specs
            if baseline_variable in spec_entry["variables"]
        ]
        diagnostics.update(
            {
                "baseline_variable": baseline_variable,
                "baseline_standardization": spec.baseline.standardization,
                "baseline_design_columns": [entry["name"] for entry in baseline_columns],
                "baseline_column_specs": baseline_columns,
                # The scalar baseline column in ``design_matrix`` comes from the
                # *table* and exists only so the compiler can reject a cohort
                # with a missing / non-numeric / constant baseline.  A voxelwise
                # engine must rebuild these columns from ``baseline_map_id`` at
                # every voxel and recompute center / scale per voxel.
                "baseline_scalar_is_cohort_precheck_only": True,
                "baseline_voxelwise_source": "baseline_map_id",
                "baseline_rebuild_required": True,
            }
        )
        mismatched = [
            record[ident.subject]
            for record in analysis_records
            if record.get("baseline_map_id") != record.get("map_id_pre")
        ]
        if mismatched:
            diag.error(
                "baseline_map_id_mismatch",
                "baseline_map_id must be the pre-session map of the same subject; "
                f"mismatch for {sorted(mismatched)[:10]}",
            )

    n_rows = int(matrix.shape[0])
    n_cols = int(matrix.shape[1])
    rank = int(diagnostics["rank"])

    # -- residual degrees of freedom (reported, and practically warned) ---
    if spec.estimator in ("ols", "ancova"):
        residual_df_value: int | None = max(0, n_rows - rank)
        residual_df_rule = "N - rank(design)"
    elif spec.estimator == "pooled_delta_t":
        residual_df_value = _pooled_delta_df(spec, by_group)
        residual_df_rule = "n1 + n2 - 2"
    else:  # mixedlm -> df-corrected Wald, see _residual_df_policy
        residual_df_value = None
        residual_df_rule = "between_within_random_intercept"
    diagnostics["residual_df"] = residual_df_value
    diagnostics["residual_df_rule"] = residual_df_rule
    if (
        residual_df_value is not None
        and n_rows
        and residual_df_value < SMALL_RESIDUAL_DF_WARN
    ):
        diag.warn(
            "small_residual_df",
            f"residual degrees of freedom {residual_df_value} ({residual_df_rule}) is "
            f"below the practical threshold {SMALL_RESIDUAL_DF_WARN}; the t distribution "
            "is heavy-tailed at this size and the t->Z conversion is a poor approximation",
        )

    if n_rows and n_rows <= n_cols:
        diag.error(
            "too_few_observations",
            f"{n_rows} analysis row(s) for {n_cols} design column(s); at least "
            f"{n_cols + 1} rows are required",
        )
    if cohort_counts["n_subjects"] < 2 and n_rows:
        diag.error(
            "too_few_subjects",
            f"only {cohort_counts['n_subjects']} subject(s) in the analysis rows; "
            "at least two are required",
        )
    if spec.estimator == "mixedlm" and n_rows:
        repeated = [
            subject
            for subject, per_session in rows_by_subject.items()
            if sum(
                1
                for session in per_session
                if any(
                    r[ident.subject] == subject and r[ident.session] == session
                    for r in analysis_records
                )
            )
            >= 2
        ]
        if not repeated:
            diag.error(
                "random_intercept_unidentifiable",
                "no subject contributes two or more analysis rows; a random subject "
                "intercept cannot be identified",
            )
    if spec.estimator == "pooled_delta_t" and n_rows:
        for level in spec.grouping.levels:
            if by_group.get(level, 0) < 2:
                diag.error(
                    "too_few_observations",
                    f"group {level!r} has {by_group.get(level, 0)} analysis row(s); "
                    "the validated two-group delta test needs at least two per group",
                )

    # -- contrasts --------------------------------------------------------
    compiled_contrasts = _compile_contrasts(
        spec, layout, matrix, diag, estimability_tol, collapsed
    )

    # -- analysis table ---------------------------------------------------
    table_columns: list[str] = [ident.subject, ident.session, ident.map_id]
    if collapsed:
        table_columns.extend(["map_id_pre", "map_id_post"])
    if spec.baseline is not None:
        table_columns.append("baseline_map_id")
    table_columns.append(group_var)
    table_columns.extend(covariates_used)
    analysis_table = pd.DataFrame(analysis_records, columns=table_columns)

    # -- random effects / df policy / inference plan ----------------------
    random_effects: tuple[dict[str, Any], ...] = ()
    if spec.random_intercept is not None:
        random_effects = (
            {
                "kind": "subject_intercept",
                "grouping": spec.random_intercept.grouping,
                "n_groups": cohort_counts["n_subjects"],
                "supported_estimators": ["mixedlm"],
                "fit_deferred": True,
            },
        )

    residual_df_policy = _residual_df_policy(spec, n_rows, rank, by_group)
    inference_plan = _inference_plan(spec, n_rows, rank, diag, by_group)

    # -- hashes -----------------------------------------------------------
    hashes = _hashes(spec, analysis_records, exclusions, columns, matrix, compiled_contrasts)

    return CompiledModel(
        schema_version=SCHEMA_VERSION,
        spec=spec,
        response_unit=spec.response_unit,
        estimator=spec.estimator,
        analysis_table=analysis_table,
        design_columns=tuple(names),
        design_matrix=matrix,
        contrasts=tuple(compiled_contrasts),
        reference_levels={
            name: reference for name, (_levels, reference) in sorted(categorical.items())
        },
        covariate_transforms=transform_report,
        random_effects=random_effects,
        residual_df_policy=residual_df_policy,
        inference_plan=inference_plan,
        cohort_counts=cohort_counts,
        exclusions=tuple(exclusions),
        diagnostics=diagnostics,
        errors=tuple(diag.errors),
        warnings=tuple(diag.warnings),
        hashes=hashes,
        design_column_specs=design_column_specs,
    )


def compile_model_strict(
    spec: ModelSpec,
    data: Any,
    *,
    estimability_tol: float = DEFAULT_ESTIMABILITY_TOL,
) -> CompiledModel:
    """Compile and raise :class:`ModelCompileError` when any error was found."""
    compiled = compile_model(spec, data, estimability_tol=estimability_tol)
    return compiled.raise_for_errors()


def _empty_compiled(
    spec: ModelSpec, diag: _Diagnostics, estimability_tol: float, table: pd.DataFrame
) -> CompiledModel:
    diagnostics = {
        "rank": 0,
        "n_columns": 0,
        "n_rows": 0,
        "condition_number": None,
        "singular_value_min": None,
        "singular_value_max": None,
        "constant_columns": [],
        "duplicate_columns": [],
        "collinear_columns": [],
        "empty_cells": [],
        "estimability_tolerance": estimability_tol,
        "high_condition_number_threshold": HIGH_CONDITION_NUMBER_WARN,
        "small_residual_df_threshold": SMALL_RESIDUAL_DF_WARN,
        "residual_df": None,
        "residual_df_rule": None,
    }
    return CompiledModel(
        schema_version=SCHEMA_VERSION,
        spec=spec,
        response_unit=spec.response_unit,
        estimator=spec.estimator,
        analysis_table=table,
        design_columns=(),
        design_matrix=np.zeros((0, 0), dtype=float),
        contrasts=(),
        reference_levels={},
        covariate_transforms={},
        random_effects=(),
        residual_df_policy=_residual_df_policy(spec, 0, 0, {}),
        inference_plan=_inference_plan(spec, 0, 0, diag, {}),
        cohort_counts={
            "n_rows": 0,
            "n_subjects": 0,
            "by_group": {},
            "by_session": {},
            "by_group_session": {},
            "n_subjects_by_group": {},
            "excluded_records": 0,
            "excluded_subjects": 0,
            "single_wave_subjects": [],
        },
        exclusions=(),
        diagnostics=diagnostics,
        errors=tuple(diag.errors),
        warnings=tuple(diag.warnings),
        hashes=_hashes(spec, [], [], [], np.zeros((0, 0)), []),
    )


def _design_diagnostics(
    matrix: np.ndarray,
    columns: Sequence[_ColumnSpec],
    diag: _Diagnostics,
    estimability_tol: float,
    constant_reported: set[str],
) -> dict[str, Any]:
    names = [column.name for column in columns]
    n_rows, n_cols = matrix.shape

    constant_columns: list[str] = []
    duplicate_pairs: list[list[str]] = []
    if n_rows:
        for index, name in enumerate(names):
            if name == RESERVED_DESIGN_COLUMN:
                continue
            column = matrix[:, index]
            if column.size and np.allclose(column, column[0], rtol=0.0, atol=_ZERO_TOL):
                constant_columns.append(name)
        for i in range(n_cols):
            for j in range(i + 1, n_cols):
                if np.allclose(matrix[:, i], matrix[:, j], rtol=0.0, atol=_ZERO_TOL):
                    duplicate_pairs.append([names[i], names[j]])

    rank = 0
    singular_min: float | None = None
    singular_max: float | None = None
    condition: float | None = None
    collinear: list[str] = []
    if n_rows and n_cols:
        singular = np.linalg.svd(matrix, compute_uv=False)
        singular_max = float(singular[0])
        singular_min = float(singular[-1])
        threshold = _RANK_TOL * singular_max if singular_max > 0 else 0.0
        rank = int(np.sum(singular > threshold))
        if rank < n_cols:
            # the condition number of a rank-deficient design is not meaningful
            condition = None
        elif singular_min > 0:
            ratio = singular_max / singular_min
            condition = float(ratio) if math.isfinite(ratio) else None
        if rank < n_cols:
            _u, _s, vt = np.linalg.svd(matrix, full_matrices=True)
            null_basis = vt[rank:]
            involved: set[str] = set()
            for vector in null_basis:
                for index, loading in enumerate(vector):
                    if abs(float(loading)) > 1e-8:
                        involved.add(names[index])
            collinear = sorted(involved)

    for name in constant_columns:
        variable = name.split("[")[0].split(":")[0]
        if variable in constant_reported:
            continue
        diag.error(
            "constant_column",
            f"design column {name!r} is constant across the analysis rows",
        )
    if duplicate_pairs:
        diag.error(
            "duplicate_columns",
            f"design column(s) {duplicate_pairs[:5]} are duplicates; the corresponding "
            "effects are not separately estimable",
        )
    if n_rows and n_cols and rank < n_cols:
        diag.error(
            "rank_deficiency",
            f"design matrix is rank deficient: rank {rank} < {n_cols} column(s); "
            f"involved column(s): {collinear}",
        )
    if condition is not None and condition > HIGH_CONDITION_NUMBER_WARN:
        # Practical warning only: the exact rank / estimability errors above
        # stay authoritative.  A badly conditioned but full-rank design is
        # still fitted, and the warning makes the loss of precision visible.
        diag.warn(
            "high_condition_number",
            f"design condition number {condition:.4g} exceeds the practical threshold "
            f"{HIGH_CONDITION_NUMBER_WARN:.4g}; the fit is numerically uncomfortable "
            "(roughly four or more lost significant digits)",
        )

    return {
        "rank": rank,
        "n_columns": n_cols,
        "n_rows": n_rows,
        "condition_number": condition,
        "singular_value_min": singular_min,
        "singular_value_max": singular_max,
        "constant_columns": constant_columns,
        "duplicate_columns": duplicate_pairs,
        "collinear_columns": collinear,
        "empty_cells": [],
        "estimability_tolerance": estimability_tol,
        "high_condition_number_threshold": HIGH_CONDITION_NUMBER_WARN,
        "small_residual_df_threshold": SMALL_RESIDUAL_DF_WARN,
    }


def _estimable(matrix: np.ndarray, vector: np.ndarray, tol: float) -> bool:
    """Row-space estimability test via the Moore-Penrose projection."""
    if matrix.size == 0:
        return False
    pinv = np.linalg.pinv(matrix, rcond=tol)
    projector = pinv @ matrix
    residual = vector - projector @ vector
    return bool(
        np.linalg.norm(residual) <= tol * max(1.0, float(np.linalg.norm(vector)))
    )


def _compile_contrasts(
    spec: ModelSpec,
    layout: _Layout,
    matrix: np.ndarray,
    diag: _Diagnostics,
    estimability_tol: float,
    collapsed: bool,
) -> list[CompiledContrast]:
    ident = spec.identifiers
    names = layout.names
    categorical = layout.categorical
    continuous_names = set(layout.transforms)
    model_terms = set(spec.main_effects)

    out: list[CompiledContrast] = []
    for contrast in spec.contrasts:
        errors_before = len(diag.errors)
        vector = np.zeros(len(names), dtype=float)
        used_cells: list[tuple[tuple[tuple[str, str], ...], float]] = []
        seen_cells: set[tuple[tuple[str, str], ...]] = set()

        total = 0.0
        for cell in contrast.cells:
            # Cell level order is semantically irrelevant, so the duplicate key
            # is normalised: ("group","W")+("session","s2") and the permuted
            # spelling name the same cell.
            key = tuple(sorted(cell.levels))
            if key in seen_cells:
                diag.error(
                    "duplicate_cell",
                    f"contrast {contrast.name!r} lists the cell {dict(cell.levels)} more "
                    "than once; combine the weights into a single cell entry",
                )
                continue
            seen_cells.add(key)
            values = layout.default_values()
            ok = True
            for variable, level in cell.levels:
                if variable == ident.session and collapsed:
                    diag.error(
                        "contrast_session_in_collapsed_unit",
                        f"contrast {contrast.name!r} references the session/time variable "
                        f"{variable!r}, which does not exist for response_unit "
                        f"{spec.response_unit!r}",
                    )
                    ok = False
                    continue
                if variable not in model_terms:
                    diag.error(
                        "contrast_variable_not_in_model",
                        f"contrast {contrast.name!r} references variable {variable!r}, "
                        f"which is not in main_effects {list(spec.main_effects)}",
                    )
                    ok = False
                    continue
                if variable in categorical:
                    levels, _reference = categorical[variable]
                    if level not in levels:
                        diag.error(
                            "contrast_invalid_level",
                            f"contrast {contrast.name!r} uses level {level!r} of "
                            f"{variable!r}; declared levels are {list(levels)}",
                        )
                        ok = False
                        continue
                    values[variable] = level
                elif variable in continuous_names:
                    diag.error(
                        "contrast_invalid_level",
                        f"contrast {contrast.name!r} assigns a level to the continuous "
                        f"variable {variable!r}; use covariate_weights instead",
                    )
                    ok = False
                else:  # pragma: no cover - guarded by spec validation
                    diag.error(
                        "contrast_variable_not_in_model",
                        f"contrast {contrast.name!r} references unknown variable {variable!r}",
                    )
                    ok = False
            if not ok:
                continue
            vector += cell.weight * layout.encode(values)
            total += cell.weight
            used_cells.append((tuple(cell.levels), cell.weight))

        if contrast.cells and abs(total) > _ZERO_SUM_TOL:
            diag.error(
                "contrast_not_zero_sum",
                f"contrast {contrast.name!r} cell weights sum to {total!r}; a comparison "
                "contrast must sum to zero so that it is invariant to the intercept",
            )

        for variable, weight in contrast.covariate_weights:
            if variable not in continuous_names:
                diag.error(
                    "contrast_unknown_covariate",
                    f"contrast {contrast.name!r} puts a weight on {variable!r}, which is "
                    "not a continuous covariate of the compiled design",
                )
                continue
            if variable not in model_terms:
                diag.error(
                    "contrast_variable_not_in_model",
                    f"contrast {contrast.name!r} weights covariate {variable!r}, which is "
                    "not in main_effects",
                )
                continue
            vector[names.index(variable)] += weight

        if not contrast.cells and not contrast.covariate_weights:
            diag.error(
                "empty_contrast",
                f"contrast {contrast.name!r} has neither cell weights nor covariate weights",
            )

        if not np.any(vector):
            estimable = False
            if len(diag.errors) == errors_before:
                diag.error(
                    "empty_contrast",
                    f"contrast {contrast.name!r} compiled to an all-zero weight vector",
                )
        else:
            estimable = _estimable(matrix, vector, estimability_tol)
            if not estimable:
                diag.error(
                    "nonestimable_contrast",
                    f"contrast {contrast.name!r} is not estimable: its weight vector is "
                    "not in the row space of the design matrix",
                )

        out.append(
            CompiledContrast(
                name=contrast.name,
                kind=contrast.kind,
                column_names=tuple(names),
                weights=tuple(float(v) for v in vector),
                estimable=estimable,
                interpretation=_interpret(contrast, used_cells, layout, collapsed, model_terms),
                cells=contrast.cells,
                covariate_weights=contrast.covariate_weights,
            )
        )
    return out


def _interpret(
    contrast: Contrast,
    used_cells: Sequence[tuple[tuple[tuple[str, str], ...], float]],
    layout: _Layout,
    collapsed: bool,
    model_terms: set[str],
) -> str:
    """Deterministic, worded sign interpretation of a contrast."""
    positive: list[str] = []
    negative: list[str] = []
    listed: list[str] = []
    for levels, weight in used_cells:
        label = " & ".join(f"{var}={level}" for var, level in levels)
        listed.append(f"{label} ({weight:+g})")
        if weight > 0:
            positive.append(f"{label} ({weight:+g})")
        elif weight < 0:
            negative.append(f"{label} ({weight:+g})")
    parts: list[str] = []
    if used_cells:
        parts.append("weighted cell comparison: " + "; ".join(listed))
        parts.append(
            "positive values mean the + cells are larger than the - cells "
            f"(+ : {positive}; - : {negative})"
        )
    if contrast.covariate_weights:
        parts.append(
            "covariate slope weights: "
            + ", ".join(f"{name} x {weight:+g}" for name, weight in contrast.covariate_weights)
        )
    defaults = []
    for variable, (_levels, reference) in sorted(layout.categorical.items()):
        if variable not in model_terms:
            continue
        defaults.append(f"{variable}={reference}")
    if defaults:
        parts.append(
            "factors not named by a cell are held at their reference level: "
            + ", ".join(defaults)
        )
    if layout.transforms:
        parts.append(
            "continuous covariates are evaluated at their declared centering reference"
        )
    if collapsed:
        parts.append("response unit is collapsed to one row per subject")
    return ". ".join(parts) + "."


def _pooled_delta_df(spec: ModelSpec, group_counts: Mapping[str, int] | None) -> int | None:
    """``n1 + n2 - 2`` for the pooled (equal-variance) independent t test."""
    if not group_counts:
        return None
    sizes = [int(group_counts.get(level, 0)) for level in spec.grouping.levels]
    if len(sizes) != 2 or any(size <= 0 for size in sizes):
        return None
    return sizes[0] + sizes[1] - 2


def _residual_df_policy(
    spec: ModelSpec,
    n_rows: int,
    rank: int,
    group_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    estimator = spec.estimator
    if estimator == "mixedlm":
        return {
            "estimator": estimator,
            "df_rule": "between_within_random_intercept",
            "uses_residual_df": False,
            "residual_df": None,
            "notes": (
                "MixedLM fixed effects are tested with a Wald ratio. The "
                "retained asymptotic normal reference is reported but is never "
                "used downstream: every contrast is referenced to a t "
                "distribution with an explicit between-within degrees of "
                "freedom (subjects - between parameters for a between-subject "
                "contrast, complete-subject rows - subjects - within parameters "
                "for a within-subject contrast, the minimum of the two for an "
                "interaction). This is a documented approximation, not a "
                "Satterthwaite / Kenward-Roger solution. The actual per-"
                "contrast df values are computed by the voxel engine."
            ),
        }
    if estimator in ("ols", "ancova"):
        df = max(0, n_rows - rank)
        return {
            "estimator": estimator,
            "df_rule": "n_minus_rank",
            "uses_residual_df": True,
            "residual_df": df,
            "formula": "N - rank(design)",
            "notes": (
                "OLS/ANCOVA t statistics use df = N - rank(design). Recorded here for the "
                "later t->Z conversion; no fitting happens in this stage."
            ),
        }
    return {
        "estimator": estimator,
        "df_rule": "n1_plus_n2_minus_2",
        "uses_residual_df": True,
        "residual_df": _pooled_delta_df(spec, group_counts),
        "formula": "n1 + n2 - 2",
        "equal_variances": True,
        "notes": (
            "The validated two-group delta path is a POOLED (equal-variance) independent "
            "t test with df = n1 + n2 - 2. It is deliberately not a Welch test and not "
            "Welch-Satterthwaite."
        ),
    }


def _inference_plan(
    spec: ModelSpec,
    n_rows: int,
    rank: int,
    diag: _Diagnostics,
    group_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    estimator = spec.estimator
    method = spec.inference
    plan: dict[str, Any] = {
        "method": method,
        "alpha": spec.alpha,
        "execution_supported": False,
        "stage": "compile-only",
        "failure_policy": "exclude_and_report",
        "notes": [],
    }
    if estimator == "mixedlm":
        plan.update(
            {
                "statistic": "wald_ratio_df_corrected",
                "statistic_scope": (
                    "downstream: this is the statistic behind the Z map handed "
                    "to FDR / pTFCE"
                ),
                "retained_asymptotic_statistic": "wald_ratio_asymptotic",
                "retained_asymptotic_scope": (
                    "retained for information only; never handed to inference"
                ),
                "distribution": (
                    "t with an explicit between-within degrees-of-freedom "
                    "value, converted to Z (the retained raw asymptotic Wald "
                    "ratio is NOT used downstream)"
                ),
                "ptfce_compatible": True,
                "ptfce_path": "voxelwise_mixedlm_wald_ratio_df_corrected",
                "requires_convergence_mask": True,
                "research_gate": (
                    "every mixedlm run (inference none / fdr / ptfce) requires "
                    "an explicit research acknowledgement"
                ),
                "approximation_labels": [
                    "parametric/analytic",
                    "large-sample approximation (raw asymptotic Wald ratio retained)",
                    "between-within degrees-of-freedom correction (approximate)",
                    "RESEARCH ONLY / NOT CALIBRATED",
                ],
            }
        )
        plan["notes"].append(
            "Voxels whose MixedLM fit fails to converge must be masked out and reported; "
            "they are never converted to t=0 / p=1."
        )
        plan["notes"].append(
            "The map handed to pTFCE / FDR is the wald_ratio_df_corrected Z "
            "(the Wald ratio referenced to a t distribution with the "
            "per-contrast between-within df, converted to Z), never the "
            "retained wald_ratio_asymptotic."
        )
    elif estimator in ("ols", "ancova"):
        df = max(0, n_rows - rank)
        ancova_ptfce = estimator == "ancova"
        plan.update(
            {
                "statistic": "ols_t",
                "distribution": "t",
                "ptfce_compatible": ancova_ptfce,
                "ptfce_path": "voxelwise_ancova_t_to_z" if ancova_ptfce else None,
                "requires_convergence_mask": False,
                "approximation_labels": ["parametric/analytic"],
                "statistic_conversion": {
                    "from": "t",
                    "to": "z",
                    "df_rule": "N - rank(design)",
                    "df": df,
                    "method": "normal approximation of the t statistic",
                },
            }
        )
        plan["notes"].append(
            "The t->Z conversion uses df = N - rank(design); the conversion itself is "
            "performed by a later stage."
        )
        if ancova_ptfce:
            plan["notes"].append(
                "pTFCE on this path consumes the voxelwise ANCOVA t converted to Z with "
                "df = N - rank(design); execution is deferred to a later stage."
            )
    else:
        plan.update(
            {
                "statistic": "pooled_t",
                "distribution": "t",
                "ptfce_compatible": True,
                "ptfce_path": "validated_two_group_delta",
                "requires_convergence_mask": False,
                "approximation_labels": ["parametric/analytic"],
                "equal_variances": True,
                "statistic_conversion": {
                    "from": "t",
                    "to": "z",
                    "df_rule": "n1 + n2 - 2",
                    "df": _pooled_delta_df(spec, group_counts),
                    "method": "normal approximation of the t statistic",
                },
            }
        )
        plan["notes"].append(
            "pTFCE on this path is the already validated two-group delta analysis. The "
            "test is a POOLED independent t with df = n1 + n2 - 2 (not Welch)."
        )
    if method == "ptfce" and not plan["ptfce_compatible"]:
        plan["notes"].append(
            f"pTFCE is not a validated input for estimator {estimator!r}; compilation "
            "reports this as an error."
        )
    return plan


def _hashes(
    spec: ModelSpec,
    analysis_records: Sequence[Mapping[str, Any]],
    exclusions: Sequence[ExclusionRecord],
    columns: Sequence[_ColumnSpec],
    matrix: np.ndarray,
    contrasts: Sequence[CompiledContrast],
) -> dict[str, str]:
    spec_hash = spec.spec_hash
    statistical_spec_hash = spec.statistical_hash
    cohort_hash = _sha256(
        canonical_json(
            {
                "rows": [dict(record) for record in analysis_records],
                "exclusions": [e.to_dict() for e in exclusions],
            }
        )
    )
    design_hash = _sha256(
        canonical_json(
            {
                "columns": [column.name for column in columns],
                "n_rows": int(matrix.shape[0]),
                "matrix": np.asarray(matrix, dtype=float).tolist(),
            }
        )
    )
    contrast_hash = _sha256(
        canonical_json(
            [
                {
                    "name": c.name,
                    "kind": c.kind,
                    "weights": {
                        name: weight for name, weight in zip(c.column_names, c.weights)
                    },
                }
                for c in contrasts
            ]
        )
    )
    # ``model_hash`` identifies a *run*, so it is built from the statistical
    # identity of the spec (no free-text name / description).  ``spec_hash``
    # stays available for callers that need the full payload identity.
    #
    # Stage 4: the hash also pins the numerical engine contract and the
    # inference metadata, so a run produced by an older engine (raw asymptotic
    # normal Wald-Z, no df correction, single fragile optimizer) can never be
    # resumed or mistaken for a current one.
    from .group_voxel_model_engine import ENGINE_VERSION, MIXEDLM_DF_RULE
    from .group_voxel_research_gate import RESEARCH_GATE_VERSION

    model_hash = _sha256(
        canonical_json(
            {
                "schema_version": SCHEMA_VERSION,
                "statistical_spec_hash": statistical_spec_hash,
                "cohort_hash": cohort_hash,
                "design_hash": design_hash,
                "contrast_hash": contrast_hash,
                "engine_version": ENGINE_VERSION,
                "mixedlm_df_rule": MIXEDLM_DF_RULE,
                "research_gate_version": RESEARCH_GATE_VERSION,
            }
        )
    )
    return {
        "spec_hash": spec_hash,
        "statistical_spec_hash": statistical_spec_hash,
        "cohort_hash": cohort_hash,
        "design_hash": design_hash,
        "contrast_hash": contrast_hash,
        "model_hash": model_hash,
        "engine_version": ENGINE_VERSION,
        "mixedlm_df_rule": MIXEDLM_DF_RULE,
        "research_gate_version": RESEARCH_GATE_VERSION,
    }
