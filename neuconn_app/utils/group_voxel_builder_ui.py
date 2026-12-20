"""Structured Streamlit builder for the custom voxelwise group model (Stage 3).

The builder is deliberately split in two:

* **pure functions** (:func:`default_state`, :func:`validate_state`,
  :func:`build_spec`, :func:`build_plan`, :func:`discover_map_manifest`) that
  contain every rule and can be unit-tested without Streamlit;
* :func:`render_custom_voxel_builder`, a thin widget layer that only collects
  the state and calls those functions.

Rules the builder enforces **before** a run is offered:

* the estimator / response / inference combination must be supported;
* a MixedLM requires ``response_unit='session'`` **and** a random subject
  intercept; a random intercept is rejected everywhere else;
* an ANCOVA requires ``response_unit='delta'`` **and** a declared baseline
  covariate / map;
* after collapsing to ``delta`` / ``subject_mean`` there is no session/time
  term and no ``group:session`` interaction;
* ``pooled_delta_t`` accepts only the grouping main effect and exactly two
  grouping levels;
* at least one named contrast with an explicit direction is required;
* ``inference='ptfce'`` requires an explicit external tool configuration.

No arbitrary formula string is ever evaluated: every fixed effect is a
declared variable and every contrast is a structured cell / covariate weight.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .group_model_spec import (
    ESTIMATORS,
    INFERENCE_METHODS,
    RESPONSE_UNITS,
    SUPPORTED_ESTIMATOR_INFERENCE,
    SUPPORTED_ESTIMATOR_RESPONSE,
    BaselineCovariate,
    CategoricalNuisance,
    ContinuousCovariate,
    GroupingFactor,
    Identifiers,
    InteractionTerm,
    ModelSpec,
    ModelSpecError,
    RandomIntercept,
    covariate_contrast,
    group_contrast,
    interaction_contrast,
    session_contrast,
    validate_safe_name,
)
from .group_ptfce_adapter import PTFCEConfig
from .group_voxel_model_engine import DEFAULT_MIXEDLM_METHODS, MixedLMPolicy
from .group_voxel_research_gate import (
    RESEARCH_ACKNOWLEDGEMENT_TEXT,
    requires_research_acknowledgement,
)
from .group_voxel_pipeline import (
    MAP_PATH_COLUMN,
    VoxelPipelineError,
    VoxelPlan,
    estimate_workload,
    join_participant_metadata,
    plan_fingerprint,
    preview_plan,
)

__all__ = [
    "BUILDER_STATE_VERSION",
    "BUILDER_ESTIMATORS",
    "MAP_FAMILIES",
    "COLLAPSED_RESPONSE_UNITS",
    "SEED_TOKEN_FORMAT",
    "PTFCE_REQUIRED_TOOL_KEYS",
    "PTFCE_OPTIONAL_TOOL_KEYS",
    "LOCAL_RUN_MAX_VOXELS",
    "LOCAL_RUN_MAX_SECONDS",
    "allowed_covariate_scopes",
    "external_tool_settings",
    "missing_ptfce_tool_keys",
    "ptfce_config_from_app_config",
    "ptfce_tool_display",
    "default_allowed_root",
    "mask_voxel_count",
    "default_covariate_declaration",
    "parse_seed_map_name",
    "default_state",
    "validate_state",
    "build_spec",
    "build_plan",
    "discover_map_manifest",
    "contrast_from_state",
    "render_custom_voxel_builder",
]

#: Version of the builder state contract.
BUILDER_STATE_VERSION = "group-voxel-builder/1"

#: Estimators the builder offers (plain OLS has no validated voxelwise path).
BUILDER_ESTIMATORS = ("mixedlm", "ancova", "pooled_delta_t")

#: Map families the existing discovery understands.
MAP_FAMILIES = ("alff", "reho", "seed")

_XCPD_SPACE = "MNI152NLin6Asym"


def default_state() -> dict[str, Any]:
    """The initial, valid-by-construction builder state."""
    return {
        "state_version": BUILDER_STATE_VERSION,
        "name": "custom_voxel_model",
        "description": "",
        "subject_column": "participant_id",
        "session_column": "session_id",
        "map_id_column": "map_id",
        "session_pair": ["ses-01", "ses-02"],
        "response_unit": "delta",
        "estimator": "pooled_delta_t",
        "inference": "none",
        "alpha": 0.05,
        "group_variable": "group",
        "group_levels": ["Control", "Walking"],
        "group_reference": "Control",
        "main_effects": ["group"],
        "interactions": [],
        "continuous_covariates": [],
        "categorical_nuisances": [],
        "baseline": None,
        "random_intercept": False,
        "contrasts": [
            {
                "name": "walking_vs_control",
                "kind": "group",
                "variable": "group",
                "target": "Walking",
                "reference": "Control",
            }
        ],
        "ptfce_directions": ["positive", "negative"],
        "nonfinite_policy": "error",
        "overwrite": False,
        "chunk_size": 0,
        "mixedlm_methods": list(DEFAULT_MIXEDLM_METHODS),
        "mixedlm_single_method": "",
        "mixedlm_maxiter": 200,
        "mixedlm_reml": True,
        "research_acknowledged": False,
        "session_metadata_path": "",
    }


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


#: Response units that collapse the session pair into one row per subject.
COLLAPSED_RESPONSE_UNITS = ("delta", "subject_mean")


def allowed_covariate_scopes(response_unit: str) -> tuple[str, ...]:
    """Temporal scopes a continuous covariate may use for this response unit.

    A collapsed unit has no per-session row, so ``session`` is not available
    (the compiler rejects it with ``session_scope_in_collapsed_unit``).
    """
    if str(response_unit) in COLLAPSED_RESPONSE_UNITS:
        return ("subject_mean", "delta")
    return ("subject_mean", "delta", "session")


def default_covariate_declaration(
    name: str, response_unit: str, estimator: str
) -> dict[str, Any]:
    """The default declaration for a participant-level continuous covariate.

    A participant-level variable such as ``age`` is constant within a subject,
    so the honest declaration is ``temporal_scope='subject_mean'`` **with**
    ``subject_constant=True``: that is the only combination the compiler treats
    as resolvable from any available row, and it is valid for every response
    unit (including a collapsed ``delta`` / ``subject_mean`` and an ANCOVA).

    A genuinely session-varying covariate must be declared explicitly with
    ``temporal_scope='session'`` and ``subject_constant=False``; that is only
    possible for a long-format session model.
    """
    return {
        "name": str(name),
        "standardization": "center",
        "temporal_scope": "subject_mean",
        "subject_constant": True,
    }


def validate_state(state: Mapping[str, Any]) -> list[str]:
    """Return the reasons the current state may not be run (empty = runnable).

    Every message is actionable and names the offending control.
    """
    problems: list[str] = []

    response = str(state.get("response_unit", ""))
    estimator = str(state.get("estimator", ""))
    inference = str(state.get("inference", "none"))

    if response not in RESPONSE_UNITS:
        problems.append(f"response_unit {response!r} is not one of {list(RESPONSE_UNITS)}")
    if estimator not in BUILDER_ESTIMATORS:
        problems.append(
            f"estimator {estimator!r} is not offered by this builder "
            f"({list(BUILDER_ESTIMATORS)})"
        )
    if inference not in INFERENCE_METHODS:
        problems.append(
            f"inference {inference!r} is not one of {list(INFERENCE_METHODS)}"
        )

    if estimator in SUPPORTED_ESTIMATOR_RESPONSE and response:
        supported = SUPPORTED_ESTIMATOR_RESPONSE[estimator]
        if response not in supported:
            problems.append(
                f"estimator {estimator!r} does not support response_unit {response!r}; "
                f"supported response units are {list(supported)}"
            )
    if estimator in SUPPORTED_ESTIMATOR_INFERENCE and inference:
        supported_inference = SUPPORTED_ESTIMATOR_INFERENCE[estimator]
        if inference not in supported_inference:
            problems.append(
                f"inference {inference!r} is not supported for estimator "
                f"{estimator!r}; supported methods are {list(supported_inference)}"
            )

    session_column = str(state.get("session_column", ""))
    main_effects = [str(item) for item in _as_list(state.get("main_effects"))]
    interactions = list(_as_list(state.get("interactions")))

    if estimator == "mixedlm":
        if response != "session":
            problems.append(
                "a MixedLM needs response_unit='session' (long format, one row per "
                f"subject x session); got {response!r}"
            )
        if not state.get("random_intercept"):
            problems.append(
                "a MixedLM requires the random subject intercept to be enabled"
            )
    elif state.get("random_intercept"):
        problems.append(
            f"a random subject intercept is meaningless for estimator {estimator!r}; "
            "only a session MixedLM can use it"
        )

    baseline = state.get("baseline")
    if estimator == "ancova":
        if response != "delta":
            problems.append(
                "an ANCOVA needs response_unit='delta' (baseline-adjusted change); "
                f"got {response!r}"
            )
        if not baseline:
            problems.append(
                "an ANCOVA requires a declared baseline covariate and baseline map"
            )
    if baseline and response != "delta":
        problems.append(
            "a baseline covariate is only supported with response_unit='delta'"
        )
    if baseline and str(baseline.get("name", "")) not in main_effects:
        problems.append(
            f"baseline covariate {baseline.get('name')!r} must also be listed in the "
            "fixed main effects"
        )

    if response in ("delta", "subject_mean"):
        if session_column in main_effects:
            problems.append(
                f"response_unit {response!r} already collapses the session pair, so the "
                f"session/time main effect {session_column!r} must not be selected"
            )
        for term in interactions:
            if session_column in (str(term.get("left")), str(term.get("right"))):
                problems.append(
                    "an interaction involving the session/time variable is not "
                    f"available after collapsing to {response!r}; use a long-format "
                    "session MixedLM instead"
                )

    # -- covariate temporal scope / constancy -----------------------------
    collapsed = response in COLLAPSED_RESPONSE_UNITS
    allowed_scopes = allowed_covariate_scopes(response)
    for item in _as_list(state.get("continuous_covariates")):
        name = str(item.get("name", ""))
        scope = str(item.get("temporal_scope", "session"))
        constant = bool(item.get("subject_constant", False))
        if scope not in ("session", "subject_mean", "delta"):
            problems.append(
                f"continuous covariate {name!r} has an unsupported temporal_scope "
                f"{scope!r}; use one of {list(allowed_scopes)}"
            )
            continue
        if scope not in allowed_scopes:
            problems.append(
                f"continuous covariate {name!r} has temporal_scope={scope!r} but "
                f"response_unit {response!r} collapses the session pair; declare "
                f"temporal_scope in {list(allowed_scopes)}"
            )
        if constant and scope != "subject_mean":
            problems.append(
                f"continuous covariate {name!r} is declared subject_constant but has "
                f"temporal_scope={scope!r}; only a subject_mean covariate can be "
                "declared constant within a subject"
            )
    for item in _as_list(state.get("categorical_nuisances")):
        name = str(item.get("name", ""))
        scope = str(item.get("temporal_scope", "subject_mean"))
        if scope not in ("session", "subject_mean"):
            problems.append(
                f"categorical nuisance {name!r} has an unsupported temporal_scope "
                f"{scope!r}; use 'session' or 'subject_mean'"
            )
        elif collapsed and scope == "session":
            problems.append(
                f"categorical nuisance {name!r} has temporal_scope='session' but "
                f"response_unit {response!r} collapses the session pair; declare "
                "temporal_scope='subject_mean'"
            )

    if estimator == "pooled_delta_t":
        levels = [str(item) for item in _as_list(state.get("group_levels"))]
        if len(levels) != 2:
            problems.append(
                "the pooled two-group delta path requires exactly two grouping "
                f"levels; got {levels}"
            )
        extra = [
            name
            for name in main_effects
            if name != str(state.get("group_variable", ""))
        ]
        if extra:
            problems.append(
                "the pooled two-group delta path supports only the grouping main "
                f"effect; remove {extra}"
            )
        if (
            _as_list(state.get("continuous_covariates"))
            or _as_list(state.get("categorical_nuisances"))
            or baseline
        ):
            problems.append(
                "the pooled two-group delta path does not support covariates, "
                "nuisances or a baseline term"
            )
        if interactions:
            problems.append(
                "the pooled two-group delta path does not support interactions"
            )

    contrasts = list(_as_list(state.get("contrasts")))
    if not contrasts:
        problems.append("at least one named contrast is required")
    seen: set[str] = set()
    for entry in contrasts:
        name = str(entry.get("name", "")).strip()
        if not name:
            problems.append("every contrast needs a name")
            continue
        try:
            validate_safe_name(name, "contrast.name")
        except ValueError as exc:
            problems.append(str(exc))
        if name in seen:
            problems.append(f"contrast name {name!r} is declared twice")
        seen.add(name)
        kind = str(entry.get("kind", ""))
        if kind not in ("group", "session", "interaction", "covariate"):
            problems.append(
                f"contrast {name!r} has an unsupported kind {kind!r}; use one of "
                "group / session / interaction / covariate"
            )

    for direction in _as_list(state.get("ptfce_directions")):
        if str(direction) not in ("positive", "negative"):
            problems.append(
                f"pTFCE direction {direction!r} must be 'positive' or 'negative'"
            )

    if not problems:
        try:
            build_spec(state)
        except (ModelSpecError, ValueError) as exc:
            problems.append(str(exc))
    return problems


def contrast_from_state(entry: Mapping[str, Any]):
    """Build one structured :class:`Contrast` from a builder entry."""
    name = str(entry["name"])
    kind = str(entry.get("kind", "group"))
    if kind == "group":
        return group_contrast(
            name,
            variable=str(entry["variable"]),
            target=str(entry["target"]),
            reference=str(entry["reference"]),
        )
    if kind == "session":
        return session_contrast(
            name,
            variable=str(entry["variable"]),
            post=str(entry["post"]),
            pre=str(entry["pre"]),
        )
    if kind == "interaction":
        return interaction_contrast(
            name,
            left=str(entry["left"]),
            right=str(entry["right"]),
            left_target=str(entry["left_target"]),
            left_reference=str(entry["left_reference"]),
            right_target=str(entry["right_target"]),
            right_reference=str(entry["right_reference"]),
        )
    if kind == "covariate":
        return covariate_contrast(
            name,
            variable=str(entry["variable"]),
            per_unit=float(entry.get("per_unit", 1.0)),
        )
    raise ModelSpecError(f"contrast {name!r} has an unsupported kind {kind!r}")


def build_spec(state: Mapping[str, Any]) -> ModelSpec:
    """Build the :class:`ModelSpec` described by the builder state."""
    session_pair = [str(item) for item in _as_list(state.get("session_pair"))]
    if len(session_pair) != 2:
        raise ModelSpecError(
            "the ordered session pair must contain exactly two labels (pre, post)"
        )
    identifiers = Identifiers(
        subject=str(state["subject_column"]),
        session=str(state["session_column"]),
        map_id=str(state["map_id_column"]),
        session_pair=(session_pair[0], session_pair[1]),
    )
    grouping = GroupingFactor(
        variable=str(state["group_variable"]),
        levels=tuple(str(item) for item in _as_list(state["group_levels"])),
        reference=str(state["group_reference"]),
    )
    baseline_state = state.get("baseline")
    baseline = (
        BaselineCovariate(
            name=str(baseline_state["name"]),
            standardization=str(baseline_state.get("standardization", "center")),
        )
        if baseline_state
        else None
    )
    random_intercept = (
        RandomIntercept(grouping=identifiers.subject)
        if state.get("random_intercept")
        else None
    )
    return ModelSpec(
        response_unit=str(state["response_unit"]),
        identifiers=identifiers,
        grouping=grouping,
        main_effects=tuple(str(item) for item in _as_list(state.get("main_effects"))),
        estimator=str(state["estimator"]),
        inference=str(state.get("inference", "none")),
        alpha=float(state.get("alpha", 0.05)),
        continuous_covariates=tuple(
            ContinuousCovariate(
                name=str(item["name"]),
                standardization=str(item.get("standardization", "center")),
                temporal_scope=str(item.get("temporal_scope", "session")),
                subject_constant=bool(item.get("subject_constant", False)),
            )
            for item in _as_list(state.get("continuous_covariates"))
        ),
        categorical_nuisances=tuple(
            CategoricalNuisance(
                name=str(item["name"]),
                reference=str(item["reference"]),
                levels=tuple(str(level) for level in _as_list(item.get("levels"))),
                temporal_scope=str(item.get("temporal_scope", "subject_mean")),
            )
            for item in _as_list(state.get("categorical_nuisances"))
        ),
        baseline=baseline,
        interactions=tuple(
            InteractionTerm(left=str(item["left"]), right=str(item["right"]))
            for item in _as_list(state.get("interactions"))
        ),
        random_intercept=random_intercept,
        contrasts=tuple(
            contrast_from_state(entry) for entry in _as_list(state.get("contrasts"))
        ),
        name=str(state.get("name", "")),
        description=str(state.get("description", "")),
    )


def build_plan(
    state: Mapping[str, Any],
    *,
    manifest: pd.DataFrame,
    participants: pd.DataFrame | None,
    mask_path: str,
    output_dir: str,
    allowed_root: str,
    ptfce_config: PTFCEConfig | None = None,
    session_metadata: pd.DataFrame | None = None,
) -> VoxelPlan:
    """Build the :class:`VoxelPlan` for the current builder state."""
    spec = build_spec(state)
    table = join_participant_metadata(
        manifest,
        participants,
        subject_column=spec.identifiers.subject,
        session_column=spec.identifiers.session,
        session_metadata=session_metadata,
    )
    map_paths = {
        str(row[spec.identifiers.map_id]): str(row[MAP_PATH_COLUMN])
        for _, row in manifest.iterrows()
    }
    chunk_size = int(state.get("chunk_size") or 0)
    policy = None
    if spec.estimator == "mixedlm":
        single = str(state.get("mixedlm_single_method", "") or "").strip()
        if single:
            policy = MixedLMPolicy.single_method(
                single,
                reml=bool(state.get("mixedlm_reml", True)),
                maxiter=int(state.get("mixedlm_maxiter", 200)),
            )
        else:
            chain = tuple(
                str(item).strip()
                for item in _as_list(state.get("mixedlm_methods"))
                if str(item).strip()
            )
            policy = MixedLMPolicy(
                reml=bool(state.get("mixedlm_reml", True)),
                methods=chain or DEFAULT_MIXEDLM_METHODS,
                maxiter=int(state.get("mixedlm_maxiter", 200)),
            )
    return VoxelPlan(
        spec=spec,
        analysis_table=table,
        map_paths=map_paths,
        mask_path=str(mask_path),
        output_dir=str(output_dir),
        allowed_root=str(allowed_root),
        inference=spec.inference,
        alpha=spec.alpha,
        ptfce_config=ptfce_config,
        ptfce_directions=tuple(
            str(item) for item in _as_list(state.get("ptfce_directions"))
        )
        or ("positive",),
        nonfinite_policy=str(state.get("nonfinite_policy", "error")),
        overwrite=bool(state.get("overwrite", False)),
        mixedlm_policy=policy,
        chunk_size=chunk_size or None,
        research_acknowledged=bool(state.get("research_acknowledged", False)),
    )


# ---------------------------------------------------------------------------
# Map discovery (existing discovery only; never a new analysis)
# ---------------------------------------------------------------------------

#: Exact filename grammar of an existing subject-level seed-to-voxel z-map::
#:
#:     sub-<ID>_ses-<LABEL>_seed-<SEED>_measure-<MEASURE>_seed-to-voxel_zmap.nii.gz
#:
#: ``<SEED>`` is the **full** seed token, e.g.
#: ``atlas-4S256Parcels_parcel-LH_SomMot_15``.  Matching is done on the
#: extracted token with ``==``, never on a substring, so
#: ``atlas-X_parcel-Y`` can no longer select ``atlas-X_parcel-YZ``.
SEED_MAP_PATTERN = re.compile(
    r"_seed-(?P<seed>.+?)_measure-(?P<measure>[A-Za-z0-9_]+?)"
    r"_seed-to-voxel_zmap\.nii\.gz$"
)

#: Human-readable description of the seed token the builder expects.
SEED_TOKEN_FORMAT = (
    "the full seed token as it appears in the filename, e.g. "
    "'atlas-4S256Parcels_parcel-LH_SomMot_15' (the part between '_seed-' and "
    "'_measure-')"
)


def parse_seed_map_name(name: str) -> tuple[str | None, str | None]:
    """Return ``(seed_token, measure_token)`` of a seed-to-voxel z-map name.

    ``(None, None)`` when the name does not follow the documented grammar.
    """
    match = SEED_MAP_PATTERN.search(str(name))
    if match is None:
        return None, None
    return match.group("seed"), match.group("measure")


def discover_map_manifest(
    bids_root: str | Path,
    pipeline: str,
    family: str,
    *,
    seed: str | None = None,
    measure: str | None = None,
    subject_column: str = "participant_id",
    session_column: str = "session_id",
    map_id_column: str = "map_id",
) -> pd.DataFrame:
    """Build a ``subject / session / map_id / path`` manifest by discovery.

    ``alff`` and ``reho`` use the existing XCP-D discovery; ``seed`` scans the
    existing subject-level seed-to-voxel z-maps.  ``seed`` must be the **full**
    seed token (see :data:`SEED_TOKEN_FORMAT`) and is matched **exactly**
    against the token parsed out of the filename.  Nothing is written and no
    analysis is run.  An empty frame means "nothing matched" and is reported as
    such by the caller.
    """
    if family not in MAP_FAMILIES:
        raise VoxelPipelineError(
            f"unknown map family {family!r}; supported families are {list(MAP_FAMILIES)}"
        )
    root = Path(str(bids_root)).expanduser()
    rows: list[dict[str, str]] = []

    if family in ("alff", "reho"):
        from .xcpd_outputs import XcpdDiscovery

        discovery = XcpdDiscovery(root, pipeline=pipeline)
        stat = "alff" if family == "alff" else "reho"
        for subject in discovery.list_subjects(pipeline):
            for session in discovery.list_sessions(subject, pipeline):
                outputs = discovery.get(subject, session, pipeline)
                path = outputs.alff_map if stat == "alff" else outputs.reho_map
                if path is None:
                    continue
                rows.append(
                    {
                        subject_column: subject,
                        session_column: session,
                        map_id_column: f"{subject}_{session}_{stat}",
                        MAP_PATH_COLUMN: str(path),
                    }
                )
    else:
        base = root / "derivatives" / "connectivity" / pipeline
        if not base.exists():
            return pd.DataFrame(
                columns=[subject_column, session_column, map_id_column, MAP_PATH_COLUMN]
            )
        pattern = "sub-*/ses-*/seed/*/*_seed-to-voxel_zmap.nii.gz"
        for path in sorted(base.glob(pattern)):
            parts = path.relative_to(base).parts
            subject, session = parts[0], parts[1]
            name = path.name
            seed_token, measure_token = parse_seed_map_name(name)
            if seed_token is None:
                # a file that does not follow the documented grammar is never
                # silently selected by a partial match
                continue
            if seed and seed_token != str(seed):
                continue
            if measure and measure_token != str(measure):
                continue
            rows.append(
                {
                    subject_column: subject,
                    session_column: session,
                    map_id_column: f"{subject}_{session}_{name}",
                    MAP_PATH_COLUMN: str(path),
                }
            )

    return pd.DataFrame(
        rows, columns=[subject_column, session_column, map_id_column, MAP_PATH_COLUMN]
    )


# ---------------------------------------------------------------------------
# Streamlit rendering
# ---------------------------------------------------------------------------

#: ``external_tools`` keys the pTFCE correction needs.  They are read from the
#: application configuration only — the builder never offers a free-text field
#: for an executable, so a user cannot type an arbitrary command.
PTFCE_REQUIRED_TOOL_KEYS = ("ptfce_rscript", "ptfce_smoothest")

#: Optional ``external_tools`` key (an R library directory).
PTFCE_OPTIONAL_TOOL_KEYS = ("ptfce_r_library",)

#: Largest number of in-mask voxels a **local** run may process.  A run above
#: this is refused locally.  The cluster route is a dry-run planner only: its
#: execution is disabled and it has never been exercised live, so it cannot
#: absorb a larger workload.
LOCAL_RUN_MAX_VOXELS = 50_000

#: Longest estimated runtime a **local** run may take.  A run above this is
#: refused locally.  The cluster route is a dry-run planner only: its execution
#: is disabled and it has never been exercised live, so it cannot absorb a
#: longer workload.
LOCAL_RUN_MAX_SECONDS = 900.0


def external_tool_settings(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``external_tools`` section of the application configuration."""
    if not isinstance(config, Mapping):
        return {}
    section = config.get("external_tools")
    return dict(section) if isinstance(section, Mapping) else {}


def missing_ptfce_tool_keys(config: Mapping[str, Any] | None) -> list[str]:
    """Required pTFCE tool keys that are absent or empty."""
    tools = external_tool_settings(config)
    return [
        key
        for key in PTFCE_REQUIRED_TOOL_KEYS
        if not str(tools.get(key, "") or "").strip()
    ]


def ptfce_config_from_app_config(
    config: Mapping[str, Any] | None, *, alpha: float
) -> PTFCEConfig | None:
    """Build the pTFCE adapter configuration from the application config.

    Returns ``None`` when a required tool is not configured; the caller then
    disables the run and shows the administrator instruction.  The R script is
    never configurable: it is the repository-shipped generic script resolved
    from the module location.
    """
    if missing_ptfce_tool_keys(config):
        return None
    tools = external_tool_settings(config)
    r_library = str(tools.get("ptfce_r_library", "") or "").strip()
    return PTFCEConfig(
        rscript=str(tools["ptfce_rscript"]).strip(),
        r_library=r_library or None,
        smoothest=str(tools["ptfce_smoothest"]).strip(),
        alpha=float(alpha),
    )


def ptfce_tool_display(config: Mapping[str, Any] | None) -> dict[str, str]:
    """Read-only, resolved tool values for display."""
    tools = external_tool_settings(config)
    display: dict[str, str] = {}
    for key in (*PTFCE_REQUIRED_TOOL_KEYS, *PTFCE_OPTIONAL_TOOL_KEYS):
        raw = str(tools.get(key, "") or "").strip()
        display[key] = raw if raw else "(not configured)"
    display["r_script"] = str(PTFCEConfig().resolved().r_script)
    return display


def default_allowed_root(config: Mapping[str, Any] | None, bids_root: str | Path) -> str:
    """The project derivatives directory, used as the default allowed root."""
    if isinstance(config, Mapping):
        paths = config.get("paths")
        if isinstance(paths, Mapping):
            derivatives = str(paths.get("derivatives_dir", "") or "").strip()
            if derivatives and "${" not in derivatives:
                return derivatives
    return str(Path(str(bids_root)).expanduser() / "derivatives")


@functools.lru_cache(maxsize=8)
def _mask_voxel_count_cached(path: str, mtime: float, size: int) -> int | None:
    try:
        import nibabel as nib

        data = np.asanyarray(nib.load(path).dataobj)
        return int(np.count_nonzero(data > 0.5))
    except Exception:  # noqa: BLE001 - a mask we cannot read is simply unknown
        return None


def mask_voxel_count(mask_path: str | Path) -> int | None:
    """In-mask voxel count, or ``None`` when the mask cannot be read."""
    path = Path(str(mask_path)).expanduser()
    try:
        stat = path.stat()
    except OSError:
        return None
    return _mask_voxel_count_cached(str(path), stat.st_mtime, stat.st_size)


def _widget_state(key: str, default: Any) -> Any:
    import streamlit as st

    return st.session_state.get(key, default)


def render_custom_voxel_builder(
    config: Mapping[str, Any],
    bids_root: str | Path,
    *,
    state_prefix: str = "submit_group_custom_",
) -> None:
    """Render the whole structured builder.

    The submission / execution controls are disabled unless the configuration
    fingerprint still equals the one captured by the validated preview, the
    model compiles, the required external tools are configured and the run
    fits inside the local workload limits.
    """
    import streamlit as st

    from . import ui_help
    from .group_voxel_pipeline import execute_plan

    root = Path(str(bids_root)).expanduser()
    state_key = f"{state_prefix}state"
    preview_key = f"{state_prefix}preview"
    fingerprint_key = f"{state_prefix}validated_fingerprint"

    if state_key not in st.session_state:
        st.session_state[state_key] = default_state()
    state: dict[str, Any] = dict(st.session_state[state_key])

    st.subheader("Custom voxel model")
    st.caption(
        "Structured controls only — no formula string is ever evaluated. The "
        "preview and the execution compile the model with the same "
        "`compile_model_strict`."
    )
    st.warning(
        "The cluster route for this model is a dry-run planner only: its "
        "execution is disabled and it has never been exercised live. Real-cohort "
        "custom voxel inference is prohibited regardless of estimator — no "
        "MixedLM acknowledgement, and no estimator choice, authorises real use. "
        "Anything this page produces is synthetic / exploratory and NOT "
        "CALIBRATED."
    )

    # -- inputs -----------------------------------------------------------
    st.markdown("#### Inputs")
    pipeline = st.selectbox(
        "Pipeline",
        ["fc", "fc_gsr", "ec"],
        key=f"{state_prefix}pipeline",
        help=ui_help.resolve_tooltip("control.select_view"),
    )
    family = st.selectbox(
        "Map family",
        list(MAP_FAMILIES),
        key=f"{state_prefix}family",
        help=ui_help.resolve_tooltip("control.select_analysis_item"),
    )
    seed = None
    measure = None
    if family == "seed":
        seed = st.text_input(
            "Seed token",
            key=f"{state_prefix}seed",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        st.caption(f"Seed token must be {SEED_TOKEN_FORMAT}.")
        measure = st.text_input(
            "Measure",
            value="pearson",
            key=f"{state_prefix}measure",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        st.caption("Measure is matched exactly against the 'measure-<name>' token.")

    manifest = discover_map_manifest(
        root,
        pipeline,
        family,
        seed=seed or None,
        measure=measure or None,
        subject_column=state["subject_column"],
        session_column=state["session_column"],
        map_id_column=state["map_id_column"],
    )
    if manifest.empty:
        st.warning(
            "No map matched this family / pipeline / seed / measure. Nothing is "
            "discovered, so no run can be offered."
        )
        return
    st.success(f"Discovered {len(manifest)} map(s).")

    participants_path = st.text_input(
        "Full participant metadata table (TSV/CSV)",
        value=str(root / "bids" / "participants.tsv"),
        key=f"{state_prefix}participants",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    participants = None
    participants_file = Path(participants_path).expanduser()
    if participants_file.exists():
        sep = "\t" if participants_file.suffix.lower() in (".tsv", ".txt") else ","
        participants = pd.read_csv(participants_file, sep=sep)
        st.caption(
            f"Participant metadata columns: {sorted(participants.columns)}"
        )
    else:
        st.warning(
            "Participant metadata not found; covariates cannot be joined and any "
            "declared covariate will be reported as missing."
        )

    session_metadata_path = st.text_input(
        "Session-level metadata table (TSV/CSV, optional)",
        value=str(state.get("session_metadata_path", "")),
        key=f"{state_prefix}session_metadata",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    state["session_metadata_path"] = str(session_metadata_path)
    session_metadata = None
    session_metadata_file = Path(str(session_metadata_path)).expanduser()
    if str(session_metadata_path).strip():
        if not session_metadata_file.exists():
            st.error(
                "Session-level metadata table not found; a session-scoped "
                "covariate cannot be delivered without it."
            )
            return
        sep = (
            "\t"
            if session_metadata_file.suffix.lower() in (".tsv", ".txt")
            else ","
        )
        session_metadata = pd.read_csv(session_metadata_file, sep=sep)
        st.caption(
            f"Session metadata columns: {sorted(session_metadata.columns)}; "
            "joined by (subject, session)."
        )

    # -- model ------------------------------------------------------------
    st.markdown("#### Model")
    state["response_unit"] = st.selectbox(
        "Response unit",
        list(RESPONSE_UNITS),
        index=list(RESPONSE_UNITS).index(state["response_unit"]),
        key=f"{state_prefix}response_unit",
        help=ui_help.resolve_tooltip("control.select_analysis_item"),
    )
    state["estimator"] = st.selectbox(
        "Estimator",
        list(BUILDER_ESTIMATORS),
        index=list(BUILDER_ESTIMATORS).index(state["estimator"]),
        key=f"{state_prefix}estimator",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    state["inference"] = st.selectbox(
        "Inference",
        list(INFERENCE_METHODS),
        index=list(INFERENCE_METHODS).index(state["inference"]),
        key=f"{state_prefix}inference",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    state["alpha"] = float(
        st.number_input(
            "Alpha",
            min_value=0.001,
            max_value=0.2,
            value=float(state["alpha"]),
            step=0.005,
            key=f"{state_prefix}alpha",
            help=ui_help.resolve_tooltip("control.enter_number"),
        )
    )
    state["group_variable"] = st.text_input(
        "Group variable",
        value=state["group_variable"],
        key=f"{state_prefix}group_var",
        help=ui_help.resolve_tooltip("control.enter_pattern"),
    )
    levels_text = st.text_input(
        "Group levels (comma separated, ordered)",
        value=",".join(state["group_levels"]),
        key=f"{state_prefix}group_levels",
        help=ui_help.resolve_tooltip("control.enter_pattern"),
    )
    state["group_levels"] = [
        item.strip() for item in levels_text.split(",") if item.strip()
    ]
    state["group_reference"] = st.text_input(
        "Group reference level",
        value=state["group_reference"],
        key=f"{state_prefix}group_ref",
        help=ui_help.resolve_tooltip("control.enter_pattern"),
    )
    session_text = st.text_input(
        "Ordered session pair (pre, post)",
        value=",".join(state["session_pair"]),
        key=f"{state_prefix}session_pair",
        help=ui_help.resolve_tooltip("control.enter_pattern"),
    )
    state["session_pair"] = [
        item.strip() for item in session_text.split(",") if item.strip()
    ]

    covariate_columns = (
        sorted(
            name
            for name in (participants.columns if participants is not None else [])
            if name not in (state["subject_column"], state["session_column"])
        )
        if participants is not None
        else []
    )
    state["main_effects"] = st.multiselect(
        "Fixed main effects",
        options=sorted(
            {state["group_variable"], state["session_column"], *covariate_columns}
        ),
        default=state["main_effects"],
        key=f"{state_prefix}main_effects",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    state["random_intercept"] = st.checkbox(
        "Random subject intercept (MixedLM only)",
        value=bool(state["random_intercept"]),
        key=f"{state_prefix}random_intercept",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )

    continuous = st.multiselect(
        "Continuous nuisance variables (joined from the full participant metadata)",
        options=covariate_columns,
        default=[item["name"] for item in state["continuous_covariates"]],
        key=f"{state_prefix}continuous",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    allowed_scopes = allowed_covariate_scopes(state["response_unit"])
    existing_continuous = {
        str(item.get("name")): item for item in state["continuous_covariates"]
    }
    declarations: list[dict[str, Any]] = []
    for name in continuous:
        defaults = default_covariate_declaration(
            name, state["response_unit"], state["estimator"]
        )
        previous = existing_continuous.get(str(name), {})
        scope_default = str(previous.get("temporal_scope", defaults["temporal_scope"]))
        if scope_default not in allowed_scopes:
            scope_default = defaults["temporal_scope"]
        with st.expander(f"Continuous covariate: {name}", expanded=False):
            st.caption(
                "A participant-level variable (age, education, ...) is constant "
                "within a subject: keep 'subject_mean' + constant. Only a "
                "genuinely session-varying covariate may use 'session', and only "
                "for a long-format session model."
            )
            scope = st.selectbox(
                "Temporal scope",
                list(allowed_scopes),
                index=list(allowed_scopes).index(scope_default),
                key=f"{state_prefix}cov_scope_{name}",
                help=ui_help.resolve_tooltip("control.set_analysis_option"),
            )
            constant = st.checkbox(
                "Constant within subject",
                value=bool(
                    previous.get("subject_constant", defaults["subject_constant"])
                )
                and scope == "subject_mean",
                disabled=scope != "subject_mean",
                key=f"{state_prefix}cov_constant_{name}",
                help=ui_help.resolve_tooltip("control.set_config_option"),
            )
            standardization = st.selectbox(
                "Standardization",
                ["none", "center", "zscore"],
                index=["none", "center", "zscore"].index(
                    str(previous.get("standardization", defaults["standardization"]))
                ),
                key=f"{state_prefix}cov_std_{name}",
                help=ui_help.resolve_tooltip("control.set_analysis_option"),
            )
        declarations.append(
            {
                "name": name,
                "standardization": standardization,
                "temporal_scope": scope,
                "subject_constant": bool(constant),
            }
        )
    state["continuous_covariates"] = declarations

    categorical = st.multiselect(
        "Categorical nuisance variables (joined from the full participant metadata)",
        options=covariate_columns,
        default=[item["name"] for item in state["categorical_nuisances"]],
        key=f"{state_prefix}categorical",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    categorical_scopes = (
        ("subject_mean",)
        if state["response_unit"] in COLLAPSED_RESPONSE_UNITS
        else ("subject_mean", "session")
    )
    existing_categorical = {
        str(item.get("name")): item for item in state["categorical_nuisances"]
    }
    state["categorical_nuisances"] = []
    for name in categorical:
        previous = existing_categorical.get(str(name), {})
        with st.expander(f"Categorical nuisance: {name}", expanded=False):
            reference = st.text_input(
                f"Reference level for {name}",
                value=str(previous.get("reference", "")),
                key=f"{state_prefix}catref_{name}",
                help=ui_help.resolve_tooltip("control.enter_pattern"),
            )
            scope = st.selectbox(
                "Temporal scope",
                list(categorical_scopes),
                index=0,
                key=f"{state_prefix}cat_scope_{name}",
                help=ui_help.resolve_tooltip("control.set_analysis_option"),
            )
        state["categorical_nuisances"].append(
            {
                "name": name,
                "reference": reference,
                "levels": [],
                "temporal_scope": scope,
            }
        )

    if state["estimator"] == "ancova":
        baseline_name = st.text_input(
            "Baseline covariate name",
            value="baseline",
            key=f"{state_prefix}baseline",
            help=ui_help.resolve_tooltip("control.enter_pattern"),
        )
        state["baseline"] = {"name": baseline_name, "standardization": "center"}
    else:
        state["baseline"] = None

    # -- contrasts --------------------------------------------------------
    st.markdown("#### Named contrasts")
    contrast_count = int(
        st.number_input(
            "Number of contrasts",
            min_value=1,
            max_value=10,
            value=max(1, len(state["contrasts"])),
            step=1,
            key=f"{state_prefix}contrast_count",
            help=ui_help.resolve_tooltip("control.enter_number"),
        )
    )
    entries: list[dict[str, Any]] = []
    for index in range(contrast_count):
        existing = state["contrasts"][index] if index < len(state["contrasts"]) else {}
        with st.expander(f"Contrast {index + 1}", expanded=index == 0):
            name = st.text_input(
                "Name",
                value=str(existing.get("name", f"contrast_{index + 1}")),
                key=f"{state_prefix}c{index}_name",
                help=ui_help.resolve_tooltip("control.enter_pattern"),
            )
            kind = st.selectbox(
                "Kind",
                ["group", "session", "interaction", "covariate"],
                index=["group", "session", "interaction", "covariate"].index(
                    str(existing.get("kind", "group"))
                ),
                key=f"{state_prefix}c{index}_kind",
                help=ui_help.resolve_tooltip("control.select_analysis_item"),
            )
            entry: dict[str, Any] = {"name": name, "kind": kind}
            if kind == "group":
                entry["variable"] = st.text_input(
                    "Variable",
                    value=str(existing.get("variable", state["group_variable"])),
                    key=f"{state_prefix}c{index}_var",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["target"] = st.text_input(
                    "Target level (+)",
                    value=str(existing.get("target", "")),
                    key=f"{state_prefix}c{index}_target",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["reference"] = st.text_input(
                    "Reference level (-)",
                    value=str(existing.get("reference", "")),
                    key=f"{state_prefix}c{index}_ref",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
            elif kind == "session":
                entry["variable"] = st.text_input(
                    "Variable",
                    value=str(existing.get("variable", state["session_column"])),
                    key=f"{state_prefix}c{index}_svar",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["post"] = st.text_input(
                    "Post level (+)",
                    value=str(existing.get("post", state["session_pair"][-1])),
                    key=f"{state_prefix}c{index}_post",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["pre"] = st.text_input(
                    "Pre level (-)",
                    value=str(existing.get("pre", state["session_pair"][0])),
                    key=f"{state_prefix}c{index}_pre",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
            elif kind == "interaction":
                entry["left"] = st.text_input(
                    "Left variable",
                    value=str(existing.get("left", state["group_variable"])),
                    key=f"{state_prefix}c{index}_left",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["right"] = st.text_input(
                    "Right variable",
                    value=str(existing.get("right", state["session_column"])),
                    key=f"{state_prefix}c{index}_right",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                for field_name in (
                    "left_target",
                    "left_reference",
                    "right_target",
                    "right_reference",
                ):
                    entry[field_name] = st.text_input(
                        field_name.replace("_", " "),
                        value=str(existing.get(field_name, "")),
                        key=f"{state_prefix}c{index}_{field_name}",
                        help=ui_help.resolve_tooltip("control.enter_pattern"),
                    )
            else:
                entry["variable"] = st.text_input(
                    "Covariate",
                    value=str(existing.get("variable", "")),
                    key=f"{state_prefix}c{index}_cov",
                    help=ui_help.resolve_tooltip("control.enter_pattern"),
                )
                entry["per_unit"] = float(
                    st.number_input(
                        "Per unit",
                        value=float(existing.get("per_unit", 1.0)),
                        key=f"{state_prefix}c{index}_per_unit",
                        help=ui_help.resolve_tooltip("control.enter_number"),
                    )
                )
            entries.append(entry)
    state["contrasts"] = entries

    # -- output / runtime -------------------------------------------------
    st.markdown("#### Output and runtime")
    state["output_dir"] = st.text_input(
        "Run output directory",
        value=str(root / "derivatives" / "connectivity" / "custom_voxel" / state["name"]),
        key=f"{state_prefix}output_dir",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    allowed_root_value = st.session_state.get(
        f"{state_prefix}allowed_root_value",
        default_allowed_root(config, root),
    )
    st.text_input(
        "Allowed derivatives root (path-mistake guard, not an authorization "
        "boundary)",
        value=str(allowed_root_value),
        key=f"{state_prefix}allowed_root",
        disabled=True,
        help=ui_help.resolve_tooltip("control.display_derived_path"),
    )
    state["allowed_root"] = str(allowed_root_value)
    st.caption(
        "This root only stops a path mistake: the run directory and every "
        "pTFCE directory must resolve inside it. It is read from the project "
        "configuration and is not an authorization boundary — it does not "
        "decide who may write, and it is not a substitute for filesystem "
        "permissions."
    )
    state["mask_path"] = st.text_input(
        "Brain mask (dilated MNI mask)",
        value=str(root / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"),
        key=f"{state_prefix}mask",
        help=ui_help.resolve_tooltip("control.enter_path"),
    )
    state["nonfinite_policy"] = st.selectbox(
        "Non-finite in-mask policy",
        ["error", "mask"],
        index=["error", "mask"].index(state["nonfinite_policy"]),
        key=f"{state_prefix}nonfinite",
        help=ui_help.resolve_tooltip("control.set_analysis_option"),
    )
    st.caption(ui_help.inline_guidance("destructive.replace_existing_run"))
    state["overwrite"] = st.checkbox(
        "Replace an existing run (only this module's own artifacts are removed)",
        value=bool(state["overwrite"]),
        key=f"{state_prefix}overwrite",
        help=ui_help.resolve_tooltip("destructive.replace_existing_run"),
    )
    state["chunk_size"] = int(
        st.number_input(
            "Voxel chunk size (0 = no chunking)",
            min_value=0,
            value=int(state["chunk_size"]),
            step=1000,
            key=f"{state_prefix}chunk",
            help=ui_help.resolve_tooltip("control.enter_number"),
        )
    )
    if state["inference"] == "ptfce":
        directions = st.multiselect(
            "pTFCE directions (one-sided)",
            ["positive", "negative"],
            default=state["ptfce_directions"],
            key=f"{state_prefix}directions",
            help=ui_help.resolve_tooltip("control.set_analysis_option"),
        )
        state["ptfce_directions"] = list(directions)

    # -- research gate (default OFF) ---------------------------------------
    if requires_research_acknowledgement(
        str(state["estimator"]), str(state["inference"])
    ):
        st.caption(RESEARCH_ACKNOWLEDGEMENT_TEXT)
        st.caption(
            "Ticking this box does not authorise real use: it only lets a "
            "synthetic / exploratory plan be built. Real-cohort custom voxel "
            "inference is prohibited regardless of estimator, and the cluster "
            "route stays a dry-run planner with execution disabled."
        )
        state["research_acknowledged"] = st.checkbox(
            "I acknowledge this path is research only and not calibrated",
            value=bool(state.get("research_acknowledged", False)),
            key=f"{state_prefix}research_ack",
            help=ui_help.resolve_tooltip("control.set_config_option"),
        )
    else:
        state["research_acknowledged"] = False

    st.session_state[state_key] = state

    # -- external tools (configuration only, never free text) --------------
    ptfce_config = None
    tools_missing = missing_ptfce_tool_keys(config)
    if state["inference"] == "ptfce":
        st.markdown("#### External tools (from the application configuration)")
        st.write(ptfce_tool_display(config))
        st.caption(
            "Executable paths are read from the application configuration only; "
            "this page never accepts a typed command."
        )
        if tools_missing:
            st.error(
                "pTFCE cannot run: the following application configuration keys "
                f"are empty: {', '.join(tools_missing)}. An administrator must "
                "set them under Settings → External Tools (or in the project "
                "configuration) before a pTFCE run can be offered."
            )
            return
        ptfce_config = ptfce_config_from_app_config(
            config, alpha=float(state["alpha"])
        )

    # -- validation -------------------------------------------------------
    problems = validate_state(state)
    if problems:
        st.error("This configuration cannot be run:")
        for problem in problems:
            st.markdown(f"- {problem}")
        return

    try:
        plan = build_plan(
            state,
            manifest=manifest,
            participants=participants,
            session_metadata=session_metadata,
            mask_path=state["mask_path"],
            output_dir=state["output_dir"],
            allowed_root=state["allowed_root"],
            ptfce_config=ptfce_config,
        )
    except (VoxelPipelineError, ModelSpecError, ValueError) as exc:
        st.error(f"Cannot build the plan: {exc}")
        return

    fingerprint = plan_fingerprint(plan)

    # Surface compile errors **immediately** and never offer a run for a model
    # that does not compile: the preview button and the run button are both
    # withheld until the model compiles.
    compile_check = preview_plan(plan)
    if not compile_check.get("valid"):
        st.error("This configuration does not compile; no run can be offered:")
        for error in compile_check.get("errors", []):
            st.markdown(f"- **{error.get('code')}** — {error.get('message')}")
        return

    if st.button(
        "Validate and preview",
        key=f"{state_prefix}preview_btn",
        help=ui_help.resolve_tooltip("control.preview"),
    ):
        preview = preview_plan(plan)
        st.session_state[preview_key] = preview
        st.session_state[fingerprint_key] = (
            fingerprint if preview.get("valid") else None
        )

    preview = st.session_state.get(preview_key)
    if preview:
        _render_preview(preview)

    validated = st.session_state.get(fingerprint_key)
    stale = validated != fingerprint
    if stale:
        st.warning(
            "The configuration changed since the last validated preview. "
            "Validate again before running."
        )

    # -- local workload guard ---------------------------------------------
    n_voxels = mask_voxel_count(state["mask_path"])
    workload = estimate_workload(
        compile_check.get("statistic", {}).get("estimator", plan.spec.estimator),
        n_voxels or 0,
    )
    st.warning(
        "A local run is synchronous: this session is blocked until it "
        "finishes, it cannot be cancelled from the page and it does not "
        "continue in the background. "
        + (
            f"Estimated serial time for {n_voxels} in-mask voxel(s): "
            f"{workload['estimated_minutes']:.1f} minute(s)."
            if n_voxels is not None
            else "The mask could not be read, so no runtime estimate is shown."
        )
    )
    too_large = n_voxels is None or (
        n_voxels > LOCAL_RUN_MAX_VOXELS
        or workload["estimated_seconds"] > LOCAL_RUN_MAX_SECONDS
    )
    if too_large:
        st.error(
            "This run is too large for a local session "
            f"(limit: {LOCAL_RUN_MAX_VOXELS} in-mask voxels or "
            f"{LOCAL_RUN_MAX_SECONDS / 60:.0f} estimated minutes). The cluster "
            "route is a dry-run planner only: its execution is disabled and it "
            "has never been exercised live, so it cannot take this run. Reduce "
            "the mask to an explicit exploratory mask, or do not run it."
        )

    disabled = (
        stale
        or not preview
        or not preview.get("valid")
        or too_large
        or bool(tools_missing and state["inference"] == "ptfce")
    )
    st.caption(ui_help.inline_guidance("side_effect.run_local_voxel_model"))
    if st.button(
        "Run locally",
        key=f"{state_prefix}run_btn",
        disabled=disabled,
        help=ui_help.resolve_tooltip("side_effect.run_local_voxel_model"),
    ):
        try:
            with st.spinner(
                "Running the custom voxel model locally — this session is "
                "blocked until it finishes."
            ):
                summary = execute_plan(plan)
        except (VoxelPipelineError, ValueError) as exc:
            st.error(f"Run failed: {exc}")
        else:
            st.success(f"Run written to {summary['run_dir']}")
            # Show the complete, valid JSON object (never a truncated string:
            # a truncated JSON string is not parseable and would render as a
            # broken document).  The bulky validation payload is left on disk.
            st.json(
                {key: value for key, value in summary.items() if key != "validation"}
            )
            st.caption(
                "Full validation payload: "
                f"`{summary['run_dir']}/validation.json`"
            )

def _render_preview(preview: Mapping[str, Any]) -> None:
    import streamlit as st

    st.markdown("#### Validated preview")
    if not preview.get("valid"):
        st.error("The model does not compile.")
        for error in preview.get("errors", []):
            st.markdown(f"- **{error.get('code')}** — {error.get('message')}")
        return

    st.markdown("**Cohort**")
    counts = preview["cohort_counts"]
    st.write(
        {
            "rows": counts.get("n_rows"),
            "subjects": counts.get("n_subjects"),
            "by_group": counts.get("by_group"),
            "by_session": counts.get("by_session"),
            "by_group_session": counts.get("by_group_session"),
            "subjects_by_group": counts.get("n_subjects_by_group"),
            "single_wave_subjects": counts.get("single_wave_subjects"),
            "excluded_records": counts.get("excluded_records"),
            "excluded_subjects": counts.get("excluded_subjects"),
        }
    )
    if counts.get("single_wave_subjects"):
        st.warning(
            "Single-wave subjects are retained: "
            f"{counts['single_wave_subjects']}"
        )
    if preview["exclusions"]:
        st.warning("Exclusions before the analysis:")
        st.dataframe(pd.DataFrame(preview["exclusions"]))

    st.markdown("**Design**")
    diagnostics = preview["diagnostics"]
    st.write(
        {
            "columns": preview["design_columns"],
            "shape": preview["design_shape"],
            "rank": diagnostics.get("rank"),
            "condition_number": diagnostics.get("condition_number"),
            "residual_df": diagnostics.get("residual_df"),
            "residual_df_rule": diagnostics.get("residual_df_rule"),
            "small_residual_df_threshold": diagnostics.get(
                "small_residual_df_threshold"
            ),
            "reference_levels": preview["reference_levels"],
            "random_effects": preview["random_effects"],
        }
    )
    if "small_residual_df" in preview.get("warning_codes", []):
        st.warning(
            "Small residual degrees of freedom: "
            f"{diagnostics.get('residual_df')} < "
            f"{diagnostics.get('small_residual_df_threshold')}"
        )
    for warning in preview.get("warnings", []):
        st.caption(f"{warning.get('code')}: {warning.get('message')}")

    st.markdown("**Contrasts**")
    for contrast in preview["contrasts"]:
        st.write(
            {
                "name": contrast["name"],
                "kind": contrast["kind"],
                "estimable": contrast["estimable"],
                "weights": contrast["weight_map"],
                "sign": contrast["interpretation"],
            }
        )

    st.markdown("**Statistic / inference**")
    st.write(preview["statistic"])
    st.write(preview["inference"])
    st.write(preview["response_construction"])

    st.markdown("**Identity**")
    st.write(
        {
            "output_dir": preview["output_dir"],
            "allowed_root": preview["allowed_root"],
            "mask_path": preview["mask_path"],
            "hashes": preview["hashes"],
            "plan_fingerprint": preview["plan_fingerprint"],
        }
    )
