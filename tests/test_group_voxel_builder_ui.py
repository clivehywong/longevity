"""Focused tests for the structured custom-voxel builder (Stage 3).

The pure rule functions are unit-tested directly; the widget layer is exercised
once through Streamlit's ``AppTest`` so the control wiring itself is proven.
Synthetic only: no real subject identifiers, no real paths, no study data, no
external tool and no analysis run.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_model_spec import (  # noqa: E402
    ModelSpecError,
    validate_safe_name,
)
from neuconn_app.utils.group_ptfce_adapter import PTFCEConfig  # noqa: E402
from neuconn_app.utils.group_voxel_builder_ui import (  # noqa: E402
    BUILDER_ESTIMATORS,
    LOCAL_RUN_MAX_SECONDS,
    LOCAL_RUN_MAX_VOXELS,
    MAP_FAMILIES,
    PTFCE_OPTIONAL_TOOL_KEYS,
    PTFCE_REQUIRED_TOOL_KEYS,
    SEED_TOKEN_FORMAT,
    default_allowed_root,
    mask_voxel_count,
    missing_ptfce_tool_keys,
    ptfce_config_from_app_config,
    ptfce_tool_display,
    allowed_covariate_scopes,
    build_plan,
    build_spec,
    contrast_from_state,
    default_covariate_declaration,
    default_state,
    discover_map_manifest,
    parse_seed_map_name,
    validate_state,
)
from neuconn_app.utils.group_voxel_pipeline import (  # noqa: E402
    MAP_PATH_COLUMN,
    VoxelPipelineError,
    plan_fingerprint,
    preview_plan,
)

PRE, POST = "ses-01", "ses-02"
SUBJECTS = [f"sub-{900 + n:03d}" for n in range(1, 9)]
GROUPS = ["Control"] * 4 + ["Walking"] * 4


def manifest_frame() -> pd.DataFrame:
    rows = []
    for subject, group in zip(SUBJECTS, GROUPS):
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    MAP_PATH_COLUMN: f"/synthetic/{subject}_{session}.nii.gz",
                    "group": group,
                    "age": 60.0 + SUBJECTS.index(subject),
                    "sex": "F" if SUBJECTS.index(subject) % 2 == 0 else "M",
                }
            )
    return pd.DataFrame(rows)


def participants_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "participant_id": SUBJECTS,
            "group": GROUPS,
            "age": [60.0 + index for index in range(len(SUBJECTS))],
            "sex": ["F", "M"] * 4,
        }
    )


def mixed_state(**kwargs) -> dict:
    state = default_state()
    state.update(
        {
            "response_unit": "session",
            "estimator": "mixedlm",
            "random_intercept": True,
            # Every MixedLM run is gated; the gate itself (default OFF, refusal
            # without an explicit acknowledgement) is tested in
            # tests/test_group_voxel_stage4.py.  These tests exercise the
            # estimator, so the acknowledgement is supplied here.
            "research_acknowledged": True,
            "main_effects": ["group", "session_id"],
            "contrasts": [
                {
                    "name": "walking_vs_control",
                    "kind": "group",
                    "variable": "group",
                    "target": "Walking",
                    "reference": "Control",
                },
                {
                    "name": "post_vs_pre",
                    "kind": "session",
                    "variable": "session_id",
                    "post": POST,
                    "pre": PRE,
                },
            ],
        }
    )
    state.update(kwargs)
    return state


def _non_collinear_baseline(frame: pd.DataFrame) -> list[float]:
    """A per-row baseline that is NOT collinear with the age covariate."""
    return [
        10.0 + (SUBJECTS.index(row["participant_id"]) ** 2) * 0.5
        + (0.0 if row["session_id"] == PRE else 0.25)
        for _, row in frame.iterrows()
    ]


def ancova_state(**kwargs) -> dict:
    state = default_state()
    state.update(
        {
            "response_unit": "delta",
            "estimator": "ancova",
            "main_effects": ["group", "baseline"],
            "baseline": {"name": "baseline", "standardization": "center"},
            "contrasts": [
                {
                    "name": "walking_vs_control",
                    "kind": "group",
                    "variable": "group",
                    "target": "Walking",
                    "reference": "Control",
                }
            ],
        }
    )
    state.update(kwargs)
    return state


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------


def test_default_state_is_valid_and_offers_only_supported_estimators() -> None:
    assert validate_state(default_state()) == []
    assert set(BUILDER_ESTIMATORS) == {"mixedlm", "ancova", "pooled_delta_t"}
    assert set(MAP_FAMILIES) == {"alff", "reho", "seed"}


def test_default_state_builds_the_expected_spec() -> None:
    spec = build_spec(default_state())
    assert spec.response_unit == "delta"
    assert spec.estimator == "pooled_delta_t"
    assert spec.identifiers.session_pair == (PRE, POST)
    assert spec.grouping.reference == "Control"
    assert [c.name for c in spec.contrasts] == ["walking_vs_control"]


# ---------------------------------------------------------------------------
# Invalid combinations are rejected BEFORE a run
# ---------------------------------------------------------------------------


def test_mixedlm_requires_session_response_and_a_random_intercept() -> None:
    problems = validate_state(mixed_state(response_unit="delta"))
    assert any("response_unit='session'" in p for p in problems)

    problems = validate_state(mixed_state(random_intercept=False))
    assert any("random subject intercept" in p for p in problems)


def test_random_intercept_is_rejected_for_non_mixedlm_estimators() -> None:
    problems = validate_state(default_state() | {"random_intercept": True})
    assert any("random subject intercept is meaningless" in p for p in problems)


def test_ancova_requires_delta_and_a_baseline() -> None:
    problems = validate_state(ancova_state(response_unit="session"))
    assert any("response_unit='delta'" in p for p in problems)

    problems = validate_state(ancova_state(baseline=None))
    assert any("baseline covariate" in p for p in problems)


def test_baseline_must_be_a_main_effect() -> None:
    problems = validate_state(ancova_state(main_effects=["group"]))
    assert any("must also be listed in the fixed main effects" in p for p in problems)


def test_no_session_term_after_a_collapsed_response() -> None:
    state = default_state()
    state["main_effects"] = ["group", "session_id"]
    problems = validate_state(state)
    assert any("already collapses the session pair" in p for p in problems)


def test_no_group_by_time_interaction_after_delta() -> None:
    state = ancova_state()
    state["interactions"] = [{"left": "group", "right": "session_id"}]
    problems = validate_state(state)
    assert any("session/time variable" in p for p in problems)


def test_pooled_delta_rejects_covariates_and_more_than_two_groups() -> None:
    state = default_state()
    state["group_levels"] = ["A", "B", "C"]
    assert any("exactly two grouping levels" in p for p in validate_state(state))

    state = default_state()
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": True}
    ]
    assert any("does not support covariates" in p for p in validate_state(state))

    state = default_state()
    state["main_effects"] = ["group", "age"]
    assert any("only the grouping main effect" in p for p in validate_state(state))


def test_inference_must_be_supported_by_the_estimator() -> None:
    problems = validate_state(mixed_state(inference="fdr"))
    assert problems == []
    # every offered estimator supports all three inference methods
    for estimator in BUILDER_ESTIMATORS:
        for inference in ("none", "fdr", "ptfce"):
            state = default_state()
            state["estimator"] = estimator
            state["inference"] = inference
            if estimator == "mixedlm":
                state = mixed_state(inference=inference)
            if estimator == "ancova":
                state = ancova_state(inference=inference)
            assert not any(
                "is not supported for estimator" in problem
                for problem in validate_state(state)
            ), (estimator, inference)


def test_at_least_one_contrast_with_a_safe_name_is_required() -> None:
    state = default_state()
    state["contrasts"] = []
    assert any("at least one named contrast" in p for p in validate_state(state))

    state = default_state()
    state["contrasts"] = [
        {"name": "../escape", "kind": "group", "variable": "group",
         "target": "Walking", "reference": "Control"}
    ]
    assert any("safe path component" in p for p in validate_state(state))

    state = default_state()
    state["contrasts"] = [
        {"name": "dup", "kind": "group", "variable": "group",
         "target": "Walking", "reference": "Control"},
        {"name": "dup", "kind": "group", "variable": "group",
         "target": "Walking", "reference": "Control"},
    ]
    assert any("declared twice" in p for p in validate_state(state))


def test_unsupported_contrast_kind_is_rejected() -> None:
    state = default_state()
    state["contrasts"] = [{"name": "c", "kind": "formula"}]
    assert any("unsupported kind" in p for p in validate_state(state))


def test_ptfce_direction_must_be_one_sided() -> None:
    state = default_state()
    state["ptfce_directions"] = ["two-sided"]
    assert any("must be 'positive' or 'negative'" in p for p in validate_state(state))


def test_structural_spec_errors_surface_as_problems() -> None:
    state = default_state()
    state["session_pair"] = ["ses-01"]
    assert validate_state(state)
    with pytest.raises(ModelSpecError):
        build_spec(state)


# ---------------------------------------------------------------------------
# Contrast direction is exact
# ---------------------------------------------------------------------------


def test_group_contrast_direction_is_target_minus_reference() -> None:
    contrast = contrast_from_state(
        {"name": "c", "kind": "group", "variable": "group",
         "target": "Walking", "reference": "Control"}
    )
    weights = {tuple(cell.levels[0]): cell.weight for cell in contrast.cells}
    assert weights[("group", "Walking")] == 1.0
    assert weights[("group", "Control")] == -1.0


def test_session_contrast_direction_is_post_minus_pre() -> None:
    contrast = contrast_from_state(
        {"name": "s", "kind": "session", "variable": "session_id",
         "post": POST, "pre": PRE}
    )
    weights = {tuple(cell.levels[0]): cell.weight for cell in contrast.cells}
    assert weights[("session_id", POST)] == 1.0
    assert weights[("session_id", PRE)] == -1.0


def test_reversing_the_direction_flips_every_weight() -> None:
    forward = contrast_from_state(
        {"name": "c", "kind": "group", "variable": "group",
         "target": "Walking", "reference": "Control"}
    )
    backward = contrast_from_state(
        {"name": "c", "kind": "group", "variable": "group",
         "target": "Control", "reference": "Walking"}
    )
    forward_weights = [cell.weight for cell in forward.cells]
    backward_weights = [cell.weight for cell in backward.cells]
    assert sorted(forward_weights) == sorted(-w for w in backward_weights)


def test_contrast_names_stay_safe_path_components() -> None:
    for name in ("walking_vs_control", "post_vs_pre", "a.b-c_1"):
        validate_safe_name(name, "contrast.name")
    for bad in ("../escape", "a/b", ".hidden", "with space"):
        with pytest.raises(ValueError):
            validate_safe_name(bad, "contrast.name")


# ---------------------------------------------------------------------------
# Covariate join, plan and preview gating
# ---------------------------------------------------------------------------


def test_plan_joins_the_full_participant_metadata() -> None:
    plan = build_plan(
        mixed_state(),
        manifest=manifest_frame().drop(columns=["age", "sex"]),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    assert "age" in plan.analysis_table.columns
    assert "sex" in plan.analysis_table.columns
    assert len(plan.analysis_table) == len(manifest_frame())


def test_plan_requires_a_tool_configuration_for_ptfce() -> None:
    with pytest.raises(VoxelPipelineError, match="external tool configuration"):
        build_plan(
            default_state() | {"inference": "ptfce"},
            manifest=manifest_frame(),
            participants=participants_frame(),
            mask_path="/synthetic/mask.nii.gz",
            output_dir="/synthetic/derivatives/run",
            allowed_root="/synthetic/derivatives",
        )
    plan = build_plan(
        default_state() | {"inference": "ptfce"},
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
        ptfce_config=PTFCEConfig(),
    )
    assert plan.inference == "ptfce"


def test_plan_fingerprint_gates_a_stale_preview() -> None:
    base = build_plan(
        default_state(),
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(base)
    assert preview["plan_fingerprint"] == plan_fingerprint(base)

    changed = build_plan(
        default_state() | {"alpha": 0.01},
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    # the stored preview no longer matches the current configuration
    assert preview["plan_fingerprint"] != plan_fingerprint(changed)


def test_preview_reports_output_path_and_hashes() -> None:
    plan = build_plan(
        default_state(),
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["output_dir"] == "/synthetic/derivatives/run"
    assert preview["allowed_root"] == "/synthetic/derivatives"
    assert preview["hashes"]["model_hash"]
    assert preview["hashes"]["cohort_hash"]
    assert preview["design_columns"][0] == "intercept"


def test_mixedlm_preview_reports_random_effects_and_the_df_corrected_statistic() -> None:
    plan = build_plan(
        mixed_state(),
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True
    assert preview["random_effects"]
    assert preview["statistic"]["statistic"] == "wald_ratio_df_corrected"
    assert (
        preview["statistic"]["retained_asymptotic_statistic"]
        == "wald_ratio_asymptotic"
    )
    assert preview["statistic"]["statistic_scope"].startswith("downstream")
    assert preview["residual_df_policy"]["uses_residual_df"] is False


def test_missing_covariate_is_reported_not_imputed() -> None:
    state = mixed_state()
    state["main_effects"] = ["group", "session_id", "age"]
    state["continuous_covariates"] = [
        default_covariate_declaration("age", state["response_unit"], state["estimator"])
    ]
    participants = participants_frame()
    participants.loc[participants["participant_id"] == SUBJECTS[0], "age"] = None
    plan = build_plan(
        state,
        manifest=manifest_frame().drop(columns=["age"]),
        participants=participants,
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True
    assert any(
        record["subject"] == SUBJECTS[0] for record in preview["exclusions"]
    )


# ---------------------------------------------------------------------------
# Covariate temporal scope / constancy
# ---------------------------------------------------------------------------


def test_default_covariate_declaration_is_subject_level() -> None:
    for response in ("session", "delta", "subject_mean"):
        declaration = default_covariate_declaration("age", response, "ancova")
        assert declaration["temporal_scope"] == "subject_mean"
        assert declaration["subject_constant"] is True
        assert declaration["standardization"] == "center"


def test_allowed_scopes_exclude_session_for_a_collapsed_unit() -> None:
    assert allowed_covariate_scopes("delta") == ("subject_mean", "delta")
    assert allowed_covariate_scopes("subject_mean") == ("subject_mean", "delta")
    assert allowed_covariate_scopes("session") == (
        "subject_mean",
        "delta",
        "session",
    )


def test_session_scope_is_rejected_on_a_collapsed_unit() -> None:
    state = default_state()  # delta / pooled_delta_t
    state["main_effects"] = ["group", "age"]
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": False}
    ]
    # the pooled path rejects covariates anyway; use a collapsed OLS-free combo
    state["estimator"] = "ancova"
    state["baseline"] = {"name": "baseline", "standardization": "center"}
    state["main_effects"] = ["group", "baseline", "age"]
    problems = validate_state(state)
    assert any(
        "collapses the session pair" in problem and "age" in problem
        for problem in problems
    ), problems


def test_subject_constant_requires_subject_mean_scope() -> None:
    state = mixed_state()
    state["main_effects"] = ["group", "session_id", "age"]
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": True}
    ]
    problems = validate_state(state)
    assert any(
        "declared subject_constant" in problem and "subject_mean" in problem
        for problem in problems
    ), problems


def test_unsupported_covariate_scope_is_rejected() -> None:
    state = mixed_state()
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "weekly",
         "subject_constant": False}
    ]
    problems = validate_state(state)
    assert any("unsupported temporal_scope" in problem for problem in problems), problems


def test_categorical_session_scope_is_rejected_on_a_collapsed_unit() -> None:
    state = default_state()
    state["estimator"] = "ancova"
    state["baseline"] = {"name": "baseline", "standardization": "center"}
    state["main_effects"] = ["group", "baseline", "sex"]
    state["categorical_nuisances"] = [
        {"name": "sex", "reference": "F", "levels": [], "temporal_scope": "session"}
    ]
    problems = validate_state(state)
    assert any(
        "categorical nuisance" in problem and "collapses the session pair" in problem
        for problem in problems
    ), problems


def test_ancova_with_age_compiles_end_to_end_through_the_builder() -> None:
    """Regression: the old hardcoded session scope broke every collapsed model."""
    frame = manifest_frame()
    frame["baseline"] = _non_collinear_baseline(frame)
    state = ancova_state()
    state["main_effects"] = ["group", "baseline", "age"]
    state["continuous_covariates"] = [
        default_covariate_declaration("age", state["response_unit"], state["estimator"])
    ]
    assert validate_state(state) == []

    plan = build_plan(
        state,
        manifest=frame,
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True, preview.get("errors")
    assert preview["estimator"] if "estimator" in preview else True
    assert "age" in " ".join(preview["design_columns"])
    assert preview["cohort_counts"]["n_subjects"] == len(SUBJECTS)
    # the baseline covariate is a design column too
    assert any(name.startswith("baseline") for name in preview["design_columns"])


def test_ancova_with_a_session_scoped_covariate_does_not_compile() -> None:
    """The same model with the old hardcoded scope must NOT compile."""
    frame = manifest_frame()
    frame["baseline"] = _non_collinear_baseline(frame)
    state = ancova_state()
    state["main_effects"] = ["group", "baseline", "age"]
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": True}
    ]
    plan = build_plan(
        state,
        manifest=frame,
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is False
    assert "session_scope_in_collapsed_unit" in preview["errors"][0]["message"]


def test_mixedlm_permits_a_genuinely_session_varying_covariate() -> None:
    """A session MixedLM may carry a per-row covariate that really varies."""
    frame = manifest_frame()
    # age genuinely changes between the two sessions of the same subject
    frame["age"] = [
        60.0 + SUBJECTS.index(row["participant_id"]) + (0.0 if row["session_id"] == PRE else 5.0)
        for _, row in frame.iterrows()
    ]
    state = mixed_state()
    state["main_effects"] = ["group", "session_id", "age"]
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": False}
    ]
    assert validate_state(state) == []

    plan = build_plan(
        state,
        manifest=frame.drop(columns=["age"]).assign(age=frame["age"]),
        participants=None,
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True, preview.get("errors")
    assert preview["statistic"]["statistic"] == "wald_ratio_df_corrected"
    # the per-row covariate produced a design column that actually varies
    assert "age" in " ".join(preview["design_columns"])
    assert preview["cohort_counts"]["n_subjects"] == len(SUBJECTS)


def test_mixedlm_rejects_a_session_covariate_declared_constant() -> None:
    frame = manifest_frame()
    frame["age"] = [
        60.0 + SUBJECTS.index(row["participant_id"]) + (0.0 if row["session_id"] == PRE else 5.0)
        for _, row in frame.iterrows()
    ]
    state = mixed_state()
    state["main_effects"] = ["group", "session_id", "age"]
    state["continuous_covariates"] = [
        {"name": "age", "standardization": "center", "temporal_scope": "session",
         "subject_constant": True}
    ]
    # the builder refuses the combination before any compile
    assert any(
        "declared subject_constant" in problem
        for problem in validate_state(state)
    )
    plan = build_plan(
        state,
        manifest=frame,
        participants=None,
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is False
    assert "covariate_not_constant_within_subject" in preview["errors"][0]["message"]


def test_mixedlm_subject_level_covariate_uses_subject_mean() -> None:
    state = mixed_state()
    state["main_effects"] = ["group", "session_id", "age"]
    state["continuous_covariates"] = [
        default_covariate_declaration("age", state["response_unit"], state["estimator"])
    ]
    assert validate_state(state) == []
    plan = build_plan(
        state,
        manifest=manifest_frame(),
        participants=participants_frame(),
        mask_path="/synthetic/mask.nii.gz",
        output_dir="/synthetic/derivatives/run",
        allowed_root="/synthetic/derivatives",
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True, preview.get("errors")
    assert "age" in " ".join(preview["design_columns"])


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discovery_rejects_an_unknown_family(tmp_path: Path) -> None:
    with pytest.raises(VoxelPipelineError, match="unknown map family"):
        discover_map_manifest(tmp_path, "fc", "dti")


def test_discovery_returns_an_empty_manifest_when_nothing_matches(
    tmp_path: Path,
) -> None:
    frame = discover_map_manifest(tmp_path, "fc", "seed")
    assert frame.empty
    assert list(frame.columns) == [
        "participant_id",
        "session_id",
        "map_id",
        MAP_PATH_COLUMN,
    ]


def test_seed_discovery_finds_existing_zmaps(tmp_path: Path) -> None:
    base = tmp_path / "derivatives" / "connectivity" / "fc"
    target = (
        base
        / "sub-901"
        / "ses-01"
        / "seed"
        / "atlas-X_parcel-Y"
        / "sub-901_ses-01_seed-atlas-X_parcel-Y_measure-pearson_seed-to-voxel_zmap.nii.gz"
    )
    target.parent.mkdir(parents=True)
    target.write_bytes(b"")
    other = (
        base
        / "sub-902"
        / "ses-01"
        / "seed"
        / "atlas-X_parcel-Z"
        / "sub-902_ses-01_seed-atlas-X_parcel-Z_measure-spearman_seed-to-voxel_zmap.nii.gz"
    )
    other.parent.mkdir(parents=True)
    other.write_bytes(b"")

    everything = discover_map_manifest(tmp_path, "fc", "seed")
    assert len(everything) == 2

    filtered = discover_map_manifest(
        tmp_path, "fc", "seed", seed="atlas-X_parcel-Y", measure="pearson"
    )
    assert len(filtered) == 1
    assert filtered.iloc[0]["participant_id"] == "sub-901"


def test_seed_token_is_matched_exactly_not_as_a_substring(tmp_path: Path) -> None:
    base = tmp_path / "derivatives" / "connectivity" / "fc"
    for subject, token in (("sub-901", "atlas-X_parcel-Y"),
                           ("sub-902", "atlas-X_parcel-YZ")):
        target = (
            base
            / subject
            / "ses-01"
            / "seed"
            / token
            / f"{subject}_ses-01_seed-{token}_measure-pearson_seed-to-voxel_zmap.nii.gz"
        )
        target.parent.mkdir(parents=True)
        target.write_bytes(b"")

    # the shorter token must NOT select the longer one
    short = discover_map_manifest(tmp_path, "fc", "seed", seed="atlas-X_parcel-Y")
    assert len(short) == 1
    assert short.iloc[0]["participant_id"] == "sub-901"

    long = discover_map_manifest(tmp_path, "fc", "seed", seed="atlas-X_parcel-YZ")
    assert len(long) == 1
    assert long.iloc[0]["participant_id"] == "sub-902"


def test_measure_token_is_matched_exactly(tmp_path: Path) -> None:
    base = tmp_path / "derivatives" / "connectivity" / "fc"
    for subject, measure in (("sub-901", "pearson"), ("sub-902", "pearson_x")):
        token = "atlas-X_parcel-Y"
        target = (
            base / subject / "ses-01" / "seed" / token
            / f"{subject}_ses-01_seed-{token}_measure-{measure}_seed-to-voxel_zmap.nii.gz"
        )
        target.parent.mkdir(parents=True)
        target.write_bytes(b"")
    selected = discover_map_manifest(tmp_path, "fc", "seed", measure="pearson")
    assert len(selected) == 1
    assert selected.iloc[0]["participant_id"] == "sub-901"


def test_a_file_outside_the_documented_grammar_is_never_selected(
    tmp_path: Path,
) -> None:
    base = tmp_path / "derivatives" / "connectivity" / "fc"
    odd = (
        base / "sub-901" / "ses-01" / "seed" / "atlas-X_parcel-Y"
        / "sub-901_ses-01_seed-to-voxel_zmap.nii.gz"
    )
    odd.parent.mkdir(parents=True)
    odd.write_bytes(b"")
    assert discover_map_manifest(tmp_path, "fc", "seed").empty


def test_parse_seed_map_name_reads_the_full_token() -> None:
    seed, measure = parse_seed_map_name(
        "sub-901_ses-01_seed-atlas-4S256Parcels_parcel-LH_SomMot_15"
        "_measure-amplitude_envelope_correlation_seed-to-voxel_zmap.nii.gz"
    )
    assert seed == "atlas-4S256Parcels_parcel-LH_SomMot_15"
    assert measure == "amplitude_envelope_correlation"
    assert parse_seed_map_name("unrelated.nii.gz") == (None, None)
    assert "atlas-" in SEED_TOKEN_FORMAT and "parcel-" in SEED_TOKEN_FORMAT


# ---------------------------------------------------------------------------
# Widget layer (Streamlit AppTest)
# ---------------------------------------------------------------------------


def _render_app(
    tmp_path: Path,
    *,
    manifest: pd.DataFrame | None = None,
    participants: pd.DataFrame | None = None,
):
    """Run the builder widget layer against a synthetic project."""
    from streamlit.testing.v1 import AppTest

    frame = manifest_frame() if manifest is None else manifest
    manifest_path = tmp_path / "manifest.tsv"
    frame.to_csv(manifest_path, sep="\t", index=False)
    bids = tmp_path / "bids"
    bids.mkdir(exist_ok=True)
    meta = participants_frame() if participants is None else participants
    meta.to_csv(bids / "participants.tsv", sep="\t", index=False)
    mask_path = tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    import nibabel as _nib
    import numpy as _np

    _nib.save(
        _nib.Nifti1Image(_np.ones((4, 4, 4), dtype=_np.float32), _np.eye(4)),
        str(mask_path),
    )

    def script(repo_root: str, manifest_path: str, project_root: str) -> None:
        import sys as _sys

        _sys.path.insert(0, repo_root)
        import pandas as _pd
        import streamlit as st

        import neuconn_app.utils.group_voxel_builder_ui as builder

        def _fake_discovery(*_args, **_kwargs):
            return _pd.read_csv(manifest_path, sep="\t")

        builder.discover_map_manifest = _fake_discovery
        builder.render_custom_voxel_builder({}, project_root)

    at = AppTest.from_function(
        script,
        kwargs={
            "repo_root": str(REPO_ROOT),
            "manifest_path": str(manifest_path),
            "project_root": str(tmp_path),
        },
    )
    at.run(timeout=60)
    return at


def test_widget_layer_renders_the_structured_controls(tmp_path: Path) -> None:
    at = _render_app(tmp_path)
    assert not at.exception, at.exception
    labels = {widget.label for widget in at.selectbox}
    assert "Response unit" in labels
    assert "Estimator" in labels
    assert "Inference" in labels
    assert "Map family" in labels
    text_labels = {widget.label for widget in at.text_input}
    assert "Group variable" in text_labels
    assert (
        "Allowed derivatives root (path-mistake guard, not an authorization "
        "boundary)" in text_labels
    )
    assert "Brain mask (dilated MNI mask)" in text_labels
    # the run button exists and is disabled until a preview was validated
    run_buttons = [b for b in at.button if b.label == "Run locally"]
    assert run_buttons
    assert run_buttons[0].disabled is True
    preview_buttons = [b for b in at.button if b.label == "Validate and preview"]
    assert preview_buttons


def test_widget_layer_gates_the_run_button_on_a_fresh_preview(tmp_path: Path) -> None:
    at = _render_app(tmp_path)
    assert not at.exception, at.exception

    preview_button = next(b for b in at.button if b.label == "Validate and preview")
    preview_button.click().run(timeout=60)
    assert not at.exception, at.exception

    run_button = next(b for b in at.button if b.label == "Run locally")
    assert run_button.disabled is False

    # changing a control after the validated preview must disable the run again
    alpha = next(w for w in at.number_input if w.label == "Alpha")
    alpha.set_value(0.01).run(timeout=60)
    assert not at.exception, at.exception
    run_button = next(b for b in at.button if b.label == "Run locally")
    assert run_button.disabled is True


def test_builder_never_enables_run_for_a_model_that_does_not_compile(
    tmp_path: Path,
) -> None:
    """A structural rule can pass while compilation still fails."""
    broken = manifest_frame().drop(columns=["group"])
    broken_meta = participants_frame().drop(columns=["group"])
    at = _render_app(tmp_path, manifest=broken, participants=broken_meta)
    assert not at.exception, at.exception
    # the group column is gone, so the model cannot compile
    assert not [b for b in at.button if b.label == "Run locally"]
    assert not [b for b in at.button if b.label == "Validate and preview"]
    errors = [e.value for e in at.error]
    assert errors
    assert any("does not compile" in str(value) for value in errors)


def test_builder_never_passes_truncated_json_to_st_json() -> None:
    """A truncated JSON string is not parseable and would render broken."""
    import ast

    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_builder_ui.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "json"):
            continue
        for arg in node.args:
            text = ast.unparse(arg)
            if "json.dumps" in text and "[" in text:
                offenders.append(text)
    assert offenders == [], offenders


# ---------------------------------------------------------------------------
# Configuration-driven external tools
# ---------------------------------------------------------------------------


def test_required_ptfce_tool_keys_come_from_the_application_config() -> None:
    assert PTFCE_REQUIRED_TOOL_KEYS == ("ptfce_rscript", "ptfce_smoothest")
    assert PTFCE_OPTIONAL_TOOL_KEYS == ("ptfce_r_library",)
    assert missing_ptfce_tool_keys({}) == [
        "ptfce_rscript",
        "ptfce_smoothest",
    ]
    assert missing_ptfce_tool_keys({"external_tools": {}}) == [
        "ptfce_rscript",
        "ptfce_smoothest",
    ]
    configured = {
        "external_tools": {
            "ptfce_rscript": "Rscript",
            "ptfce_smoothest": "smoothest",
            "ptfce_r_library": "/opt/Rlibs",
        }
    }
    assert missing_ptfce_tool_keys(configured) == []


def test_ptfce_config_is_built_only_from_the_application_config() -> None:
    configured = {
        "external_tools": {
            "ptfce_rscript": "Rscript",
            "ptfce_smoothest": "smoothest",
            "ptfce_r_library": "/opt/Rlibs",
        }
    }
    config = ptfce_config_from_app_config(configured, alpha=0.01)
    assert config is not None
    assert config.rscript == "Rscript"
    assert config.smoothest == "smoothest"
    assert config.r_library == "/opt/Rlibs"
    assert config.alpha == 0.01
    # the R script is never configurable: it is the repo-shipped generic script
    assert config.r_script.endswith("script/run_ptfce_map.R")
    assert ptfce_config_from_app_config({}, alpha=0.05) is None


def test_ptfce_tool_display_is_read_only_and_marks_missing_keys() -> None:
    display = ptfce_tool_display({})
    assert display["ptfce_rscript"] == "(not configured)"
    assert display["ptfce_smoothest"] == "(not configured)"
    assert display["ptfce_r_library"] == "(not configured)"
    assert display["r_script"].endswith("script/run_ptfce_map.R")


def test_default_allowed_root_prefers_the_project_derivatives_config() -> None:
    assert default_allowed_root(
        {"paths": {"derivatives_dir": "/proj/derivatives"}}, "/proj"
    ) == "/proj/derivatives"
    # an unexpanded template falls back to the project root
    assert default_allowed_root(
        {"paths": {"derivatives_dir": "${project_root}/derivatives"}}, "/proj"
    ) == str(Path("/proj") / "derivatives")
    assert default_allowed_root({}, "/proj") == str(Path("/proj") / "derivatives")


def test_local_run_limits_are_explicit() -> None:
    assert LOCAL_RUN_MAX_VOXELS == 50_000
    assert LOCAL_RUN_MAX_SECONDS == 900.0


def test_mask_voxel_count_reads_the_mask(tmp_path: Path) -> None:
    import nibabel as nib
    import numpy as np

    mask = tmp_path / "mask.nii.gz"
    data = np.zeros((4, 4, 4), dtype=np.float32)
    data[0, 0, 0] = 1.0
    data[1, 1, 1] = 1.0
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(mask))
    assert mask_voxel_count(mask) == 2
    assert mask_voxel_count(tmp_path / "missing.nii.gz") is None


# ---------------------------------------------------------------------------
# cwd independence of the default pTFCE R script
# ---------------------------------------------------------------------------


def test_default_r_script_is_absolute_from_any_cwd(tmp_path: Path) -> None:
    from neuconn_app.utils.group_ptfce_adapter import PTFCEConfig

    reference = PTFCEConfig().resolved().r_script
    assert Path(reference).is_absolute()
    assert Path(reference) == REPO_ROOT / "script" / "run_ptfce_map.R"
    assert Path(reference).is_file()

    previous = Path.cwd()
    try:
        for target in (REPO_ROOT / "neuconn_app", tmp_path):
            os.chdir(target)
            assert PTFCEConfig().resolved().r_script == reference
            # a relative override also resolves against the repository root
            relative = PTFCEConfig(r_script="script/run_ptfce_map.R").resolved()
            assert relative.r_script == reference
    finally:
        os.chdir(previous)


# ---------------------------------------------------------------------------
# Widget layer: tools, disabled run and high-risk captions
# ---------------------------------------------------------------------------


def _render_with_config(tmp_path: Path, config: dict):
    from streamlit.testing.v1 import AppTest

    frame = manifest_frame()
    manifest_path = tmp_path / "manifest.tsv"
    frame.to_csv(manifest_path, sep="\t", index=False)
    bids = tmp_path / "bids"
    bids.mkdir(exist_ok=True)
    participants_frame().to_csv(bids / "participants.tsv", sep="\t", index=False)
    import nibabel as _nib
    import numpy as _np

    mask_path = tmp_path / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    _nib.save(
        _nib.Nifti1Image(_np.ones((4, 4, 4), dtype=_np.float32), _np.eye(4)),
        str(mask_path),
    )

    def script(repo_root: str, manifest_path: str, project_root: str, cfg: dict) -> None:
        import sys as _sys

        _sys.path.insert(0, repo_root)
        import pandas as _pd

        import neuconn_app.utils.group_voxel_builder_ui as builder

        def _fake_discovery(*_args, **_kwargs):
            return _pd.read_csv(manifest_path, sep="\t")

        builder.discover_map_manifest = _fake_discovery
        builder.render_custom_voxel_builder(cfg, project_root)

    at = AppTest.from_function(
        script,
        kwargs={
            "repo_root": str(REPO_ROOT),
            "manifest_path": str(manifest_path),
            "project_root": str(tmp_path),
            "cfg": config,
        },
    )
    at.run(timeout=60)
    return at


def test_missing_tool_configuration_disables_the_run(tmp_path: Path) -> None:
    at = _render_with_config(tmp_path, {})
    assert not at.exception, at.exception
    inference = next(w for w in at.selectbox if w.label == "Inference")
    inference.set_value("ptfce").run(timeout=60)
    assert not at.exception, at.exception
    # no run button at all while the tools are unconfigured
    assert not [b for b in at.button if b.label == "Run locally"]
    errors = [str(e.value) for e in at.error]
    assert any("external_tools" in value or "ptfce_rscript" in value for value in errors)
    assert any("administrator" in value.lower() for value in errors)


def test_builder_offers_no_free_text_tool_inputs(tmp_path: Path) -> None:
    at = _render_with_config(tmp_path, {})
    assert not at.exception, at.exception
    inference = next(w for w in at.selectbox if w.label == "Inference")
    inference.set_value("ptfce").run(timeout=60)
    assert not at.exception, at.exception
    labels = {w.label for w in at.text_input}
    assert "Rscript executable" not in labels
    assert "R library directory (optional)" not in labels
    assert "FSL smoothest executable" not in labels


def test_high_risk_captions_precede_their_controls(tmp_path: Path) -> None:
    """The consequence / recovery caption must exist before each high-risk
    control, including when the control is rendered disabled."""
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_builder_ui.py"
    ).read_text(encoding="utf-8")
    for key, control in (
        ("destructive.replace_existing_run", 'key=f"{state_prefix}overwrite"'),
        ("side_effect.run_local_voxel_model", 'key=f"{state_prefix}run_btn"'),
    ):
        caption = f'st.caption(ui_help.inline_guidance("{key}"))'
        assert caption in source, key
        assert source.index(caption) < source.index(control), key


def test_allowed_root_wording_does_not_claim_authorization(tmp_path: Path) -> None:
    at = _render_with_config(tmp_path, {})
    assert not at.exception, at.exception
    labels = {w.label for w in at.text_input}
    assert any("not an authorization boundary" in label for label in labels)
    captions = " ".join(str(c.value) for c in at.caption)
    assert "not an authorization boundary" in captions
    assert "does not decide who may write" in captions
    # the control is read-only
    allowed = next(
        w for w in at.text_input if "Allowed derivatives root" in w.label
    )
    assert allowed.disabled is True


def test_run_locally_is_synchronous_and_says_so(tmp_path: Path) -> None:
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_builder_ui.py"
    ).read_text(encoding="utf-8")
    assert "st.spinner(" in source
    assert "synchronous" in source
    assert "cannot be cancelled" in source
    assert "does not " in source and "background" in source
    # no background runner was introduced
    assert "st.empty()" not in source


# ---------------------------------------------------------------------------
# The cluster route is a dry-run planner only; real use is never authorised
# ---------------------------------------------------------------------------


def test_builder_source_no_longer_offers_a_live_hpc_route() -> None:
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "group_voxel_builder_ui.py"
    ).read_text(encoding="utf-8")
    assert "must use the HPC route" not in source
    assert "Use the HPC route" not in source
    assert "dry-run planner only" in source
    assert "execution is disabled" in source
    assert "never been exercised live" in source
    assert "prohibited regardless of estimator" in source
    assert "does not authorise real use" in source


def test_builder_page_states_the_route_is_a_dry_run_planner(tmp_path: Path) -> None:
    at = _render_with_config(tmp_path, {})
    assert not at.exception, at.exception
    warnings = " ".join(str(item.value) for item in at.warning)
    assert "dry-run planner only" in warnings
    assert "execution is disabled" in warnings
    assert "never been exercised live" in warnings
    assert "prohibited regardless of estimator" in warnings


def test_mixedlm_acknowledgement_does_not_authorise_real_use(tmp_path: Path) -> None:
    at = _render_with_config(tmp_path, {})
    assert not at.exception, at.exception
    estimator = next(w for w in at.selectbox if w.label == "Estimator")
    estimator.set_value("mixedlm").run(timeout=60)
    assert not at.exception, at.exception
    captions = " ".join(str(item.value) for item in at.caption)
    assert "does not authorise real use" in captions
    assert "prohibited regardless of estimator" in captions
    assert "dry-run planner" in captions


def test_local_run_guidance_no_longer_points_at_a_live_hpc_route() -> None:
    from neuconn_app.utils import ui_help

    recovery = ui_help.resolve_recovery("side_effect.run_local_voxel_model")
    assert "Use the HPC route" not in recovery
    assert "dry-run planner only" in recovery
    assert "execution is disabled" in recovery


# ---------------------------------------------------------------------------
# A3 registration of the two helpers and the two high-risk controls
# ---------------------------------------------------------------------------


def _registry(name: str) -> dict:
    import json

    path = REPO_ROOT / "neuconn_app" / "config" / "ui_help" / name
    return json.loads(path.read_text(encoding="utf-8"))


def test_both_helpers_are_registered_as_a3_shared_helpers() -> None:
    document = _registry("page_registry.json")
    entries = document["shared_helpers"]
    helpers = {entry["source_path"]: entry for entry in entries}
    for source in (
        "neuconn_app/utils/group_voxel_builder_ui.py",
        "neuconn_app/utils/group_custom_run_results.py",
    ):
        assert source in helpers, source
        assert helpers[source]["documentation_key"] == "page.shared_helper"
        assert helpers[source]["review"].strip()
        assert helpers[source]["imported_by"]
    # the registry count must describe the registry itself, not a frozen literal:
    # another lane may add a reviewed helper without breaking this test
    assert isinstance(entries, list) and entries
    assert document["counts"]["shared_helpers"] == len(entries)


def test_both_high_risk_controls_are_registered_individually() -> None:
    document = _registry("high_risk_actions.json")
    by_source: dict[str, list[dict]] = {}
    for action in document["actions"]:
        by_source.setdefault(action["anchor"]["source"], []).append(action)

    builder_actions = by_source.get(
        "neuconn_app/utils/group_voxel_builder_ui.py", []
    )
    by_label = {action["anchor"]["label"]: action for action in builder_actions}

    replace = by_label[
        "Replace an existing run (only this module's own artifacts are removed)"
    ]
    assert replace["risk_families"] == ["destructive"]
    assert replace["canonical_help_key"] == "destructive.replace_existing_run"

    run = by_label["Run locally"]
    assert run["risk_families"] == ["external_side_effect"]
    assert run["canonical_help_key"] == "side_effect.run_local_voxel_model"

    # exactly these two, no blanket registration
    assert len(builder_actions) == 2


def test_every_builder_control_carries_an_exact_canonical_help_key() -> None:
    import sys as _sys

    _sys.path.insert(0, str(REPO_ROOT / "script"))
    _sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
    import ui_help_registry as registry
    from utils import ui_help

    controls = registry.discover_controls(REPO_ROOT)
    mine = [
        control
        for control in controls
        if control.source
        in (
            "neuconn_app/utils/group_voxel_builder_ui.py",
            "neuconn_app/utils/group_custom_run_results.py",
        )
    ]
    assert mine
    for control in mine:
        assert control.attached_canonical_key is not None, control.anchor()
        assert ui_help.has(control.attached_canonical_key), control.anchor()
