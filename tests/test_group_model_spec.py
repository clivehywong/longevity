"""Focused tests for the pure group-model specification / compiler (Stage 1).

Everything here is tiny, synthetic and deterministic.  No real subject
identifiers, no real paths, no study data, no fitting, no NIfTI, no HPC.

The module under test is ``neuconn_app/utils/group_model_spec.py``.  It is a
compiler only: it builds an analysis table, a named design matrix, contrast
vectors, diagnostics and hashes.  Where a test needs a *number* it solves a
tiny least-squares problem with numpy inside the test; the production module
never fits anything.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_model_spec import (  # noqa: E402
    SCHEMA_VERSION,
    HIGH_CONDITION_NUMBER_WARN,
    SAFE_NAME_PATTERN,
    SMALL_RESIDUAL_DF_WARN,
    BaselineCovariate,
    CategoricalNuisance,
    CellWeight,
    ContinuousCovariate,
    GroupingFactor,
    Identifiers,
    InteractionTerm,
    ModelCompileError,
    ModelSpec,
    ModelSpecError,
    RandomIntercept,
    canonical_json,
    compile_model,
    compile_model_strict,
    covariate_contrast,
    custom_contrast,
    group_contrast,
    interaction_contrast,
    session_contrast,
    validate_safe_name,
)

PRE, POST = "ses-01", "ses-02"
SUBJECTS = [f"sub-{900 + n:03d}" for n in range(1, 13)]
# Deliberately non-collinear subject-level values (age is not a function of
# baseline), so that a default fixture never trips the rank diagnostics.
AGES = [60.0, 64.0, 69.0, 61.0, 66.0, 71.0, 62.0, 67.0, 70.0, 63.0, 68.0, 72.0]
BASELINES = [5.0, 8.0, 6.5, 9.0, 4.0, 7.5, 10.0, 4.5, 8.5, 6.0, 9.5, 5.5]


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


def identifiers() -> Identifiers:
    return Identifiers(
        subject="participant_id",
        session="session_id",
        map_id="map_id",
        session_pair=(PRE, POST),
    )


def grouping() -> GroupingFactor:
    return GroupingFactor(variable="group", levels=("Control", "Walking"), reference="Control")


def long_frame(
    n_per_group: int = 3,
    *,
    ages: list[float] | None = None,
    baselines: list[float] | None = None,
    extra: dict | None = None,
) -> pd.DataFrame:
    """Balanced long-format table: ``2 * n_per_group`` subjects x 2 sessions."""
    rows: list[dict] = []
    subjects = SUBJECTS[: 2 * n_per_group]
    for index, subject in enumerate(subjects):
        group = "Control" if index < n_per_group else "Walking"
        age = ages[index] if ages is not None else AGES[index]
        baseline = baselines[index] if baselines is not None else BASELINES[index]
        for session in (PRE, POST):
            row = {
                "participant_id": subject,
                "session_id": session,
                "map_id": f"{subject}_{session}_map",
                "group": group,
                "age": age,
                "baseline": baseline + (99.0 if session == POST else 0.0),
            }
            if extra:
                row.update(extra)
            rows.append(row)
    return pd.DataFrame(rows)


def session_spec(**overrides) -> ModelSpec:
    kwargs = dict(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        interactions=(InteractionTerm("group", "session_id"),),
        estimator="mixedlm",
        random_intercept=RandomIntercept("participant_id"),
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
            session_contrast(
                "post_minus_pre", variable="session_id", post=POST, pre=PRE
            ),
            interaction_contrast(
                "group_x_session",
                left="group",
                right="session_id",
                left_target="Walking",
                left_reference="Control",
                right_target=POST,
                right_reference=PRE,
            ),
        ),
    )
    kwargs.update(overrides)
    return ModelSpec(**kwargs)


def ancova_spec(**overrides) -> ModelSpec:
    kwargs = dict(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "baseline", "age"),
        baseline=BaselineCovariate("baseline", standardization="center"),
        continuous_covariates=(
            ContinuousCovariate(
                "age",
                standardization="center",
                temporal_scope="subject_mean",
                subject_constant=True,
            ),
        ),
        estimator="ancova",
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
        ),
    )
    kwargs.update(overrides)
    return ModelSpec(**kwargs)


# ---------------------------------------------------------------------------
# Schema, round-trip and hashing of the spec
# ---------------------------------------------------------------------------


def test_schema_version_is_declared_and_enforced() -> None:
    spec = session_spec()
    assert spec.schema_version == SCHEMA_VERSION
    with pytest.raises(ModelSpecError, match="schema_version"):
        session_spec(schema_version="group-model-spec/999")


def test_unknown_keys_are_rejected_at_every_level() -> None:
    payload = session_spec().to_dict()
    payload["surprise"] = 1
    with pytest.raises(ModelSpecError, match="unknown key"):
        ModelSpec.from_dict(payload)

    payload = session_spec().to_dict()
    payload["grouping"]["surprise"] = 1
    with pytest.raises(ModelSpecError, match="unknown key"):
        ModelSpec.from_dict(payload)

    payload = session_spec().to_dict()
    payload["identifiers"]["session_pair"] = [PRE]
    with pytest.raises(ModelSpecError):
        ModelSpec.from_dict(payload)


def test_missing_required_keys_are_rejected() -> None:
    payload = session_spec().to_dict()
    del payload["main_effects"]
    with pytest.raises(ModelSpecError, match="missing required key"):
        ModelSpec.from_dict(payload)


@pytest.mark.parametrize(
    "mutate, expected_path",
    [
        (lambda p: p["identifiers"].__setitem__("session_pair", "ab"), "identifiers.session_pair"),
        (lambda p: p["grouping"].__setitem__("levels", "ab"), "grouping.levels"),
        (lambda p: p.__setitem__("main_effects", "ab"), "spec.main_effects"),
        (lambda p: p.__setitem__("contrasts", "ab"), "spec.contrasts"),
        (lambda p: p.__setitem__("interactions", "ab"), "spec.interactions"),
        (lambda p: p.__setitem__("continuous_covariates", "ab"), "spec.continuous_covariates"),
        (lambda p: p.__setitem__("categorical_nuisances", "ab"), "spec.categorical_nuisances"),
    ],
)
def test_from_dict_rejects_strings_where_a_list_is_required(mutate, expected_path) -> None:
    """A two character string must never be coerced into a two element list."""
    payload = session_spec().to_dict()
    mutate(payload)
    with pytest.raises(ValueError) as excinfo:
        ModelSpec.from_dict(payload)
    message = str(excinfo.value)
    assert expected_path in message
    assert "must be a JSON array/list" in message


def test_from_dict_rejects_a_string_cell_level_list() -> None:
    payload = session_spec().to_dict()
    payload["contrasts"][0]["cells"][0]["levels"] = "ab"
    with pytest.raises(ValueError) as excinfo:
        ModelSpec.from_dict(payload)
    message = str(excinfo.value)
    assert "contrasts[0].cells[0].levels" in message
    assert "must be a JSON array/list" in message


def test_from_dict_rejects_a_string_pair_inside_a_cell() -> None:
    payload = session_spec().to_dict()
    payload["contrasts"][0]["cells"][0]["levels"][0] = "ab"
    with pytest.raises(ValueError) as excinfo:
        ModelSpec.from_dict(payload)
    assert "must be a two element [a, b] pair" in str(excinfo.value)


def test_from_dict_rejects_a_string_covariate_weight_list() -> None:
    payload = session_spec().to_dict()
    payload["contrasts"][0]["covariate_weights"] = "ab"
    with pytest.raises(ValueError) as excinfo:
        ModelSpec.from_dict(payload)
    message = str(excinfo.value)
    assert "covariate_weights" in message
    assert "must be a JSON array/list" in message


def test_from_dict_rejects_a_mapping_where_a_list_is_required() -> None:
    payload = session_spec().to_dict()
    payload["identifiers"]["session_pair"] = {"pre": PRE, "post": POST}
    with pytest.raises(ValueError, match="must be a JSON array/list"):
        ModelSpec.from_dict(payload)


def test_from_dict_rejects_a_wrong_length_pair() -> None:
    payload = session_spec().to_dict()
    payload["contrasts"][0]["cells"][0]["levels"][0] = [PRE]
    with pytest.raises(ValueError, match="two element"):
        ModelSpec.from_dict(payload)


def test_module_errors_are_value_errors() -> None:
    payload = session_spec().to_dict()
    payload["grouping"]["levels"] = "ab"
    with pytest.raises(ValueError):
        ModelSpec.from_dict(payload)
    assert issubclass(ModelSpecError, ValueError)


def test_spec_round_trip_is_stable() -> None:
    spec = session_spec()
    again = ModelSpec.from_dict(spec.to_dict())
    assert again == spec
    assert again.canonical_json() == spec.canonical_json()
    assert again.spec_hash == spec.spec_hash
    # a second round trip is a fixed point
    assert ModelSpec.from_dict(again.to_dict()) == spec


def test_spec_hash_ignores_dictionary_ordering() -> None:
    spec = session_spec()
    payload = spec.to_dict()
    reordered = {key: payload[key] for key in reversed(list(payload))}
    assert ModelSpec.from_dict(reordered).spec_hash == spec.spec_hash


def test_spec_hash_changes_with_the_model() -> None:
    base = session_spec()
    assert session_spec(inference="fdr").spec_hash != base.spec_hash
    assert session_spec(alpha=0.01).spec_hash != base.spec_hash


def test_unknown_variable_in_main_effects_is_rejected() -> None:
    with pytest.raises(ModelSpecError, match="unknown variable"):
        session_spec(main_effects=("group", "session_id", "not_declared"))


def test_duplicate_and_reserved_variable_names_are_rejected() -> None:
    with pytest.raises(ModelSpecError, match="declared twice"):
        session_spec(
            continuous_covariates=(ContinuousCovariate("age"), ContinuousCovariate("age"))
        )
    with pytest.raises(ModelSpecError, match="reserved"):
        session_spec(continuous_covariates=(ContinuousCovariate("intercept"),))
    with pytest.raises(ModelSpecError, match="reserved"):
        session_spec(continuous_covariates=(ContinuousCovariate("baseline_map_id"),))


def test_grouping_reference_must_be_a_declared_level() -> None:
    with pytest.raises(ModelSpecError, match="grouping.reference"):
        GroupingFactor(variable="group", levels=("Control", "Walking"), reference="Other")


def test_alpha_must_be_a_probability() -> None:
    with pytest.raises(ModelSpecError, match="alpha"):
        session_spec(alpha=1.5)


# ---------------------------------------------------------------------------
# Estimator / response / inference support matrix
# ---------------------------------------------------------------------------


def test_mixedlm_requires_a_random_subject_intercept() -> None:
    spec = session_spec(random_intercept=None)
    compiled = compile_model(spec, long_frame())
    assert "random_intercept_required" in compiled.error_codes


def test_random_intercept_is_rejected_where_meaningless() -> None:
    spec = ancova_spec(random_intercept=RandomIntercept("participant_id"))
    compiled = compile_model(spec, long_frame())
    assert "random_intercept_meaningless" in compiled.error_codes


def test_random_intercept_is_rejected_for_ols() -> None:
    spec = session_spec(estimator="ols", random_intercept=RandomIntercept("participant_id"))
    compiled = compile_model(spec, long_frame())
    assert "random_intercept_not_supported" in compiled.error_codes


def test_random_intercept_grouping_must_be_the_subject_identifier() -> None:
    spec = session_spec(random_intercept=RandomIntercept("group"))
    compiled = compile_model(spec, long_frame())
    assert "random_intercept_grouping_mismatch" in compiled.error_codes


def test_mixedlm_rejects_collapsed_response_units() -> None:
    spec = session_spec(response_unit="delta")
    compiled = compile_model(spec, long_frame())
    assert "unsupported_estimator_response" in compiled.error_codes


def test_ancova_requires_a_baseline_covariate() -> None:
    spec = ancova_spec(baseline=None, main_effects=("group", "age"))
    compiled = compile_model(spec, long_frame())
    assert "ancova_requires_baseline" in compiled.error_codes


def test_baseline_requires_the_delta_response_unit() -> None:
    spec = session_spec(
        baseline=BaselineCovariate("baseline"),
        main_effects=("group", "session_id", "baseline"),
    )
    compiled = compile_model(spec, long_frame())
    assert "baseline_requires_delta" in compiled.error_codes


def test_ptfce_is_rejected_for_plain_ols() -> None:
    """Plain OLS has no validated pTFCE input."""
    ols = session_spec(estimator="ols", random_intercept=None, inference="ptfce")
    compiled = compile_model(ols, long_frame())
    assert "unsupported_inference" in compiled.error_codes
    assert compiled.inference_plan["ptfce_compatible"] is False
    assert compiled.inference_plan["ptfce_path"] is None


def test_ptfce_is_accepted_for_ancova_with_the_t_to_z_path() -> None:
    """ANCOVA pTFCE consumes the voxelwise t converted to Z at df = N - rank."""
    compiled = compile_model(ancova_spec(inference="ptfce"), long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors

    plan = compiled.inference_plan
    assert plan["method"] == "ptfce"
    assert plan["ptfce_compatible"] is True
    assert plan["ptfce_path"] == "voxelwise_ancova_t_to_z"
    assert plan["execution_supported"] is False
    assert plan["stage"] == "compile-only"
    assert plan["failure_policy"] == "exclude_and_report"

    expected_df = compiled.n_rows - compiled.diagnostics["rank"]
    conversion = plan["statistic_conversion"]
    assert conversion["from"] == "t" and conversion["to"] == "z"
    assert conversion["df_rule"] == "N - rank(design)"
    assert conversion["df"] == expected_df
    assert compiled.residual_df_policy["residual_df"] == expected_df


def test_ptfce_is_allowed_for_mixedlm_and_the_validated_two_group_delta() -> None:
    mixed = compile_model(session_spec(inference="ptfce"), long_frame())
    assert mixed.is_valid
    assert (
        mixed.inference_plan["ptfce_path"]
        == "voxelwise_mixedlm_wald_ratio_df_corrected"
    )
    assert mixed.inference_plan["statistic"] == "wald_ratio_df_corrected"
    assert (
        mixed.inference_plan["retained_asymptotic_statistic"]
        == "wald_ratio_asymptotic"
    )
    assert mixed.inference_plan["requires_convergence_mask"] is True
    assert mixed.inference_plan["failure_policy"] == "exclude_and_report"
    assert mixed.inference_plan["execution_supported"] is False

    pooled = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        inference="ptfce",
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
        ),
    )
    compiled = compile_model(pooled, long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors
    assert compiled.inference_plan["ptfce_path"] == "validated_two_group_delta"
    assert compiled.inference_plan["statistic"] == "pooled_t"


def test_pooled_delta_t_is_a_pooled_independent_t_not_welch() -> None:
    """df = n1 + n2 - 2 with equal variances; never Welch / Welch-Satterthwaite."""
    frame = long_frame(n_per_group=3)
    spec = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors

    counts = compiled.cohort_counts["by_group"]
    n1, n2 = counts["Control"], counts["Walking"]
    assert (n1, n2) == (3, 3)

    policy = compiled.residual_df_policy
    assert policy["df_rule"] == "n1_plus_n2_minus_2"
    assert policy["formula"] == "n1 + n2 - 2"
    assert policy["equal_variances"] is True
    assert policy["residual_df"] == n1 + n2 - 2 == 4

    plan = compiled.inference_plan
    assert plan["statistic"] == "pooled_t"
    assert plan["equal_variances"] is True
    assert plan["statistic_conversion"]["df_rule"] == "n1 + n2 - 2"
    assert plan["statistic_conversion"]["df"] == 4

    blob = " ".join(
        [policy["notes"], " ".join(plan["notes"]), str(policy["df_rule"]), str(plan["statistic"])]
    ).lower()
    assert "not a welch test" in blob
    assert "welch_satterthwaite" not in blob.replace("not welch-satterthwaite", "")


def test_pooled_delta_t_df_follows_the_two_group_sizes() -> None:
    frame = long_frame(n_per_group=5)
    frame = frame[frame.participant_id != SUBJECTS[0]]  # drop one Control subject
    spec = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    counts = compiled.cohort_counts["by_group"]
    assert (counts["Control"], counts["Walking"]) == (4, 5)
    assert compiled.residual_df_policy["residual_df"] == 4 + 5 - 2


def test_pooled_delta_t_rejects_covariates_and_extra_terms() -> None:
    spec = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "age"),
        continuous_covariates=(ContinuousCovariate("age", temporal_scope="subject_mean"),),
        estimator="pooled_delta_t",
    )
    compiled = compile_model(spec, long_frame())
    assert "pooled_delta_t_unsupported_term" in compiled.error_codes


def test_compile_model_strict_raises_on_errors() -> None:
    spec = session_spec(random_intercept=None)
    with pytest.raises(ModelCompileError) as excinfo:
        compile_model_strict(spec, long_frame())
    assert "random_intercept_required" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Interaction: explicit column, exact signs, numerical proof
# ---------------------------------------------------------------------------


def test_interaction_column_is_an_explicit_product_not_a_sum() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors
    assert compiled.design_columns == (
        "intercept",
        "group[T.Walking]",
        "session_id[T.ses-02]",
        "group[T.Walking]:session_id[T.ses-02]",
    )
    table = compiled.design_table
    product = table["group[T.Walking]"] * table["session_id[T.ses-02]"]
    assert np.array_equal(table["group[T.Walking]:session_id[T.ses-02]"].to_numpy(), product.to_numpy())
    # a "Time + Group" mislabel would be the sum, which is different
    assert not np.array_equal(
        table["group[T.Walking]:session_id[T.ses-02]"].to_numpy(),
        (table["group[T.Walking]"] + table["session_id[T.ses-02]"]).to_numpy(),
    )


def test_interaction_contrast_recovers_the_true_interaction() -> None:
    """Known synthetic data: the interaction contrast tests the interaction."""
    frame = long_frame(n_per_group=4)
    compiled = compile_model(session_spec(), frame)
    assert compiled.is_valid, compiled.errors

    design = compiled.design_matrix
    group = design[:, compiled.design_columns.index("group[T.Walking]")]
    session = design[:, compiled.design_columns.index("session_id[T.ses-02]")]
    # cell means: 10 + 2*group + 3*session + 7*group*session
    y = 10.0 + 2.0 * group + 3.0 * session + 7.0 * group * session

    beta, *_ = np.linalg.lstsq(design, y, rcond=None)
    np.testing.assert_allclose(beta, [10.0, 2.0, 3.0, 7.0], atol=1e-10)

    interaction = compiled.contrast("group_x_session")
    assert interaction.weight_map == {"group[T.Walking]:session_id[T.ses-02]": 1.0}
    assert float(interaction.vector @ beta) == pytest.approx(7.0)

    # the marginal "Time + Group" sum is NOT the interaction
    marginal_session = np.mean(y[session == 1]) - np.mean(y[session == 0])
    marginal_group = np.mean(y[group == 1]) - np.mean(y[group == 0])
    assert marginal_session + marginal_group == pytest.approx(12.0)
    assert float(interaction.vector @ beta) != pytest.approx(marginal_session + marginal_group)

    # the interaction contrast is blind to a pure main-effects data set
    y_main = 10.0 + 2.0 * group + 3.0 * session
    beta_main, *_ = np.linalg.lstsq(design, y_main, rcond=None)
    assert float(interaction.vector @ beta_main) == pytest.approx(0.0)


def test_signs_are_exact_and_documented() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    group = compiled.contrast("walking_vs_control")
    session = compiled.contrast("post_minus_pre")
    assert group.weight_map == {"group[T.Walking]": 1.0}
    assert session.weight_map == {"session_id[T.ses-02]": 1.0}
    assert "group=Walking (+1)" in group.interpretation
    assert "group=Control (-1)" in group.interpretation
    assert "session_id=ses-02 (+1)" in session.interpretation
    assert "session_id=ses-01 (-1)" in session.interpretation
    assert "positive values mean the + cells are larger" in group.interpretation


def test_reference_levels_are_explicit() -> None:
    compiled = compile_model(session_spec(), long_frame())
    assert compiled.reference_levels["group"] == "Control"
    assert compiled.reference_levels["session_id"] == PRE


# ---------------------------------------------------------------------------
# Delta / baseline-adjusted ANCOVA
# ---------------------------------------------------------------------------


def test_delta_rejects_a_session_main_effect() -> None:
    spec = ancova_spec(main_effects=("group", "session_id", "baseline", "age"))
    compiled = compile_model(spec, long_frame())
    assert "session_term_in_collapsed_unit" in compiled.error_codes
    message = " ".join(d.message for d in compiled.errors)
    assert "session MixedLM" in message


def test_delta_rejects_a_group_session_interaction() -> None:
    spec = ancova_spec(
        main_effects=("group", "baseline", "age"),
        interactions=(InteractionTerm("group", "session_id"),),
    )
    compiled = compile_model(spec, long_frame())
    assert "session_interaction_in_collapsed_unit" in compiled.error_codes
    assert "session MixedLM" in " ".join(d.message for d in compiled.errors)


def test_delta_design_has_no_time_term() -> None:
    compiled = compile_model(ancova_spec(), long_frame())
    assert compiled.is_valid, compiled.errors
    assert compiled.design_columns == ("intercept", "group[T.Walking]", "baseline", "age")
    assert not any("ses-01" in name or "ses-02" in name for name in compiled.design_columns)
    assert set(compiled.analysis_table["session_id"]) == {"delta"}


def test_baseline_comes_from_the_pre_session_row_and_keeps_its_map_id() -> None:
    frame = long_frame(n_per_group=3)
    compiled = compile_model(ancova_spec(), frame)
    assert compiled.is_valid, compiled.errors

    table = compiled.analysis_table
    assert "baseline_map_id" in table.columns
    assert "map_id_pre" in table.columns and "map_id_post" in table.columns
    for _, row in table.iterrows():
        subject = row["participant_id"]
        assert row["baseline_map_id"] == f"{subject}_{PRE}_map"
        assert row["map_id_pre"] == f"{subject}_{PRE}_map"
        assert row["map_id_post"] == f"{subject}_{POST}_map"
        assert row["map_id"] == f"{subject}_{PRE}_map|{subject}_{POST}_map"
        # the baseline VALUE is the pre-session value; the post value is ignored
        assert row["baseline"] == pytest.approx(
            float(frame.loc[(frame.participant_id == subject) & (frame.session_id == PRE), "baseline"].iloc[0])
        )


def test_baseline_and_covariates_follow_the_declared_centering_policy() -> None:
    frame = long_frame(n_per_group=3)
    compiled = compile_model(ancova_spec(), frame)
    table = compiled.analysis_table
    design = compiled.design_table
    np.testing.assert_allclose(design["baseline"].to_numpy(), table["baseline"].to_numpy() - table["baseline"].mean())
    np.testing.assert_allclose(design["age"].to_numpy(), table["age"].to_numpy() - table["age"].mean())
    assert compiled.covariate_transforms["baseline"]["center"] == pytest.approx(
        float(table["baseline"].mean())
    )
    assert compiled.covariate_transforms["baseline"]["scale"] == 1.0


def test_zscore_policy_records_the_scale() -> None:
    spec = ancova_spec(baseline=BaselineCovariate("baseline", standardization="zscore"))
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    assert compiled.covariate_transforms["baseline"]["scale"] == pytest.approx(
        float(compiled.analysis_table["baseline"].std(ddof=1))
    )
    assert compiled.design_table["baseline"].std(ddof=1) == pytest.approx(1.0)


def test_adjusted_change_and_adjusted_post_share_the_group_coefficient() -> None:
    """``change ~ group + baseline + age`` and ``post ~ group + baseline + age``
    give the same adjusted group coefficient because the designs are identical
    and the responses differ by exactly the baseline column."""
    frame = long_frame(n_per_group=4)
    compiled = compile_model(ancova_spec(), frame)
    assert compiled.is_valid, compiled.errors

    table = compiled.analysis_table
    design = compiled.design_matrix
    group_index = compiled.design_columns.index("group[T.Walking]")

    baseline_raw = table["baseline"].to_numpy()
    age = table["age"].to_numpy()
    rng = np.random.default_rng(20261215)
    noise = rng.normal(0.0, 0.5, size=len(table))
    post = 3.0 + 1.5 * design[:, group_index] + 0.8 * baseline_raw - 0.05 * age + noise
    change = post - baseline_raw

    beta_change, *_ = np.linalg.lstsq(design, change, rcond=None)
    beta_post, *_ = np.linalg.lstsq(design, post, rcond=None)
    assert beta_change[group_index] == pytest.approx(beta_post[group_index], abs=1e-9)

    contrast = compiled.contrast("walking_vs_control")
    assert contrast.weight_map == {"group[T.Walking]": 1.0}
    assert float(contrast.vector @ beta_change) == pytest.approx(beta_change[group_index])


def test_group_baseline_interaction_is_representable() -> None:
    spec = ancova_spec(
        interactions=(InteractionTerm("group", "baseline"),),
    )
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    assert "group[T.Walking]:baseline" in compiled.design_columns
    design = compiled.design_table
    np.testing.assert_allclose(
        design["group[T.Walking]:baseline"].to_numpy(),
        (design["group[T.Walking]"] * design["baseline"]).to_numpy(),
    )


def test_continuous_by_continuous_interaction_is_rejected() -> None:
    spec = ancova_spec(interactions=(InteractionTerm("age", "baseline"),))
    compiled = compile_model(spec, long_frame())
    assert "unsupported_interaction" in compiled.error_codes


def test_missing_baseline_excludes_the_subject_with_a_reason() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == PRE), "baseline"
    ] = np.nan
    compiled = compile_model(ancova_spec(), frame)
    assert compiled.is_valid, compiled.errors
    excluded = {record.subject: record for record in compiled.exclusions}
    assert SUBJECTS[0] in excluded
    assert excluded[SUBJECTS[0]].reason == "missing_value"
    assert "baseline" in excluded[SUBJECTS[0]].detail
    assert SUBJECTS[0] not in set(compiled.analysis_table["participant_id"])
    # nothing was imputed: every retained design entry is finite, and the
    # excluded subject contributes no row at all
    assert np.isfinite(compiled.design_matrix).all()
    assert compiled.n_rows == len(SUBJECTS[:6]) - 1
    assert not compiled.analysis_table.isna().any().any()


def test_missing_session_excludes_the_subject_for_a_collapsed_unit() -> None:
    frame = long_frame(n_per_group=3)
    frame = frame.drop(
        index=frame.index[(frame.participant_id == SUBJECTS[1]) & (frame.session_id == POST)]
    )
    compiled = compile_model(ancova_spec(), frame)
    excluded = {record.subject: record for record in compiled.exclusions}
    assert excluded[SUBJECTS[1]].reason == "missing_session"
    assert SUBJECTS[1] not in set(compiled.analysis_table["participant_id"])


def test_ancova_records_the_t_to_z_degrees_of_freedom() -> None:
    compiled = compile_model(ancova_spec(), long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors
    policy = compiled.residual_df_policy
    assert policy["df_rule"] == "n_minus_rank"
    assert policy["residual_df"] == compiled.n_rows - compiled.diagnostics["rank"]
    conversion = compiled.inference_plan["statistic_conversion"]
    assert conversion["from"] == "t" and conversion["to"] == "z"
    assert conversion["df_rule"] == "N - rank(design)"
    assert conversion["df"] == policy["residual_df"]


# ---------------------------------------------------------------------------
# Identifiers, duplicates and unknown values
# ---------------------------------------------------------------------------


def test_duplicate_participant_session_rows_are_rejected() -> None:
    frame = long_frame(n_per_group=3)
    frame = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
    compiled = compile_model(session_spec(), frame)
    assert "duplicate_rows" in compiled.error_codes
    assert "duplicate_map_id" in compiled.error_codes


def test_unknown_session_label_is_rejected() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[0, "session_id"] = "ses-09"
    compiled = compile_model(session_spec(), frame)
    assert "unknown_session" in compiled.error_codes


def test_invalid_group_level_is_rejected() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[0, "group"] = "Swimming"
    compiled = compile_model(session_spec(), frame)
    assert "invalid_level" in compiled.error_codes
    assert "Swimming" in " ".join(d.message for d in compiled.errors)


def test_group_must_be_constant_within_subject() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST), "group"
    ] = "Walking"
    compiled = compile_model(session_spec(), frame)
    assert "group_not_constant_within_subject" in compiled.error_codes


def test_missing_identifier_is_rejected_not_imputed() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[0, "map_id"] = "   "
    compiled = compile_model(session_spec(), frame)
    assert "missing_identifier" in compiled.error_codes


def test_missing_model_column_is_reported() -> None:
    frame = long_frame(n_per_group=3).drop(columns=["group"])
    compiled = compile_model(session_spec(), frame)
    assert "missing_column" in compiled.error_codes
    assert compiled.design_columns == ()


# ---------------------------------------------------------------------------
# Missing values and covariate scopes
# ---------------------------------------------------------------------------


def test_missing_value_excludes_only_the_affected_row() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST), "age"
    ] = np.nan
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="session", standardization="center"),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert len(compiled.exclusions) == 1
    record = compiled.exclusions[0]
    assert record.subject == SUBJECTS[0] and record.sessions == (POST,)
    assert record.reason == "missing_value" and "age" in record.detail
    assert compiled.n_rows == len(frame) - 1
    # nothing was imputed
    assert np.isfinite(compiled.design_matrix).all()


def test_subject_constant_covariate_violation_is_an_error() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST), "age"
    ] = 99.0
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age", temporal_scope="subject_mean", subject_constant=True
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert "covariate_not_constant_within_subject" in compiled.error_codes


def test_session_scoped_covariate_is_rejected_for_a_collapsed_unit() -> None:
    spec = ancova_spec(
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="session"),
        ),
    )
    compiled = compile_model(spec, long_frame())
    assert "session_scope_in_collapsed_unit" in compiled.error_codes


def test_categorical_nuisance_must_be_constant_within_subject() -> None:
    frame = long_frame(n_per_group=3, extra={"site": "A"})
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST), "site"
    ] = "B"
    spec = session_spec(
        main_effects=("group", "session_id", "site"),
        categorical_nuisances=(CategoricalNuisance("site", reference="A", levels=("A", "B")),),
    )
    compiled = compile_model(spec, frame)
    assert "categorical_not_constant_within_subject" in compiled.error_codes


def test_categorical_nuisance_uses_treatment_coding_with_its_reference() -> None:
    frame = long_frame(n_per_group=3, extra={"site": "A"})
    # site is crossed with group, not nested in it
    frame.loc[frame.participant_id.isin([SUBJECTS[0], SUBJECTS[3]]), "site"] = "B"
    spec = session_spec(
        main_effects=("group", "session_id", "site"),
        categorical_nuisances=(CategoricalNuisance("site", reference="A", levels=("A", "B")),),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert "site[T.B]" in compiled.design_columns
    assert compiled.reference_levels["site"] == "A"


def test_unused_declared_covariate_is_a_warning_not_a_requirement() -> None:
    frame = long_frame(n_per_group=3).drop(columns=["age"])
    spec = session_spec(
        continuous_covariates=(ContinuousCovariate("age", temporal_scope="subject_mean"),),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert "unused_variable" in compiled.warning_codes


# ---------------------------------------------------------------------------
# Design diagnostics, estimability and cohort counts
# ---------------------------------------------------------------------------


def test_constant_covariate_is_an_error() -> None:
    frame = long_frame(n_per_group=3)
    frame["age"] = 42.0
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="subject_mean"),
        ),
    )
    compiled = compile_model(spec, frame)
    assert "constant_covariate" in compiled.error_codes


def test_collinear_covariate_gives_rank_deficiency_and_a_nonestimable_contrast() -> None:
    frame = long_frame(n_per_group=3)
    # 'age' is an exact copy of the group indicator -> collinear
    frame["age"] = (frame["group"] == "Walking").astype(float)
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="subject_mean", standardization="none"),
        ),
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
            covariate_contrast("age_effect", variable="age"),
        ),
    )
    compiled = compile_model(spec, frame)
    assert "duplicate_columns" in compiled.error_codes
    assert "rank_deficiency" in compiled.error_codes
    assert "nonestimable_contrast" in compiled.error_codes
    assert compiled.contrast("age_effect").estimable is False
    assert compiled.diagnostics["rank"] < compiled.diagnostics["n_columns"]
    assert set(compiled.diagnostics["collinear_columns"]) == {
        "group[T.Walking]",
        "age",
    }


def test_estimable_contrasts_are_flagged_estimable() -> None:
    compiled = compile_model(session_spec(), long_frame())
    assert compiled.is_valid, compiled.errors
    assert all(contrast.estimable for contrast in compiled.contrasts)
    assert compiled.diagnostics["rank"] == compiled.diagnostics["n_columns"]
    assert compiled.diagnostics["condition_number"] is not None


def test_empty_cell_is_an_error() -> None:
    frame = long_frame(n_per_group=3)
    frame = frame[frame["group"] == "Control"]
    compiled = compile_model(session_spec(), frame)
    assert "too_few_groups" in compiled.error_codes
    assert "empty_cell" in compiled.error_codes


def test_too_few_observations_is_an_error() -> None:
    frame = long_frame(n_per_group=1)
    compiled = compile_model(session_spec(), frame)
    assert "too_few_observations" in compiled.error_codes


def test_unbalanced_session_data_compiles_with_accurate_counts() -> None:
    frame = long_frame(n_per_group=3)
    frame = frame.drop(
        index=frame.index[(frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST)]
    )
    compiled = compile_model(session_spec(), frame)
    assert compiled.is_valid, compiled.errors
    assert compiled.cohort_counts["n_rows"] == len(frame)
    assert compiled.cohort_counts["by_group"] == {"Control": 5, "Walking": 6}
    assert compiled.cohort_counts["by_session"] == {PRE: 6, POST: 5}
    assert "unbalanced_design" in compiled.warning_codes
    assert compiled.n_rows == len(frame)


def test_balanced_counts_are_exact() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    assert compiled.cohort_counts["by_group_session"] == {
        "group=Control|session_id=ses-01": 3,
        "group=Control|session_id=ses-02": 3,
        "group=Walking|session_id=ses-01": 3,
        "group=Walking|session_id=ses-02": 3,
    }
    assert compiled.cohort_counts["n_subjects_by_group"] == {"Control": 3, "Walking": 3}


def test_random_effects_are_recorded_without_fitting() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    assert len(compiled.random_effects) == 1
    effect = compiled.random_effects[0]
    assert effect["kind"] == "subject_intercept"
    assert effect["grouping"] == "participant_id"
    assert effect["fit_deferred"] is True
    assert compiled.residual_df_policy["df_rule"] == "between_within_random_intercept"
    assert compiled.residual_df_policy["uses_residual_df"] is False


# ---------------------------------------------------------------------------
# Contrasts: zero-sum, custom weights and validation
# ---------------------------------------------------------------------------


def test_custom_contrast_must_be_zero_sum() -> None:
    spec = session_spec(
        contrasts=(
            custom_contrast(
                "bad",
                cells=(
                    CellWeight((("group", "Walking"),), 1.0),
                    CellWeight((("group", "Control"),), 0.0),
                ),
            ),
        ),
    )
    compiled = compile_model(spec, long_frame())
    assert "contrast_not_zero_sum" in compiled.error_codes


def test_custom_contrast_rejects_unknown_levels_and_variables() -> None:
    spec = session_spec(
        contrasts=(
            custom_contrast(
                "bad_level",
                cells=(
                    CellWeight((("group", "Swimming"),), 1.0),
                    CellWeight((("group", "Control"),), -1.0),
                ),
            ),
        ),
    )
    assert "contrast_invalid_level" in compile_model(spec, long_frame()).error_codes

    spec = session_spec(
        contrasts=(
            custom_contrast(
                "bad_variable",
                cells=(
                    CellWeight((("nope", "Walking"),), 1.0),
                    CellWeight((("nope", "Control"),), -1.0),
                ),
            ),
        ),
    )
    assert "contrast_variable_not_in_model" in compile_model(spec, long_frame()).error_codes


def test_custom_contrast_rejects_unknown_covariate_weights() -> None:
    spec = session_spec(
        contrasts=(custom_contrast("bad", cells=(), covariate_weights=(("age", 1.0),)),),
    )
    assert "contrast_unknown_covariate" in compile_model(spec, long_frame()).error_codes


def test_custom_contrast_rejects_duplicate_cells_and_empty_contrasts() -> None:
    cell = CellWeight((("group", "Walking"),), 1.0)
    spec = session_spec(
        contrasts=(
            custom_contrast(
                "dup", cells=(cell, cell, CellWeight((("group", "Control"),), -2.0))
            ),
        ),
    )
    assert "duplicate_cell" in compile_model(spec, long_frame()).error_codes

    spec = session_spec(contrasts=(custom_contrast("empty", cells=()),))
    assert "empty_contrast" in compile_model(spec, long_frame()).error_codes


def test_permuted_equivalent_cells_are_detected_as_duplicates() -> None:
    """Cell level order is semantically irrelevant, so a permuted spelling of
    the same cell must still raise ``duplicate_cell``."""
    first = CellWeight((("group", "Walking"), ("session_id", POST)), 1.0)
    permuted = CellWeight((("session_id", POST), ("group", "Walking")), -1.0)
    spec = session_spec(
        contrasts=(custom_contrast("permuted_dup", cells=(first, permuted)),),
    )
    compiled = compile_model(spec, long_frame())
    assert "duplicate_cell" in compiled.error_codes
    message = " ".join(d.message for d in compiled.errors if d.code == "duplicate_cell")
    assert "permuted_dup" in message

    # a genuinely different second cell is still accepted
    other = CellWeight((("group", "Control"), ("session_id", PRE)), -1.0)
    spec = session_spec(
        contrasts=(custom_contrast("distinct", cells=(first, other)),),
    )
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    assert compiled.contrast("distinct").estimable is True
    assert compiled.contrast("distinct").weight_map == {
        "group[T.Walking]": 1.0,
        "session_id[T.ses-02]": 1.0,
        "group[T.Walking]:session_id[T.ses-02]": 1.0,
    }


def test_covariate_weights_are_validated_as_relevant() -> None:
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="subject_mean"),
        ),
        contrasts=(covariate_contrast("age_effect", variable="age"),),
    )
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    assert compiled.contrast("age_effect").weight_map == {"age": 1.0}
    assert "age x +1" in compiled.contrast("age_effect").interpretation


def test_contrast_referencing_session_in_a_collapsed_unit_is_rejected() -> None:
    spec = ancova_spec(
        contrasts=(
            session_contrast("post_minus_pre", variable="session_id", post=POST, pre=PRE),
        ),
    )
    compiled = compile_model(spec, long_frame())
    assert "contrast_session_in_collapsed_unit" in compiled.error_codes


def test_contrast_matrix_stacks_the_vectors() -> None:
    compiled = compile_model(session_spec(), long_frame())
    matrix = compiled.contrast_matrix()
    assert matrix.shape == (len(compiled.contrasts), compiled.n_columns)
    np.testing.assert_allclose(matrix[0], compiled.contrasts[0].vector)


# ---------------------------------------------------------------------------
# Hashes and canonical serialization
# ---------------------------------------------------------------------------


def test_hashes_change_with_cohort_model_and_contrast() -> None:
    base = compile_model(session_spec(), long_frame(n_per_group=3))
    other_cohort = compile_model(session_spec(), long_frame(n_per_group=4))
    other_model = compile_model(session_spec(inference="fdr"), long_frame(n_per_group=3))
    other_contrast = compile_model(
        session_spec(
            contrasts=(
                group_contrast(
                    "walking_vs_control",
                    variable="group",
                    target="Walking",
                    reference="Control",
                ),
            )
        ),
        long_frame(n_per_group=3),
    )

    assert base.hashes["cohort_hash"] != other_cohort.hashes["cohort_hash"]
    assert base.hashes["spec_hash"] != other_model.hashes["spec_hash"]
    assert base.hashes["contrast_hash"] != other_contrast.hashes["contrast_hash"]
    assert len({base.hashes["model_hash"], other_cohort.hashes["model_hash"],
                other_model.hashes["model_hash"], other_contrast.hashes["model_hash"]}) == 4


def test_hashes_do_not_depend_on_row_or_column_ordering() -> None:
    frame = long_frame(n_per_group=3)
    shuffled = frame.iloc[::-1].reset_index(drop=True)
    shuffled = shuffled[list(reversed(list(shuffled.columns)))]
    base = compile_model(session_spec(), frame)
    other = compile_model(session_spec(), shuffled)
    assert base.hashes == other.hashes
    assert base.canonical_json() == other.canonical_json()


def test_canonical_json_is_deterministic_and_parseable() -> None:
    compiled = compile_model(session_spec(), long_frame())
    text = compiled.canonical_json()
    assert text == compiled.canonical_json()
    assert canonical_json({"b": 1.0, "a": 2.0}) == canonical_json({"a": 2.0, "b": 1.0})
    payload = compiled.to_dict()
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["design_columns"] == list(compiled.design_columns)
    assert len(payload["analysis_rows"]) == compiled.n_rows


def test_compiled_model_retains_every_required_variable() -> None:
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="subject_mean"),
        ),
    )
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    for column in ("participant_id", "session_id", "map_id", "group", "age"):
        assert column in compiled.analysis_table.columns
    assert len(compiled.analysis_table) == compiled.n_rows


# ---------------------------------------------------------------------------
# Response units, covariate scopes and module purity
# ---------------------------------------------------------------------------


def test_subject_mean_uses_both_sessions_and_only_them() -> None:
    frame = long_frame(n_per_group=3)
    spec = ModelSpec(
        response_unit="subject_mean",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="ols",
        contrasts=(
            group_contrast(
                "walking_vs_control", variable="group", target="Walking", reference="Control"
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    table = compiled.analysis_table
    assert set(table["session_id"]) == {"subject_mean"}
    assert table["map_id_pre"].tolist() == [f"{s}_{PRE}_map" for s in sorted(SUBJECTS[:6])]
    assert table["map_id_post"].tolist() == [f"{s}_{POST}_map" for s in sorted(SUBJECTS[:6])]
    assert compiled.design_columns == ("intercept", "group[T.Walking]")


def test_session_pair_order_defines_the_delta_direction() -> None:
    frame = long_frame(n_per_group=3)
    forward = compile_model(ancova_spec(), frame)
    reversed_identifiers = Identifiers(
        subject="participant_id",
        session="session_id",
        map_id="map_id",
        session_pair=(POST, PRE),
    )
    backward = compile_model(ancova_spec(identifiers=reversed_identifiers), frame)
    # the baseline is always read from the FIRST element of the ordered pair
    assert forward.analysis_table["baseline"].tolist() != backward.analysis_table["baseline"].tolist()
    assert forward.hashes["cohort_hash"] != backward.hashes["cohort_hash"]
    assert forward.reference_levels["session_id"] == PRE
    assert backward.reference_levels["session_id"] == POST


def _add_motion(frame: pd.DataFrame) -> pd.DataFrame:
    """Per-row motion with a subject-specific post-pre change."""
    frame = frame.copy()
    subjects = {name: index for index, name in enumerate(SUBJECTS)}
    values = []
    for _, row in frame.iterrows():
        index = subjects[row["participant_id"]]
        pre_value = 0.10 + 0.01 * index
        values.append(
            pre_value if row["session_id"] == PRE else pre_value + 0.02 * (index + 1)
        )
    frame["motion"] = values
    return frame


def test_subject_mean_covariate_averages_the_two_sessions() -> None:
    frame = _add_motion(long_frame(n_per_group=3))
    spec = session_spec(
        main_effects=("group", "session_id", "motion"),
        continuous_covariates=(
            ContinuousCovariate(
                "motion", temporal_scope="subject_mean", standardization="none"
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    table = compiled.analysis_table
    for subject, block in table.groupby("participant_id"):
        expected = frame.loc[frame.participant_id == subject, "motion"].mean()
        assert block["motion"].tolist() == pytest.approx([expected, expected])


def test_delta_scoped_covariate_is_post_minus_pre() -> None:
    frame = _add_motion(long_frame(n_per_group=3))
    spec = session_spec(
        main_effects=("group", "session_id", "motion"),
        continuous_covariates=(
            ContinuousCovariate("motion", temporal_scope="delta", standardization="none"),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    table = compiled.analysis_table
    for subject, block in table.groupby("participant_id"):
        values = frame.loc[frame.participant_id == subject, "motion"].tolist()
        expected = values[1] - values[0]
        assert block["motion"].tolist() == pytest.approx([expected, expected])


def test_random_intercept_needs_repeated_rows() -> None:
    frame = long_frame(n_per_group=3)
    frame = frame[frame["session_id"] == PRE]
    compiled = compile_model(session_spec(), frame)
    assert "random_intercept_unidentifiable" in compiled.error_codes


def test_module_imports_no_fitter_io_or_ui_dependency() -> None:
    source = (REPO_ROOT / "neuconn_app" / "utils" / "group_model_spec.py").read_text(
        encoding="utf-8"
    )
    for banned in (
        "import statsmodels",
        "import patsy",
        "import subprocess",
        "import streamlit",
        "import nibabel",
        "requests",
    ):
        assert banned not in source


def test_estimability_tolerance_is_validated() -> None:
    with pytest.raises(ModelSpecError, match="estimability_tol"):
        compile_model(session_spec(), long_frame(), estimability_tol=0.0)


# ---------------------------------------------------------------------------
# Stage 1 review fixes
# ---------------------------------------------------------------------------


def test_baseline_scalar_is_marked_as_a_cohort_precheck_only() -> None:
    compiled = compile_model(ancova_spec(), long_frame())
    assert compiled.is_valid, compiled.errors
    diagnostics = compiled.diagnostics
    assert diagnostics["baseline_variable"] == "baseline"
    assert diagnostics["baseline_scalar_is_cohort_precheck_only"] is True
    assert diagnostics["baseline_voxelwise_source"] == "baseline_map_id"
    assert diagnostics["baseline_rebuild_required"] is True
    assert diagnostics["baseline_standardization"] == "center"


def test_baseline_column_specs_identify_the_columns_a_voxelwise_engine_must_rebuild() -> None:
    spec = ancova_spec(interactions=(InteractionTerm("group", "baseline"),))
    compiled = compile_model(spec, long_frame())
    assert compiled.is_valid, compiled.errors
    specs = compiled.baseline_column_specs()
    names = [entry["name"] for entry in specs]
    assert names == ["baseline", "group[T.Walking]:baseline"]
    # every spec carries the structural information needed to rebuild it
    for entry in specs:
        assert entry["index"] == compiled.design_columns.index(entry["name"])
        assert "baseline" in entry["variables"]
    interaction = specs[1]
    assert interaction["kind"] == "interaction"
    component_kinds = {(c[0], c[1]) for c in interaction["components"]}
    assert component_kinds == {("treatment", "group"), ("continuous", "baseline")}


def test_baseline_map_id_is_the_pre_map_of_the_same_subject() -> None:
    compiled = compile_model(ancova_spec(), long_frame())
    table = compiled.analysis_table
    assert (table["baseline_map_id"] == table["map_id_pre"]).all()
    for subject, block in table.groupby("participant_id"):
        assert block["map_id_pre"].tolist() == [f"{subject}_{PRE}_map"]
        assert block["map_id_post"].tolist() == [f"{subject}_{POST}_map"]


def test_design_column_specs_are_serialized() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    payload = compiled.to_dict()
    assert len(payload["design_column_specs"]) == len(compiled.design_columns)
    assert payload["design_column_specs"][0]["name"] == "intercept"
    assert payload["design_column_specs"][0]["kind"] == "intercept"


# -- single-wave subjects and subject-level covariates ----------------------


def _drop_post_row(frame: pd.DataFrame, subject: str) -> pd.DataFrame:
    return frame[
        ~((frame.participant_id == subject) & (frame.session_id == POST))
    ].reset_index(drop=True)


def test_single_wave_subject_is_retained_and_reported_for_a_session_mixedlm() -> None:
    frame = _drop_post_row(long_frame(n_per_group=3), SUBJECTS[0])
    compiled = compile_model(session_spec(), frame)
    assert compiled.is_valid, compiled.errors
    assert compiled.exclusions == ()
    assert compiled.n_rows == len(frame)
    assert compiled.cohort_counts["single_wave_subjects"] == [SUBJECTS[0]]
    assert "missing_session_retained" in compiled.warning_codes


def test_single_wave_subject_keeps_its_subject_constant_covariate() -> None:
    frame = _drop_post_row(long_frame(n_per_group=3), SUBJECTS[0])
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age",
                temporal_scope="subject_mean",
                standardization="none",
                subject_constant=True,
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert compiled.exclusions == ()
    assert compiled.cohort_counts["single_wave_subjects"] == [SUBJECTS[0]]
    # the retained subject keeps its own age on its single row
    row = compiled.analysis_table.loc[
        compiled.analysis_table.participant_id == SUBJECTS[0]
    ]
    assert row["age"].tolist() == [AGES[0]]


def test_subject_constant_covariate_borrows_from_the_available_row() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[
        (frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST), "age"
    ] = np.nan
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age",
                temporal_scope="subject_mean",
                standardization="none",
                subject_constant=True,
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert compiled.exclusions == ()
    assert compiled.n_rows == len(frame)
    assert "covariate_from_available_session" in compiled.warning_codes
    rows = compiled.analysis_table.loc[
        compiled.analysis_table.participant_id == SUBJECTS[0]
    ]
    assert rows["age"].tolist() == [AGES[0], AGES[0]]


def test_subject_constant_covariate_blank_on_every_row_excludes_the_subject() -> None:
    frame = long_frame(n_per_group=3)
    frame.loc[frame.participant_id == SUBJECTS[0], "age"] = np.nan
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age",
                temporal_scope="subject_mean",
                standardization="none",
                subject_constant=True,
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    # an exclusion is a reported drop, not a compile error
    assert len(compiled.exclusions) == 1
    record = compiled.exclusions[0]
    assert record.subject == SUBJECTS[0]
    assert record.reason == "missing_value"
    assert "every available row" in record.detail
    assert SUBJECTS[0] not in set(compiled.analysis_table["participant_id"])


def test_non_constant_subject_mean_covariate_still_requires_both_sessions() -> None:
    frame = _drop_post_row(long_frame(n_per_group=3), SUBJECTS[0])
    frame = _add_motion(frame)
    spec = session_spec(
        main_effects=("group", "session_id", "motion"),
        continuous_covariates=(
            ContinuousCovariate(
                "motion", temporal_scope="subject_mean", standardization="none"
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert len(compiled.exclusions) == 1
    assert compiled.exclusions[0].subject == SUBJECTS[0]
    assert compiled.exclusions[0].reason == "missing_value"


def test_collapsed_units_still_require_both_sessions() -> None:
    frame = _drop_post_row(long_frame(n_per_group=3), SUBJECTS[0])
    compiled = compile_model(ancova_spec(), frame)
    assert len(compiled.exclusions) == 1
    record = compiled.exclusions[0]
    assert record.subject == SUBJECTS[0]
    assert record.reason == "missing_session"


# -- practical warnings ----------------------------------------------------


def test_high_condition_number_warns_without_becoming_an_error() -> None:
    huge = [1.0, 1.0e6, 2.0, 1.0e5, 3.0, 1.0e4]
    frame = long_frame(n_per_group=3, ages=huge)
    spec = session_spec(
        estimator="ols",
        random_intercept=None,
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age", temporal_scope="subject_mean", standardization="none"
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert compiled.is_valid, compiled.errors
    assert "high_condition_number" in compiled.warning_codes
    assert compiled.diagnostics["condition_number"] > HIGH_CONDITION_NUMBER_WARN
    assert compiled.diagnostics["high_condition_number_threshold"] == (
        HIGH_CONDITION_NUMBER_WARN
    )
    # the exact rank check is untouched
    assert compiled.diagnostics["rank"] == compiled.n_columns


def test_small_residual_df_warns_and_is_reported() -> None:
    spec = session_spec(estimator="ols", random_intercept=None)
    compiled = compile_model(spec, long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors
    assert compiled.diagnostics["residual_df"] == compiled.n_rows - compiled.diagnostics["rank"]
    assert compiled.diagnostics["residual_df_rule"] == "N - rank(design)"
    assert compiled.diagnostics["residual_df"] < SMALL_RESIDUAL_DF_WARN
    assert "small_residual_df" in compiled.warning_codes
    assert compiled.diagnostics["small_residual_df_threshold"] == SMALL_RESIDUAL_DF_WARN


def test_mixedlm_has_no_residual_df_and_no_small_df_warning() -> None:
    compiled = compile_model(session_spec(), long_frame(n_per_group=3))
    assert compiled.is_valid, compiled.errors
    assert compiled.diagnostics["residual_df"] is None
    assert "small_residual_df" not in compiled.warning_codes


def test_rank_deficiency_stays_an_error_even_with_the_practical_warnings() -> None:
    frame = long_frame(n_per_group=3, ages=[60.0, 60.0, 60.0, 61.0, 61.0, 61.0])
    spec = session_spec(
        estimator="ols",
        random_intercept=None,
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate("age", temporal_scope="subject_mean", standardization="none"),
        ),
    )
    compiled = compile_model(spec, frame)
    assert not compiled.is_valid
    assert "rank_deficiency" in compiled.error_codes


# -- statistical identity hashes ------------------------------------------


def test_statistical_hash_ignores_free_text_name_and_description() -> None:
    base = session_spec(name="A", description="one")
    renamed = session_spec(name="B", description="two")
    assert base.spec_hash != renamed.spec_hash
    assert base.statistical_hash == renamed.statistical_hash
    assert base.statistical_json() == renamed.statistical_json()


def test_statistical_hash_changes_with_the_statistics() -> None:
    base = session_spec(name="A")
    assert session_spec(name="A", inference="fdr").statistical_hash != base.statistical_hash
    assert session_spec(name="A", alpha=0.01).statistical_hash != base.statistical_hash


def test_model_hash_uses_the_statistical_spec_identity() -> None:
    frame = long_frame(n_per_group=3)
    base = compile_model(session_spec(name="A"), frame)
    renamed = compile_model(session_spec(name="B"), frame)
    assert base.hashes["spec_hash"] != renamed.hashes["spec_hash"]
    assert base.hashes["statistical_spec_hash"] == renamed.hashes["statistical_spec_hash"]
    assert base.hashes["model_hash"] == renamed.hashes["model_hash"]
    # the cohort / design / contrast components still separate different runs
    other = compile_model(session_spec(name="A"), long_frame(n_per_group=4))
    assert other.hashes["model_hash"] != base.hashes["model_hash"]


# -- formula cross-check ----------------------------------------------------


def test_compiled_session_design_matches_a_patsy_formula_design() -> None:
    """Independent cross-check of the in-module treatment coding.

    ``patsy`` is a ``statsmodels`` dependency and is imported *only here*: the
    production module deliberately does no formula parsing.
    """
    patsy = pytest.importorskip("patsy")

    frame = long_frame(n_per_group=3)
    spec = session_spec(
        main_effects=("group", "session_id", "age"),
        continuous_covariates=(
            ContinuousCovariate(
                "age", temporal_scope="subject_mean", standardization="none"
            ),
        ),
    )
    compiled = compile_model_strict(spec, frame)
    table = compiled.analysis_table

    formula = (
        "1"
        " + C(group, Treatment(reference='Control'))"
        " + C(session_id, Treatment(reference='ses-01'))"
        " + age"
        " + C(group, Treatment(reference='Control'))"
        ":C(session_id, Treatment(reference='ses-01'))"
    )
    reference = patsy.dmatrix(formula, table, return_type="dataframe")

    mapping = {
        "intercept": "Intercept",
        "group[T.Walking]": "C(group, Treatment(reference='Control'))[T.Walking]",
        "session_id[T.ses-02]": "C(session_id, Treatment(reference='ses-01'))[T.ses-02]",
        "age": "age",
        "group[T.Walking]:session_id[T.ses-02]": (
            "C(group, Treatment(reference='Control'))[T.Walking]"
            ":C(session_id, Treatment(reference='ses-01'))[T.ses-02]"
        ),
    }
    assert set(mapping) == set(compiled.design_columns)
    assert set(mapping.values()) == set(reference.columns)

    for index, column in enumerate(compiled.design_columns):
        np.testing.assert_allclose(
            compiled.design_matrix[:, index],
            reference[mapping[column]].to_numpy(dtype=float),
            rtol=0.0,
            atol=1e-12,
            err_msg=f"column {column!r} disagrees with the patsy reference",
        )


# ---------------------------------------------------------------------------
# Contrast names must be safe single path components
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../../escape",
        "../escape",
        "a/b",
        "a\\b",
        "/absolute",
        ".hidden",
        "..",
        ".",
        "",
        "with space",
        "name:with-colon",
        "naïve",
        "tab\tname",
        "new\nline",
    ],
)
def test_unsafe_contrast_names_are_rejected(name: str) -> None:
    with pytest.raises(ModelSpecError):
        group_contrast(name, variable="group", target="Walking", reference="Control")


@pytest.mark.parametrize(
    "name",
    [
        "walking_vs_control",
        "A",
        "0",
        "post-minus-pre",
        "group.x.session",
        "a_b-c.d",
        "C1_Walking_minus_Control",
    ],
)
def test_safe_contrast_names_are_accepted(name: str) -> None:
    contrast = group_contrast(
        name, variable="group", target="Walking", reference="Control"
    )
    assert contrast.name == name


def test_validate_safe_name_matches_the_documented_pattern() -> None:
    assert SAFE_NAME_PATTERN.pattern == r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
    assert validate_safe_name("walking_vs_control", "contrast.name") == (
        "walking_vs_control"
    )
    with pytest.raises(ModelSpecError, match="safe path component"):
        validate_safe_name("../escape", "contrast.name")
    with pytest.raises(ModelSpecError, match="non-empty string"):
        validate_safe_name("", "contrast.name")
    with pytest.raises(ModelSpecError, match="non-empty string"):
        validate_safe_name(None, "contrast.name")


def test_unsafe_contrast_name_is_rejected_through_from_dict() -> None:
    payload = session_spec().to_dict()
    payload["contrasts"][0]["name"] = "../../escape"
    with pytest.raises(ModelSpecError, match="safe path component"):
        ModelSpec.from_dict(payload)


def test_contrast_name_traversal_never_reaches_a_compiled_model() -> None:
    frame = long_frame(n_per_group=3)
    with pytest.raises(ModelSpecError):
        session_spec(
            contrasts=(
                group_contrast(
                    "../../escape",
                    variable="group",
                    target="Walking",
                    reference="Control",
                ),
            )
        )
    # the canonical fixtures keep compiling
    assert compile_model(session_spec(), frame).is_valid
