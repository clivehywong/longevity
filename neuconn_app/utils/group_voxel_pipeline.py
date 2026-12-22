"""Shared Stage 3 orchestration for the custom voxelwise group model.

This module is the single place where the approved Stage 1 compiler, the
Stage 2 engines / I/O and the pTFCE adapter are wired together.  Both the
Streamlit builder and the executable CLI call **exactly these functions**, so
a preview and an execution can never compile a different model.

What lives here
---------------
* :func:`load_map_manifest` -- read the explicit ``map_id -> path`` manifest
  (never a glob, never a directory scan of the analysis inputs);
* :func:`join_participant_metadata` -- join the **full** participant metadata
  back onto the manifest rows by subject id, so continuous / categorical
  nuisance variables survive even when a filtered table dropped them;
* :class:`VoxelPlan` + :func:`plan_fingerprint` -- the configuration identity
  used to gate submission on a validated preview;
* :func:`preview_plan` -- compile with :func:`compile_model_strict` and return
  a JSON-serialisable preview (cohort before / after exclusions, per group and
  session counts, design column names, contrast vectors with a plain-language
  sign, rank / condition / estimability, residual df, random effects, response
  construction, inference compatibility, output path, model / cohort hashes);
* :func:`execute_plan` -- load, fit, write and apply inference
  (``none`` / ``fdr`` / ``ptfce``) with an explicit failure-fraction policy,
  an effective pTFCE mask (the run's brain mask AND engine valid mask), the
  **mandatory** current input / model / cohort hashes for the pTFCE resume
  and a terminal lifecycle recorded in the run's ``status.json``
  (``success`` / ``partial`` / ``failed`` / ``refused`` + ``inference_status``).
  Until that terminal record is written the run stays ``running``, so an
  interrupted run can never read back as a completed one.

Nothing here shells out except through the pTFCE adapter, nothing here touches
the network and nothing here has a default derivatives root, mask, host or
user path.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from .group_model_spec import (
    CompiledModel,
    ModelCompileError,
    ModelSpec,
    canonical_json,
    compile_model_strict,
)
from .group_ptfce_adapter import (
    PTFCEAdapterError,
    PTFCEConfig,
    PTFCERefusalError,
    run_ptfce_one_sided,
)
from .group_voxel_fdr import fdr_from_z
from .group_voxel_model_engine import (
    MIXEDLM_ASYMPTOTIC_STATISTIC,
    MIXEDLM_DF_RULE,
    MIXEDLM_DOWNSTREAM_STATISTIC,
    MixedLMPolicy,
    VoxelEngineError,
    VoxelFitResult,
)
from .group_voxel_research_gate import (
    CALIBRATION_STATUS,
    ResearchGateError,
    assert_research_gate,
    calibration_stamp,
    requires_research_acknowledgement,
)
from .group_voxel_run import (
    LIFECYCLE_FAILED,
    LIFECYCLE_PARTIAL,
    LIFECYCLE_REFUSED,
    LIFECYCLE_RUNNING,
    LIFECYCLE_SUCCESS,
    LIFECYCLE_SUMMARY_FAILED,
    MODEL_OUTPUTS_DIR,
    PTFCE_OUTPUTS_DIR,
    RUN_LIFECYCLE_VERSION,
    WRITTEN_LIFECYCLES,
    VoxelRunError,
    atomic_save_nifti,
    atomic_write_json,
    load_voxel_inputs,
    require_contained,
    run_resume_refusal,
    run_voxel_model,
    volume_from_masked,
    write_run_outputs,
)
from .run_fault_injection import fault_point

__all__ = [
    "PIPELINE_VERSION",
    "VoxelPipelineError",
    "VoxelPipelineRefusal",
    "FAILURE_FRACTION_POLICY",
    "DEFAULT_RUNTIME_SECONDS_PER_VOXEL",
    "MAP_PATH_COLUMN",
    "VoxelPlan",
    "load_map_manifest",
    "join_participant_metadata",
    "compile_plan",
    "preview_plan",
    "plan_fingerprint",
    "estimate_workload",
    "check_failure_fraction",
    "run_voxel_model_chunked",
    "execute_plan",
]

#: Version of the orchestration contract.
#:
#: ``/1`` -> ``/2``: the manifest keeps every column, a session-level metadata
#: table can be joined by ``(subject, session)``, conflicting same-name values
#: are refused, the MixedLM path carries the between-within df correction and
#: an explicit research gate.
PIPELINE_VERSION = "group-voxel-pipeline/2"

#: Column of the map manifest that carries the NIfTI path of each map id.
MAP_PATH_COLUMN = "path"

#: Failure-fraction policy applied **before** any multiple-comparison step.
#:
#: ``warn``  -- the run still proceeds but the preview / results report it.
#: ``stop``  -- the inference step is refused: a map where a large fraction of
#:              voxels failed to fit must never be corrected as if the missing
#:              voxels were simply non-significant.
#:
#: MixedLM is held to a much tighter policy because a singular / boundary /
#: non-converged fit is a *model* failure rather than a data quirk.
FAILURE_FRACTION_POLICY: dict[str, dict[str, float]] = {
    "mixedlm": {"warn": 0.01, "stop": 0.05},
    "default": {"warn": 0.05, "stop": 0.20},
}

#: Conservative measured cost of one voxelwise fit, used only for the workload
#: estimate shown in the preview.  It is an estimate, never a promise: a real
#: MixedLM run is serial and slow, and the UI says so.
DEFAULT_RUNTIME_SECONDS_PER_VOXEL: dict[str, float] = {
    "mixedlm": 0.02,
    "ancova": 0.0005,
    "ols": 0.0005,
    "pooled_delta_t": 0.00005,
}


class VoxelPipelineError(ValueError):
    """Raised for a plan / execution problem that makes a run impossible."""


class VoxelPipelineRefusal(VoxelPipelineError):
    """A guard **refused** the inference step rather than failing it.

    Raised when the pTFCE adapter refuses to compute -- an unsolvable FWER
    target, or a resel count below the documented minimum.  It stays a
    :class:`VoxelPipelineError`, so every existing handler keeps working, while
    letting :func:`execute_plan` record the terminal lifecycle `refused`
    instead of `failed`.
    """


# ---------------------------------------------------------------------------
# Manifest + participant metadata
# ---------------------------------------------------------------------------


def _read_table(path: str | os.PathLike[str]) -> pd.DataFrame:
    file = Path(str(path)).expanduser()
    if not file.exists():
        raise VoxelPipelineError(f"table not found: {file}")
    sep = "\t" if file.suffix.lower() in (".tsv", ".txt") else ","
    try:
        return pd.read_csv(file, sep=sep)
    except Exception as exc:  # noqa: BLE001 - surfaced verbatim
        raise VoxelPipelineError(f"cannot read {file}: {exc}") from exc


def load_map_manifest(path: str | os.PathLike[str], spec: ModelSpec) -> pd.DataFrame:
    """Read the explicit ``map_id -> path`` manifest for ``spec``.

    The manifest must carry the three identifier columns declared by the spec
    plus a ``path`` column.  Nothing is globbed and nothing is discovered.

    **Every other manifest column is preserved.**  A session-scoped nuisance
    variable (e.g. a per-session mean FD) lives on the manifest row itself, so
    dropping the extra columns would make a declared ``temporal_scope='session'``
    covariate unreachable.  The identifier and ``path`` columns are still
    validated exactly as before.
    """
    frame = _read_table(path)
    ident = spec.identifiers
    required = [ident.subject, ident.session, ident.map_id, MAP_PATH_COLUMN]
    missing = [name for name in required if name not in frame.columns]
    if missing:
        raise VoxelPipelineError(
            f"map manifest {path} is missing column(s) {missing}; required columns "
            f"are {required}"
        )
    table = frame.copy()
    for column in required:
        table[column] = table[column].astype(str)
    if table[ident.map_id].duplicated().any():
        duplicates = sorted(
            table.loc[table[ident.map_id].duplicated(), ident.map_id].unique()
        )
        raise VoxelPipelineError(
            f"map manifest declares duplicate map id(s) {duplicates[:10]}"
        )
    if not table[MAP_PATH_COLUMN].str.strip().all():
        raise VoxelPipelineError("map manifest contains an empty map path")
    return table.reset_index(drop=True)


_SUBJECT_ALIASES = ("participant_id", "subject_id", "subject", "sub")


def _refuse_conflicting_values(
    merged: pd.DataFrame,
    left_name: str,
    right_name: str,
    columns: Sequence[str],
    *,
    label: str,
) -> None:
    """Refuse a same-name column whose values disagree between two sources.

    Two sources that both claim to describe the same variable and disagree are
    never silently resolved: the caller is told which key and which values
    conflict.
    """
    for column in columns:
        left = merged[left_name].astype(str)
        right = merged[right_name].astype(str)
        conflict = left != right
        if bool(conflict.any()):
            examples = merged.loc[conflict, [left_name, right_name]].head(5)
            raise VoxelPipelineError(
                f"{label}: column {column!r} exists in both sources with "
                f"conflicting values; refusing to guess which one is right. "
                f"First conflicting rows: "
                f"{examples.to_dict(orient='records')}"
            )


def join_participant_metadata(
    manifest: pd.DataFrame,
    participants: pd.DataFrame | None,
    *,
    subject_column: str,
    session_column: str | None = None,
    session_metadata: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Join subject-level and session-level metadata back onto the manifest.

    * the **subject-level** participant table is joined by subject id; a
      duplicate subject id is refused;
    * an optional **session-level** table is joined by ``(subject, session)``;
      a duplicate ``(subject, session)`` key is refused;
    * a column that exists in two sources with **conflicting values** is
      refused rather than silently resolved;
    * a subject without metadata keeps its map row and reports the missing
      covariate downstream instead of silently disappearing.
    """
    table = manifest.copy()
    if participants is not None:
        meta = participants.copy()
        if subject_column not in meta.columns:
            for alias in _SUBJECT_ALIASES:
                if alias in meta.columns:
                    meta = meta.rename(columns={alias: subject_column})
                    break
        if subject_column not in meta.columns:
            raise VoxelPipelineError(
                f"participant metadata has no subject column {subject_column!r} "
                f"(tried aliases {list(_SUBJECT_ALIASES)})"
            )
        meta[subject_column] = meta[subject_column].astype(str)
        if meta[subject_column].duplicated().any():
            duplicates = sorted(
                meta.loc[meta[subject_column].duplicated(), subject_column].unique()
            )
            raise VoxelPipelineError(
                f"participant metadata declares duplicate subject id(s) {duplicates[:10]}"
            )
        shared = [
            name
            for name in meta.columns
            if name in table.columns and name != subject_column
        ]
        extra = [name for name in meta.columns if name not in table.columns]
        merged = table.merge(
            meta.loc[:, [subject_column, *shared, *extra]],
            on=subject_column,
            how="left",
            suffixes=("", "__participant"),
        )
        for name in shared:
            right = f"{name}__participant"
            if right not in merged.columns:  # pragma: no cover - defensive
                continue
            _refuse_conflicting_values(
                merged, name, right, (name,), label="participant metadata join"
            )
            merged = merged.drop(columns=[right])
        table = merged

    if session_metadata is not None:
        if session_column is None:
            raise VoxelPipelineError(
                "a session-level metadata table requires the session column name"
            )
        if subject_column not in session_metadata.columns:
            raise VoxelPipelineError(
                f"session metadata has no subject column {subject_column!r}"
            )
        if session_column not in session_metadata.columns:
            raise VoxelPipelineError(
                f"session metadata has no session column {session_column!r}"
            )
        session_frame = session_metadata.copy()
        session_frame[subject_column] = session_frame[subject_column].astype(str)
        session_frame[session_column] = session_frame[session_column].astype(str)
        keys = [subject_column, session_column]
        if session_frame.duplicated(subset=keys).any():
            duplicates = (
                session_frame.loc[session_frame.duplicated(subset=keys), keys]
                .head(10)
                .to_dict(orient="records")
            )
            raise VoxelPipelineError(
                f"session metadata declares duplicate (subject, session) key(s) "
                f"{duplicates}"
            )
        shared = [
            name
            for name in session_frame.columns
            if name in table.columns and name not in keys
        ]
        extra = [name for name in session_frame.columns if name not in table.columns]
        merged = table.merge(
            session_frame.loc[:, [*keys, *shared, *extra]],
            on=keys,
            how="left",
            suffixes=("", "__session"),
        )
        for name in shared:
            right = f"{name}__session"
            if right not in merged.columns:  # pragma: no cover - defensive
                continue
            _refuse_conflicting_values(
                merged, name, right, (name,), label="session metadata join"
            )
            merged = merged.drop(columns=[right])
        table = merged

    return table


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VoxelPlan:
    """Everything needed to compile, preview and execute one custom run."""

    spec: ModelSpec
    analysis_table: pd.DataFrame
    map_paths: Mapping[str, str]
    mask_path: str
    output_dir: str
    allowed_root: str
    inference: str = "none"
    alpha: float = 0.05
    ptfce_config: PTFCEConfig | None = None
    ptfce_directions: tuple[str, ...] = ("positive", "negative")
    nonfinite_policy: str = "error"
    overwrite: bool = False
    mixedlm_policy: MixedLMPolicy | None = None
    chunk_size: int | None = None
    #: Explicit research acknowledgement for a gated (estimator, inference)
    #: combination.  **Default OFF**: a MixedLM + pTFCE run is refused unless
    #: the caller passes ``True``.
    research_acknowledged: bool = False
    extra_metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.inference not in ("none", "fdr", "ptfce"):
            raise VoxelPipelineError(
                f"inference must be 'none', 'fdr' or 'ptfce'; got {self.inference!r}"
            )
        if self.inference != self.spec.inference:
            raise VoxelPipelineError(
                f"plan inference {self.inference!r} does not match the spec "
                f"inference {self.spec.inference!r}; the plan and the compiled "
                "model must describe the same inference"
            )
        if not 0.0 < float(self.alpha) < 1.0:
            raise VoxelPipelineError(f"alpha must satisfy 0 < alpha < 1; got {self.alpha}")
        if self.nonfinite_policy not in ("error", "mask"):
            raise VoxelPipelineError(
                f"nonfinite_policy must be 'error' or 'mask'; got "
                f"{self.nonfinite_policy!r}"
            )
        for direction in self.ptfce_directions:
            if direction not in ("positive", "negative"):
                raise VoxelPipelineError(
                    f"pTFCE direction must be 'positive' or 'negative'; got "
                    f"{direction!r}"
                )
        if self.inference == "ptfce" and self.ptfce_config is None:
            raise VoxelPipelineError(
                "inference='ptfce' requires an explicit external tool configuration"
            )
        if self.ptfce_config is not None:
            # The pTFCE adapter derives the FWER threshold from
            # ``ptfce_config.alpha`` (see ``run_ptfce_one_sided``), while the
            # preview, the compiled model and every metadata payload report
            # ``plan.alpha``.  A mismatch would correct the map at a level the
            # model was never compiled or previewed with, so it is refused here
            # -- at construction, i.e. **before** any execution -- instead of
            # being discovered after a run.
            try:
                config_alpha = float(self.ptfce_config.alpha)
            except (TypeError, ValueError) as exc:
                raise VoxelPipelineError(
                    f"ptfce_config.alpha must be a number; got "
                    f"{self.ptfce_config.alpha!r}"
                ) from exc
            if not np.isfinite(config_alpha):
                raise VoxelPipelineError(
                    f"ptfce_config.alpha must be a finite number; got "
                    f"{self.ptfce_config.alpha!r}"
                )
            plan_alpha = float(self.alpha)
            if config_alpha != plan_alpha:
                raise VoxelPipelineError(
                    f"ptfce_config.alpha {config_alpha!r} does not match the plan "
                    f"alpha {plan_alpha!r}; the external tool configuration must "
                    "not override the alpha the model was compiled and previewed "
                    "with. Remove the alpha key from the external tool "
                    f"configuration or set it to {plan_alpha!r}."
                )
        if self.chunk_size is not None and int(self.chunk_size) < 1:
            raise VoxelPipelineError("chunk_size must be a positive integer")
        if not str(self.mask_path).strip():
            raise VoxelPipelineError("an explicit mask path is required")
        if not str(self.allowed_root).strip():
            raise VoxelPipelineError("an explicit allowed derivatives root is required")
        if not str(self.output_dir).strip():
            raise VoxelPipelineError("an explicit output directory is required")
        if not isinstance(self.research_acknowledged, bool):
            raise VoxelPipelineError(
                "research_acknowledged must be a boolean; only an explicit "
                "True acknowledges a gated research-only combination"
            )
        try:
            assert_research_gate(
                self.spec.estimator, self.inference, self.research_acknowledged
            )
        except ResearchGateError as exc:
            raise VoxelPipelineError(str(exc)) from exc


def _plan_payload(plan: VoxelPlan) -> dict[str, Any]:
    table = plan.analysis_table
    rows = (
        table.astype(object).where(pd.notna(table), None).to_dict(orient="records")
        if len(table)
        else []
    )
    return {
        "pipeline_version": PIPELINE_VERSION,
        "spec": plan.spec.statistical_dict(),
        "cohort_rows": rows,
        "map_paths": {str(key): str(value) for key, value in sorted(plan.map_paths.items())},
        "mask_path": str(plan.mask_path),
        "output_dir": str(plan.output_dir),
        "allowed_root": str(plan.allowed_root),
        "inference": plan.inference,
        "alpha": float(plan.alpha),
        "ptfce_config": (
            plan.ptfce_config.resolved().to_dict()
            if plan.ptfce_config is not None
            else None
        ),
        "ptfce_directions": list(plan.ptfce_directions),
        "nonfinite_policy": plan.nonfinite_policy,
        "overwrite": bool(plan.overwrite),
        "mixedlm_policy": (
            plan.mixedlm_policy.to_dict() if plan.mixedlm_policy is not None else None
        ),
        "chunk_size": plan.chunk_size,
        "research_acknowledged": bool(plan.research_acknowledged),
    }


def plan_fingerprint(plan: VoxelPlan) -> str:
    """Deterministic identity of the whole configuration.

    A submission is only enabled when this fingerprint still equals the one
    captured by the validated preview.
    """
    return hashlib.sha256(canonical_json(_plan_payload(plan)).encode("utf-8")).hexdigest()


def compile_plan(plan: VoxelPlan) -> CompiledModel:
    """Compile with :func:`compile_model_strict`.

    Preview and execution both go through this single function, so they can
    never compile a different model.
    """
    try:
        return compile_model_strict(plan.spec, plan.analysis_table)
    except ModelCompileError as exc:
        raise VoxelPipelineError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------


def _response_construction(spec: ModelSpec) -> dict[str, Any]:
    ident = spec.identifiers
    if spec.response_unit == "session":
        return {
            "unit": "session",
            "description": (
                "one analysis row per subject x session; the response is the "
                "session map itself"
            ),
            "map_columns": [ident.map_id],
        }
    if spec.response_unit == "delta":
        return {
            "unit": "delta",
            "description": (
                f"one analysis row per subject; response = "
                f"{ident.post_session} - {ident.pre_session} of the same subject"
            ),
            "map_columns": ["map_id_pre", "map_id_post"],
        }
    return {
        "unit": "subject_mean",
        "description": (
            f"one analysis row per subject; response = "
            f"({ident.post_session} + {ident.pre_session}) / 2 of the same subject"
        ),
        "map_columns": ["map_id_pre", "map_id_post"],
    }


def _statistic_summary(compiled: CompiledModel) -> dict[str, Any]:
    plan = compiled.inference_plan
    estimator = compiled.estimator
    if estimator == "mixedlm":
        return {
            "estimator": estimator,
            "statistic": MIXEDLM_DOWNSTREAM_STATISTIC,
            "statistic_scope": (
                "downstream: this is the statistic behind the Z map handed to "
                "FDR / pTFCE"
            ),
            "retained_asymptotic_statistic": MIXEDLM_ASYMPTOTIC_STATISTIC,
            "retained_asymptotic_scope": (
                "retained for information only; never handed to inference"
            ),
            "reference_distribution": (
                "t with an explicit between-within degrees-of-freedom value, "
                "converted to Z (the retained raw asymptotic Wald ratio is NOT "
                "used downstream)"
            ),
            "large_sample": True,
            "label": (
                f"MixedLM {MIXEDLM_DOWNSTREAM_STATISTIC}: a Wald ratio "
                "referenced to a t distribution with the documented "
                "between-within degrees of freedom, then converted to Z. The "
                f"retained {MIXEDLM_ASYMPTOTIC_STATISTIC} is reported but "
                "never handed to pTFCE / FDR. Large-sample / approximate."
            ),
            "df": None,
            "df_rule": MIXEDLM_DF_RULE,
            "approximation_labels": list(plan.get("approximation_labels", [])),
            "calibration_status": CALIBRATION_STATUS,
        }
    if estimator == "pooled_delta_t":
        return {
            "estimator": estimator,
            "statistic": "pooled_t",
            "reference_distribution": "t",
            "large_sample": False,
            "label": (
                "pooled (equal-variance) two-group delta t converted to Z with "
                "df = n1 + n2 - 2"
            ),
            "df": compiled.residual_df_policy.get("residual_df"),
            "df_rule": "n1 + n2 - 2",
            "approximation_labels": list(plan.get("approximation_labels", [])),
            "calibration_status": CALIBRATION_STATUS,
        }
    return {
        "estimator": estimator,
        "statistic": "ols_t",
        "reference_distribution": "t",
        "large_sample": False,
        "label": (
            "per-voxel OLS/ANCOVA t converted to Z with df = N - rank(design)"
        ),
        "df": compiled.residual_df_policy.get("residual_df"),
        "df_rule": "N - rank(design)",
        "approximation_labels": list(plan.get("approximation_labels", [])),
        "calibration_status": CALIBRATION_STATUS,
    }


def _inference_summary(compiled: CompiledModel, plan_inference: str) -> dict[str, Any]:
    compiled_plan = compiled.inference_plan
    gated = requires_research_acknowledgement(compiled.estimator, plan_inference)
    summary: dict[str, Any] = {
        "method": plan_inference,
        "alpha": compiled.spec.alpha,
        "ptfce_compatible": bool(compiled_plan.get("ptfce_compatible", False)),
        "ptfce_path": compiled_plan.get("ptfce_path"),
        "requires_convergence_mask": bool(
            compiled_plan.get("requires_convergence_mask", False)
        ),
        "approximation_labels": list(compiled_plan.get("approximation_labels", [])),
        "permutations": "none (analytic / parametric)",
        "correction_scope": (
            "within this single map only; NOT jointly corrected across maps, "
            "seeds or contrast directions and NOT a permutation correction"
        ),
        "research_gate": {
            "gated_combination": gated,
            "acknowledgement_required": gated,
            "calibration_status": CALIBRATION_STATUS,
        },
    }
    if plan_inference == "ptfce":
        summary["method_label"] = "pTFCE (analytic / parametric GRF, one-sided)"
        # pTFCE is run once per one-sided direction on a (possibly sign-flipped)
        # copy of the map.  These two fields describe **that** contract and are
        # emitted for pTFCE only.
        summary["one_sided"] = True
        summary["two_sided_map"] = False
    elif plan_inference == "fdr":
        summary["method_label"] = (
            "Benjamini-Hochberg FDR over the valid voxels of one map"
        )
        # BH FDR here is a **two-sided** procedure (two-sided normal p from
        # |Z|); it must never claim the one-sided pTFCE fields.
        summary["p_value_sidedness"] = "two-sided"
    else:
        summary["method_label"] = "no multiple-comparison correction"
    return summary


def preview_plan(plan: VoxelPlan) -> dict[str, Any]:
    """Compile ``plan`` and return a JSON-serialisable preview.

    Compilation errors are returned (never raised) so the UI can display them;
    an execution still uses :func:`compile_plan`, which raises.  The output
    containment is validated here too, so a dry-run preview cannot claim a run
    directory that the writer would later refuse.
    """
    payload: dict[str, Any] = {
        "pipeline_version": PIPELINE_VERSION,
        "plan_fingerprint": plan_fingerprint(plan),
        "output_dir": str(plan.output_dir),
        "allowed_root": str(plan.allowed_root),
        "mask_path": str(plan.mask_path),
        "nonfinite_policy": plan.nonfinite_policy,
        "overwrite": bool(plan.overwrite),
        "response_construction": _response_construction(plan.spec),
        "inference": _inference_summary_from_spec(plan),
    }
    try:
        require_contained(
            plan.output_dir, plan.allowed_root, label="run directory"
        )
    except VoxelRunError as exc:
        payload["valid"] = False
        payload["errors"] = [{"code": "output_not_contained", "message": str(exc)}]
        payload["warnings"] = []
        return payload
    try:
        compiled = compile_plan(plan)
    except VoxelPipelineError as exc:
        payload["valid"] = False
        payload["errors"] = [{"code": "compile_error", "message": str(exc)}]
        payload["warnings"] = []
        return payload

    payload["valid"] = True
    payload["errors"] = [d.to_dict() for d in compiled.errors]
    payload["warnings"] = [d.to_dict() for d in compiled.warnings]
    payload["warning_codes"] = list(compiled.warning_codes)
    payload["diagnostics"] = dict(compiled.diagnostics)
    payload["cohort_counts"] = dict(compiled.cohort_counts)
    payload["exclusions"] = [e.to_dict() for e in compiled.exclusions]
    payload["design_columns"] = list(compiled.design_columns)
    payload["design_shape"] = [int(compiled.n_rows), int(compiled.n_columns)]
    payload["reference_levels"] = dict(compiled.reference_levels)
    payload["covariate_transforms"] = dict(compiled.covariate_transforms)
    payload["random_effects"] = list(compiled.random_effects)
    payload["residual_df_policy"] = dict(compiled.residual_df_policy)
    payload["inference_plan"] = dict(compiled.inference_plan)
    payload["inference"] = _inference_summary(compiled, plan.inference)
    payload["statistic"] = _statistic_summary(compiled)
    payload["hashes"] = dict(compiled.hashes)
    payload["contrasts"] = [
        {
            "name": contrast.name,
            "kind": contrast.kind,
            "estimable": contrast.estimable,
            "interpretation": contrast.interpretation,
            "column_names": list(contrast.column_names),
            "weights": [float(weight) for weight in contrast.weights],
            "weight_map": contrast.weight_map,
        }
        for contrast in compiled.contrasts
    ]
    payload["analysis_rows"] = int(len(compiled.analysis_table))
    payload["failure_fraction_policy"] = failure_fraction_policy(compiled.estimator)
    payload["calibration"] = calibration_stamp(
        compiled.estimator,
        plan.inference,
        acknowledged=bool(plan.research_acknowledged),
    )
    return payload


def _inference_summary_from_spec(plan: VoxelPlan) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "method": plan.inference,
        "alpha": float(plan.alpha),
        "permutations": "none (analytic / parametric)",
        "correction_scope": (
            "within this single map only; NOT jointly corrected across maps, "
            "seeds or contrast directions and NOT a permutation correction"
        ),
    }
    if plan.inference == "ptfce":
        # one-sided pTFCE contract only; see :func:`_inference_summary`
        summary["one_sided"] = True
        summary["two_sided_map"] = False
    elif plan.inference == "fdr":
        summary["p_value_sidedness"] = "two-sided"
    return summary


def failure_fraction_policy(estimator: str) -> dict[str, float]:
    return dict(FAILURE_FRACTION_POLICY.get(estimator, FAILURE_FRACTION_POLICY["default"]))


def estimate_workload(
    estimator: str,
    n_voxels: int,
    *,
    seconds_per_voxel: float | None = None,
) -> dict[str, Any]:
    """Estimate the serial fitting cost of ``n_voxels`` voxels.

    This is an **estimate**, never a promise.  The MixedLM path fits one voxel
    at a time with a single optimizer; a whole-brain run is serial and slow and
    the UI says so instead of pretending it is instant.
    """
    rate = (
        float(seconds_per_voxel)
        if seconds_per_voxel is not None
        else DEFAULT_RUNTIME_SECONDS_PER_VOXEL.get(estimator, 0.001)
    )
    seconds = rate * max(0, int(n_voxels))
    return {
        "estimator": estimator,
        "n_voxels": int(n_voxels),
        "seconds_per_voxel": rate,
        "estimated_seconds": seconds,
        "estimated_minutes": seconds / 60.0,
        "serial": True,
        "note": (
            "serial estimate only; chunking reduces memory, not total time. "
            "A local MixedLM run over a whole-brain mask is not interactive."
        ),
    }


# ---------------------------------------------------------------------------
# Failure fraction policy
# ---------------------------------------------------------------------------


def check_failure_fraction(
    result: VoxelFitResult, *, estimator: str | None = None
) -> dict[str, Any]:
    """Classify the excluded-voxel fraction against the policy."""
    estimator = estimator or result.estimator
    policy = failure_fraction_policy(estimator)
    n_voxels = int(result.n_voxels)
    n_invalid = int(np.count_nonzero(result.failure_mask))
    fraction = float(n_invalid) / float(n_voxels) if n_voxels else 0.0
    return {
        "estimator": estimator,
        "n_voxels": n_voxels,
        "n_invalid": n_invalid,
        "exclusion_fraction": fraction,
        "warn_threshold": policy["warn"],
        "stop_threshold": policy["stop"],
        "warn": fraction > policy["warn"],
        "stop": fraction > policy["stop"],
        "failure_counts": result.failure_counts(),
    }


# ---------------------------------------------------------------------------
# Chunked execution (deterministic; identical to the unchunked result)
# ---------------------------------------------------------------------------


def _merge_results(
    chunks: Sequence[VoxelFitResult], *, chunk_size: int
) -> VoxelFitResult:
    if not chunks:  # pragma: no cover - guarded by the caller
        raise VoxelPipelineError("no chunk result to merge")
    first = chunks[0]
    if len(chunks) == 1:
        return first

    def concat(name: str) -> np.ndarray:
        return np.concatenate([getattr(chunk, name) for chunk in chunks])

    reasons = sorted({key for chunk in chunks for key in chunk.failure_reasons})
    merged_reasons = {
        reason: np.concatenate(
            [
                chunk.failure_reasons.get(
                    reason, np.zeros(chunk.n_voxels, dtype=bool)
                )
                for chunk in chunks
            ]
        )
        for reason in reasons
    }

    merged_contrasts = tuple(
        type(contrast)(
            name=contrast.name,
            kind=contrast.kind,
            interpretation=contrast.interpretation,
            statistic_name=contrast.statistic_name,
            effect=np.concatenate([chunk.contrasts[index].effect for chunk in chunks]),
            se=np.concatenate([chunk.contrasts[index].se for chunk in chunks]),
            statistic=np.concatenate(
                [chunk.contrasts[index].statistic for chunk in chunks]
            ),
            z=np.concatenate([chunk.contrasts[index].z for chunk in chunks]),
            valid=np.concatenate([chunk.contrasts[index].valid for chunk in chunks]),
            z_asymptotic=(
                np.concatenate(
                    [chunk.contrasts[index].z_asymptotic for chunk in chunks]
                )
                if all(
                    chunk.contrasts[index].z_asymptotic is not None for chunk in chunks
                )
                else None
            ),
            corrected_statistic_name=contrast.corrected_statistic_name,
            corrected_statistic=(
                np.concatenate(
                    [chunk.contrasts[index].corrected_statistic for chunk in chunks]
                )
                if all(
                    chunk.contrasts[index].corrected_statistic is not None
                    for chunk in chunks
                )
                else None
            ),
            df=contrast.df,
            df_class=contrast.df_class,
            df_rule=contrast.df_rule,
            z_map_statistic=contrast.z_map_statistic,
        )
        for index, contrast in enumerate(first.contrasts)
    )

    merged_valid = concat("valid_mask")
    merged_failure = concat("failure_mask")
    converged = (
        concat("converged_mask")
        if all(chunk.converged_mask is not None for chunk in chunks)
        else None
    )
    df_per_voxel = (
        concat("df_per_voxel")
        if all(chunk.df_per_voxel is not None for chunk in chunks)
        else None
    )
    rank_per_voxel = (
        concat("rank_per_voxel")
        if all(chunk.rank_per_voxel is not None for chunk in chunks)
        else None
    )
    optimizer_method = (
        concat("optimizer_method_per_voxel")
        if all(chunk.optimizer_method_per_voxel is not None for chunk in chunks)
        else None
    )

    merged_metadata = dict(first.metadata)
    merged_metadata["n_voxels"] = int(merged_valid.size)
    merged_metadata["n_valid"] = int(np.count_nonzero(merged_valid))
    merged_metadata["n_invalid"] = int(np.count_nonzero(merged_failure))
    merged_metadata["chunked"] = True
    merged_metadata["chunk_size"] = int(chunk_size)
    merged_metadata["n_chunks"] = len(chunks)
    merged_metadata["failure_counts"] = {
        reason: int(np.count_nonzero(mask))
        for reason, mask in sorted(merged_reasons.items())
        if np.count_nonzero(mask)
    }

    # Every per-voxel count must be recomputed from the MERGED masks, never
    # inherited from the first chunk: a later chunk can fail differently
    # (singular / boundary / non-converged / fitter error) and reporting the
    # first chunk's counts would understate the real failure fraction.
    recomputed = {
        "n_converged": converged,
        "n_nonconverged": merged_reasons.get("nonconverged"),
        "n_optimizer_error": merged_reasons.get("optimizer_error"),
        "n_singular_fit": merged_reasons.get("singular_fit"),
        "n_boundary_fit": merged_reasons.get("boundary_fit"),
        "n_fit_error": merged_reasons.get("fit_error"),
    }
    for key, mask in recomputed.items():
        if key in merged_metadata and mask is not None:
            merged_metadata[key] = int(np.count_nonzero(mask))

    if optimizer_method is not None:
        codes = merged_metadata.get("optimizer_method_codes") or {}
        name_by_code = {int(code): name for code, name in codes.items()}
        merged_metadata["optimizer_method_used"] = {
            str(name): int(np.count_nonzero(optimizer_method == code))
            for code, name in sorted(name_by_code.items())
        }
        for key in ("optimizer_attempts", "optimizer_successes", "optimizer_failures"):
            totals: dict[str, int] = {}
            for chunk in chunks:
                for name, value in (chunk.metadata.get(key) or {}).items():
                    totals[str(name)] = totals.get(str(name), 0) + int(value)
            if totals:
                merged_metadata[key] = totals

    return VoxelFitResult(
        estimator=first.estimator,
        n_rows=first.n_rows,
        n_voxels=int(merged_valid.size),
        contrasts=merged_contrasts,
        valid_mask=merged_valid,
        failure_mask=merged_failure,
        failure_reasons=merged_reasons,
        converged_mask=converged,
        residual_df=first.residual_df,
        df_per_voxel=df_per_voxel,
        rank_per_voxel=rank_per_voxel,
        metadata=merged_metadata,
        optimizer_method_per_voxel=optimizer_method,
    )


def run_voxel_model_chunked(
    compiled: CompiledModel,
    inputs: Any,
    *,
    chunk_size: int,
    policy: MixedLMPolicy | None = None,
) -> VoxelFitResult:
    """Fit ``inputs`` in voxel chunks and merge the results.

    Chunking bounds peak memory; it does **not** parallelise and it does not
    change a single fitted number.  The merged result is identical to the
    unchunked result (the tests assert that).
    """
    if int(chunk_size) < 1:
        raise VoxelPipelineError("chunk_size must be a positive integer")
    total = int(inputs.n_voxels)
    if total == 0:
        raise VoxelPipelineError("the masked voxel set is empty")
    if int(chunk_size) >= total:
        return run_voxel_model(compiled, inputs, policy=policy)

    chunks: list[VoxelFitResult] = []
    for start in range(0, total, int(chunk_size)):
        stop = min(start + int(chunk_size), total)
        piece = type(inputs)(
            response=inputs.response[:, start:stop],
            baseline=(
                inputs.baseline[:, start:stop]
                if inputs.baseline is not None
                else None
            ),
            mask=inputs.mask,
            affine=inputs.affine,
            shape=inputs.shape,
            row_map_ids=inputs.row_map_ids,
            baseline_map_ids=inputs.baseline_map_ids,
            input_hashes=inputs.input_hashes,
            nonfinite_policy=inputs.nonfinite_policy,
        )
        chunks.append(run_voxel_model(compiled, piece, policy=policy))
    return _merge_results(chunks, chunk_size=int(chunk_size))


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def execute_plan(
    plan: VoxelPlan,
    *,
    runner: Callable[..., Any] | None = None,
    allow_failure_stop_override: bool = False,
) -> dict[str, Any]:
    """Compile, load, fit, write and apply inference for ``plan``.

    Returns a JSON-serialisable execution summary.  Every write happens inside
    ``plan.allowed_root``; the pTFCE adapter receives the **current** input /
    model / cohort hashes so a resume can never reuse a stale correction.

    After the model outputs are written, the outcome of the inference step is
    recorded in the run's ``status.json`` by :func:`_record_inference_status`
    as an explicit terminal lifecycle: ``success`` when inference completed,
    ``refused`` when the failure-fraction policy refused it, ``failed`` when
    it raised before any contrast's inference completed and ``partial`` when
    at least one contrast's inference completed.  An existing run directory
    whose own records do not confirm a completed run -- including the
    ambiguous legacy ``ok`` record with no ``execution_summary.json`` and no
    ``inference_status`` -- is refused read-only before any input is loaded.
    """
    compiled = compile_plan(plan)
    if not compiled.contrasts:
        raise VoxelPipelineError("the compiled model declares no contrast")
    try:
        assert_research_gate(
            compiled.estimator, plan.inference, plan.research_acknowledged
        )
    except ResearchGateError as exc:
        raise VoxelPipelineError(str(exc)) from exc

    # Read-only, before any input is loaded: an existing run directory that is
    # not a confirmed complete run must never be resumed as one.  This is the
    # gate that stops an ambiguous legacy `ok` record -- `status.json` says
    # `ok` but `execution_summary.json` and / or `inference_status` is missing
    # -- from being carried forward as a finished result.
    _refuse_an_unconfirmed_existing_run(plan)

    try:
        inputs = load_voxel_inputs(
            compiled,
            plan.map_paths,
            plan.mask_path,
            nonfinite_policy=plan.nonfinite_policy,
        )
    except VoxelRunError as exc:
        raise VoxelPipelineError(str(exc)) from exc

    try:
        if plan.chunk_size:
            result = run_voxel_model_chunked(
                compiled, inputs, chunk_size=int(plan.chunk_size), policy=plan.mixedlm_policy
            )
        else:
            result = run_voxel_model(compiled, inputs, policy=plan.mixedlm_policy)
    except (VoxelRunError, VoxelEngineError) as exc:
        raise VoxelPipelineError(str(exc)) from exc

    failure = check_failure_fraction(result, estimator=compiled.estimator)
    workload = estimate_workload(compiled.estimator, int(result.n_voxels))

    run_path = Path(str(plan.output_dir)).expanduser()
    extra = {
        "pipeline_version": PIPELINE_VERSION,
        "plan_fingerprint": plan_fingerprint(plan),
        "failure_fraction": failure,
        "workload": workload,
        "inference": _inference_summary(compiled, plan.inference),
        "statistic": _statistic_summary(compiled),
        "response_construction": _response_construction(compiled.spec),
        "research_acknowledged": bool(plan.research_acknowledged),
        "calibration": calibration_stamp(
            compiled.estimator,
            plan.inference,
            acknowledged=bool(plan.research_acknowledged),
        ),
    }
    extra.update(dict(plan.extra_metadata or {}))

    try:
        validation = write_run_outputs(
            run_path,
            compiled,
            inputs,
            result,
            allowed_root=plan.allowed_root,
            overwrite=plan.overwrite,
            extra_metadata=extra,
        )
    except VoxelRunError as exc:
        raise VoxelPipelineError(str(exc)) from exc

    summary: dict[str, Any] = {
        "pipeline_version": PIPELINE_VERSION,
        "plan_fingerprint": extra["plan_fingerprint"],
        "run_dir": str(run_path),
        "validation": validation,
        "failure_fraction": failure,
        "workload": workload,
        "inference": extra["inference"],
        "statistic": extra["statistic"],
        "stopped": False,
        "lifecycle": LIFECYCLE_RUNNING,
        "contrasts": [],
    }

    stopped = bool(failure["stop"]) and not allow_failure_stop_override
    if stopped:
        summary["stopped"] = True
        summary["lifecycle"] = LIFECYCLE_REFUSED
        summary["stop_reason"] = (
            f"{failure['exclusion_fraction']:.4f} of the in-mask voxels failed to "
            f"fit (stop threshold {failure['stop_threshold']:.4f} for estimator "
            f"{failure['estimator']!r}); the multiple-comparison step was refused. "
            f"Failure counts: {failure['failure_counts']}"
        )
        fault_point("inference.summary.write.before")
        atomic_write_json(run_path / "execution_summary.json", summary)
        fault_point("inference.summary.write.after")
        _record_inference_status_safely(
            run_path,
            inference=plan.inference,
            inference_status="refused",
            lifecycle=LIFECYCLE_REFUSED,
            reason=summary["stop_reason"],
        )
        raise VoxelPipelineError(summary["stop_reason"])

    try:
        for contrast_result in result.contrasts:
            contrast_dir = run_path / MODEL_OUTPUTS_DIR / contrast_result.name
            entry: dict[str, Any] = {
                "name": contrast_result.name,
                "dir": str(contrast_dir),
                "statistic_name": contrast_result.statistic_name,
                "n_valid": int(np.count_nonzero(contrast_result.valid)),
                "n_invalid": int(contrast_result.valid.size - np.count_nonzero(contrast_result.valid)),
            }
            fault_point("inference.write.before")
            if plan.inference == "fdr":
                entry["fdr"] = _write_fdr(
                    contrast_dir, contrast_result, inputs, plan, compiled=compiled
                )
            elif plan.inference == "ptfce":
                entry["ptfce"] = _run_ptfce(
                    run_path,
                    contrast_dir,
                    contrast_result,
                    inputs,
                    compiled,
                    plan,
                    runner=runner,
                )
            fault_point("inference.write.after")
            summary["contrasts"].append(entry)
    except Exception as exc:  # noqa: BLE001 - re-raised verbatim after recording
        # The model outputs are already on disk and valid; only the inference
        # step failed.  Record that before propagating, so the run cannot be
        # read back as a fully completed one.
        #
        # Three distinct terminal states, each truthful:
        #   `partial`  -- at least one contrast's inference completed;
        #   `refused`  -- nothing completed and a guard refused to compute;
        #   `failed`   -- nothing completed and something went wrong.
        if summary["contrasts"]:
            lifecycle = LIFECYCLE_PARTIAL
            inference_status = "failed"
        elif isinstance(exc, VoxelPipelineRefusal):
            lifecycle = LIFECYCLE_REFUSED
            inference_status = "refused"
        else:
            lifecycle = LIFECYCLE_FAILED
            inference_status = "failed"
        summary["lifecycle"] = lifecycle
        _record_inference_status_safely(
            run_path,
            inference=plan.inference,
            inference_status=inference_status,
            lifecycle=lifecycle,
            reason=str(exc),
        )
        raise

    summary["lifecycle"] = LIFECYCLE_SUCCESS
    try:
        fault_point("inference.summary.write.before")
        atomic_write_json(run_path / "execution_summary.json", summary)
        fault_point("inference.summary.write.after")
    except Exception as exc:  # noqa: BLE001 - re-raised verbatim after recording
        # Every contrast's inference completed; only the run's own completion
        # record could not be written.  That is a **distinct** state from a run
        # whose inference failed before any contrast completed, so it gets its
        # own lifecycle and keeps ``inference_status`` truthful.
        summary["lifecycle"] = LIFECYCLE_SUMMARY_FAILED
        _record_inference_status_safely(
            run_path,
            inference=plan.inference,
            inference_status="ok",
            lifecycle=LIFECYCLE_SUMMARY_FAILED,
            reason=f"the execution summary could not be written: {exc}",
        )
        raise
    # The run completed.  Recording the status is an annotation, so a failure to
    # write it must never turn a completed run into a reported execution
    # failure; ``status.json`` then simply keeps the `running` payload the
    # writer left, which reads back as an unconfirmed run rather than as a
    # silent success.
    fault_point("inference.status.write.before")
    _record_inference_status_safely(
        run_path,
        inference=plan.inference,
        inference_status="ok",
        lifecycle=LIFECYCLE_SUCCESS,
    )
    fault_point("inference.status.write.after")
    return summary


def _record_inference_status(
    run_path: Path,
    *,
    inference: str,
    inference_status: str,
    lifecycle: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Record the terminal outcome of the inference step in ``status.json``.

    ``write_run_outputs`` writes ``status.json`` with ``status = "running"`` as
    soon as the **model outputs** are complete, which is *before* any inference
    step runs.  This function is the only place that turns that `running`
    record into a terminal one, and it never writes a terminal `success`
    unless the caller says the inference step completed.

    ``lifecycle`` is **required**: the mapping from an inference outcome to a
    terminal lifecycle is a decision of the caller (a `refused` guard, a
    `partial` multi-contrast run and a `summary_failed` completion-record
    failure are three different things that must not collapse into one
    default), so no silent default is applied here.

    The correction is deliberately minimal and additive:

    * only this module's own ``status.json`` is rewritten, and only by updating
      the payload the writer already produced -- every key the writer wrote
      (``run_layout_version``, ``engine_version``, ``model_hash``,
      ``calibration_status``, ``n_valid``, ``n_invalid``) is preserved, so
      ``group_custom_run_results.discover_custom_runs`` (which keys on
      ``run_layout_version``) and the read-only readback are unchanged;
    * ``status`` and the explicit ``lifecycle`` become exactly one of
      ``success`` / ``partial`` / ``failed`` / ``refused`` /
      ``summary_failed``; the reason is recorded under
      ``inference_failure_reason``;
    * nothing is deleted, no other file is written and no resume behaviour
      changes (the pTFCE resume reads its own ``status.json`` inside
      ``ptfce_outputs/``).

    Residual limitation: a process that is killed outright between the model
    write and the end of inference leaves ``status.json`` as `running`; this
    function can only record outcomes that are raised in-process.  That is why
    the writer no longer claims ``ok`` before inference has run.
    """
    path = run_path / "status.json"
    payload: dict[str, Any] = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        if isinstance(existing, dict):
            payload = dict(existing)
    if lifecycle not in WRITTEN_LIFECYCLES:
        raise VoxelPipelineError(
            f"refusing to record the unknown terminal lifecycle {lifecycle!r}"
        )
    payload["status"] = lifecycle
    payload["lifecycle"] = lifecycle
    payload["lifecycle_version"] = RUN_LIFECYCLE_VERSION
    payload["inference"] = str(inference)
    payload["inference_status"] = str(inference_status)
    if reason:
        payload["inference_failure_reason"] = str(reason)
    else:
        payload.pop("inference_failure_reason", None)
    atomic_write_json(path, payload)
    return payload


def _record_inference_status_safely(
    run_path: Path,
    *,
    inference: str,
    inference_status: str,
    lifecycle: str,
    reason: str | None = None,
) -> None:
    """Record the inference outcome without ever changing the run's outcome.

    Recording the status is an **annotation**, so it is applied through this
    wrapper on every path:

    * on a **failure** path (inference raised, or the failure-fraction policy
      refused inference) the exception the caller is about to raise -- the
      documented ``VoxelPipelineError`` of the stop, or the original inference
      error -- must still propagate; a status-write failure must never replace
      or mask it;
    * on the **success** path the inference has already completed and
      ``execution_summary.json`` is already written, so a status-write failure
      must not turn a completed run into a reported execution failure.

    In both cases, when the write itself fails, ``status.json`` simply keeps
    the ``running`` payload the writer left.  That is the hard-kill signature
    and it reads back as an **unconfirmed** run, never as a silent success.
    """
    try:
        _record_inference_status(
            run_path,
            inference=inference,
            inference_status=inference_status,
            reason=reason,
            lifecycle=lifecycle,
        )
    except Exception:  # noqa: BLE001 - an annotation never changes the outcome
        pass


def _refuse_an_unconfirmed_existing_run(plan: VoxelPlan) -> None:
    """Refuse, read-only, to reuse a run directory that is not a confirmed run.

    The writer already refuses a non-empty run directory unless
    ``overwrite=True``.  This adds the reason a caller needs, by delegating to
    the single read-only gate :func:`group_voxel_run.run_resume_refusal`: an
    ambiguous legacy record -- ``status.json`` says ``ok`` while
    ``execution_summary.json`` and / or ``inference_status`` is missing -- is
    refused explicitly, so it can never be carried forward as a completed
    result.  Nothing is read for effect and nothing is written.
    """
    if plan.overwrite:
        return
    run_path = Path(str(plan.output_dir)).expanduser()
    try:
        if not run_path.is_dir() or not any(run_path.iterdir()):
            return
    except OSError:
        return
    base = (
        f"run directory {run_path} already exists and is not empty; "
        "pass overwrite=True to replace it (only this module's own known "
        "artifacts are ever removed)"
    )
    refusal = run_resume_refusal(run_path)
    if refusal is None:
        raise VoxelPipelineError(base)
    raise VoxelPipelineError(base + " and " + refusal)


def _write_fdr(
    contrast_dir: Path,
    contrast_result: Any,
    inputs: Any,
    plan: VoxelPlan,
    *,
    compiled: CompiledModel,
) -> dict[str, Any]:
    """Write the BH FDR outputs and the per-contrast ``inference_metadata.json``.

    The metadata carries the **complete** calibration stamp of the engine plus
    the top-level ``calibration_status``, for **every** estimator -- MixedLM and
    non-MixedLM alike.  Without it an FDR-corrected map could be read back
    without the ``NOT CALIBRATED`` / ``exploratory`` caveat that the pTFCE path
    and the run-level payloads already carry.
    """
    fdr = fdr_from_z(contrast_result.z, contrast_result.valid, alpha=plan.alpha)
    atomic_save_nifti(
        contrast_dir / "p.nii.gz",
        volume_from_masked(fdr.p, inputs.mask),
        inputs.affine,
    )
    atomic_save_nifti(
        contrast_dir / "q.nii.gz",
        volume_from_masked(fdr.q, inputs.mask),
        inputs.affine,
    )
    atomic_save_nifti(
        contrast_dir / "fdr_significant_mask.nii.gz",
        volume_from_masked(fdr.significant.astype(np.uint8), inputs.mask),
        inputs.affine,
    )
    metadata = fdr.to_metadata()
    metadata["contrast"] = contrast_result.name
    metadata["z_map_statistic"] = (
        getattr(contrast_result, "z_map_statistic", None)
        or contrast_result.statistic_name
    )
    metadata["z_map_file"] = "zstat.nii.gz"
    metadata["estimator"] = compiled.estimator
    metadata["calibration_status"] = CALIBRATION_STATUS
    metadata["calibration"] = calibration_stamp(
        compiled.estimator,
        plan.inference,
        acknowledged=bool(plan.research_acknowledged),
    )
    atomic_write_json(contrast_dir / "inference_metadata.json", metadata)
    return metadata


def _run_ptfce(
    run_path: Path,
    contrast_dir: Path,
    contrast_result: Any,
    inputs: Any,
    compiled: CompiledModel,
    plan: VoxelPlan,
    *,
    runner: Callable[..., Any] | None,
) -> dict[str, Any]:
    assert plan.ptfce_config is not None  # guaranteed by VoxelPlan
    # The effective pTFCE mask is the run's brain mask AND the engine valid
    # mask: an invalid voxel is never corrected.
    effective = np.asarray(inputs.mask, dtype=bool).copy()
    flat = effective[inputs.mask]
    flat &= np.asarray(contrast_result.valid, dtype=bool)
    effective[inputs.mask] = flat
    if not effective.any():
        raise VoxelPipelineError(
            f"contrast {contrast_result.name!r} has no valid voxel; refusing to run pTFCE"
        )
    effective_path = contrast_dir / "ptfce_effective_mask.nii.gz"
    atomic_save_nifti(effective_path, effective.astype(np.uint8), inputs.affine)

    z_path = contrast_dir / "zstat.nii.gz"
    input_z_hash = _sha256_file(z_path)
    model_hash = str(compiled.hashes["model_hash"])
    cohort_hash = str(compiled.hashes["cohort_hash"])

    records: list[dict[str, Any]] = []
    for direction in plan.ptfce_directions:
        out_dir = run_path / PTFCE_OUTPUTS_DIR / f"{contrast_result.name}-{direction}"
        try:
            record = run_ptfce_one_sided(
                z_path,
                effective_path,
                out_dir,
                plan.ptfce_config,
                allowed_root=plan.allowed_root,
                contrast=contrast_result.name,
                direction=direction,
                source_contrast=contrast_result.name,
                input_z_hash=input_z_hash,
                model_hash=model_hash,
                cohort_hash=cohort_hash,
                extra_metadata={
                    "effective_mask": str(effective_path),
                    "effective_mask_voxel_count": int(np.count_nonzero(effective)),
                    "brain_mask_voxel_count": int(np.count_nonzero(inputs.mask)),
                    "excluded_voxel_count": int(
                        np.count_nonzero(inputs.mask) - np.count_nonzero(effective)
                    ),
                    "estimator": compiled.estimator,
                    "statistic": _statistic_summary(compiled),
                    "research_acknowledged": bool(plan.research_acknowledged),
                },
                runner=runner,
            )
        except PTFCERefusalError as exc:
            # A guard refused to compute (an unsolvable FWER target, or a
            # resel count below the documented minimum).  That is a refusal,
            # not a failure, and the run's terminal lifecycle must say so.
            raise VoxelPipelineRefusal(str(exc)) from exc
        except PTFCEAdapterError as exc:
            raise VoxelPipelineError(str(exc)) from exc
        records.append({**record, "dir": str(out_dir)})

    metadata = {
        "contrast": contrast_result.name,
        "z_map_statistic": (
            getattr(contrast_result, "z_map_statistic", None)
            or contrast_result.statistic_name
        ),
        "z_map_file": "zstat.nii.gz",
        "effective_mask": str(effective_path),
        "effective_mask_voxel_count": int(np.count_nonzero(effective)),
        "brain_mask_voxel_count": int(np.count_nonzero(inputs.mask)),
        "excluded_voxel_count": int(
            np.count_nonzero(inputs.mask) - np.count_nonzero(effective)
        ),
        "input_z_hash": input_z_hash,
        "model_hash": model_hash,
        "cohort_hash": cohort_hash,
        "directions": records,
        "correction_scope": (
            "analytic / parametric GRF FWER within this single map; NOT an "
            "empirical / permutation correction and NOT jointly corrected "
            "across maps, seeds or contrast directions"
        ),
    }
    atomic_write_json(contrast_dir / "inference_metadata.json", metadata)
    return metadata
