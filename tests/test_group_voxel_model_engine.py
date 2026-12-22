"""Focused tests for the pure voxelwise execution engines (Stage 2).

Everything is tiny, synthetic and deterministic.  No real subject
identifiers, no real paths, no study data, no NIfTI, no subprocess.

The module under test is ``neuconn_app/utils/group_voxel_model_engine.py``.
Where a number is checked it is checked against an independent reference
(``scipy.stats`` or a ``statsmodels`` formula fit), never against the engine
itself.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import group_voxel_model_engine as engine  # noqa: E402
from neuconn_app.utils.group_voxel_model_engine import (  # noqa: E402
    ENGINE_VERSION,
    BaselineColumn,
    ContrastSpec,
    MixedLMPolicy,
    VoxelEngineError,
    fit_ancova_voxelwise,
    fit_mixedlm_voxelwise,
    fit_ols_voxelwise,
    fit_pooled_delta_t_voxelwise,
    pooled_delta_t,
    standardize,
    t_to_z,
)

sm = pytest.importorskip("statsmodels.api")
smf = pytest.importorskip("statsmodels.formula.api")
pd = pytest.importorskip("pandas")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _ols_design(n: int, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    a = rng.normal(size=n)
    b = rng.normal(size=n)
    design = np.column_stack([np.ones(n), a, b])
    return design, np.column_stack([a, b])


def _group_cells(target: str, reference: str, variable: str = "group"):
    return (
        (((variable, target),), 1.0),
        (((variable, reference),), -1.0),
    )


# ---------------------------------------------------------------------------
# t -> Z
# ---------------------------------------------------------------------------


def test_t_to_z_matches_the_independent_formula() -> None:
    rng = np.random.default_rng(1)
    t = rng.normal(0.0, 5.0, size=500)
    df = 43
    reference = np.sign(t) * stats.norm.isf(stats.t.sf(np.abs(t), df))
    np.testing.assert_allclose(t_to_z(t, df), reference, rtol=1e-8, atol=1e-8)


def test_t_to_z_is_stable_at_extreme_t() -> None:
    t = np.array([1e6, -1e6, 0.0, np.inf, -np.inf])
    z = t_to_z(t, 43)
    assert np.all(np.isfinite(z))
    assert z[0] > 30.0 and z[1] < -30.0
    assert z[2] == 0.0
    assert z[3] > 30.0 and z[4] < -30.0


def test_t_to_z_never_zero_substitutes_a_nan() -> None:
    z = t_to_z(np.array([np.nan, 1.0]), 10)
    assert np.isnan(z[0])
    assert np.isfinite(z[1])


def test_t_to_z_is_not_a_bare_normal_approximation() -> None:
    # a bare normal approximation would give norm.isf(norm.sf(2.0)) == 2.0
    assert t_to_z(np.array([2.0]), 5)[0] < 2.0


def test_standardize_policies() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0])
    none_out, center, scale = standardize(values, "none")
    np.testing.assert_allclose(none_out, values)
    assert (center, scale) == (0.0, 1.0)
    centered, center, scale = standardize(values, "center")
    assert center == pytest.approx(2.5) and scale == 1.0
    np.testing.assert_allclose(centered, values - 2.5)
    zscored, center, scale = standardize(values, "zscore")
    assert scale == pytest.approx(np.std(values, ddof=1))
    np.testing.assert_allclose(zscored, (values - 2.5) / scale)


def test_standardize_rejects_a_zero_scale() -> None:
    with pytest.raises(VoxelEngineError):
        standardize(np.array([2.0, 2.0, 2.0]), "zscore")


# ---------------------------------------------------------------------------
# OLS
# ---------------------------------------------------------------------------


def test_ols_effect_se_t_and_df_match_statsmodels() -> None:
    design, _ = _ols_design(14, seed=3)
    rng = np.random.default_rng(4)
    y = design @ np.array([1.0, 0.5, -0.3]) + rng.normal(scale=0.4, size=14)
    contrast = ContrastSpec("a_effect", np.array([0.0, 1.0, 0.0]))
    result = fit_ols_voxelwise(design, y[:, None], [contrast])

    reference = sm.OLS(y, design).fit()
    got = result.contrasts[0]
    assert result.valid_mask.tolist() == [True]
    assert got.effect[0] == pytest.approx(reference.params[1], rel=1e-10)
    assert got.se[0] == pytest.approx(reference.bse[1], rel=1e-10)
    assert got.statistic[0] == pytest.approx(reference.tvalues[1], rel=1e-10)
    assert int(result.df_per_voxel[0]) == int(reference.df_resid)
    assert int(result.rank_per_voxel[0]) == 3
    assert got.statistic_name == "ols_t"
    assert got.z[0] == pytest.approx(
        float(t_to_z(np.array([reference.tvalues[1]]), reference.df_resid)[0])
    )


def test_ols_masks_a_constant_response_voxel() -> None:
    design, _ = _ols_design(12, seed=5)
    y = np.column_stack([design @ np.array([1.0, 0.2, 0.1]), np.full(12, 3.0)])
    result = fit_ols_voxelwise(design, y, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))])
    assert result.valid_mask.tolist() == [True, False]
    assert result.failure_reasons["constant_response"].tolist() == [False, True]
    assert np.isnan(result.contrasts[0].statistic[1])
    assert result.failure_counts()["constant_response"] == 1


def test_ols_masks_a_nonfinite_response_voxel() -> None:
    design, _ = _ols_design(12, seed=6)
    y = design @ np.array([1.0, 0.2, 0.1])
    y[3] = np.nan
    result = fit_ols_voxelwise(
        design, y[:, None], [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert not result.valid_mask[0]
    assert result.failure_reasons["nonfinite_response"][0]


def test_ols_masks_a_rank_deficient_design() -> None:
    rng = np.random.default_rng(7)
    a = rng.normal(size=12)
    design = np.column_stack([np.ones(12), a, a])  # duplicated column
    y = rng.normal(size=12)
    result = fit_ols_voxelwise(design, y[:, None], [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))])
    assert not result.valid_mask[0]
    assert result.failure_reasons["rank_deficient"][0]


def test_ols_masks_a_voxel_with_insufficient_df() -> None:
    design = np.column_stack([np.ones(3), np.array([0.0, 1.0, 2.0])])
    y = np.array([1.0, 2.0, 3.5])
    result = fit_ols_voxelwise(design, y[:, None], [ContrastSpec("a", np.array([0.0, 1.0]))])
    # df = 3 - 2 = 1 is still allowed; drop a row to make it 0
    assert result.valid_mask[0]
    design0 = design[:2]
    result0 = fit_ols_voxelwise(
        design0, y[:2, None], [ContrastSpec("a", np.array([0.0, 1.0]))]
    )
    assert not result0.valid_mask[0]
    assert result0.failure_reasons["insufficient_df"][0]


def test_ols_supports_an_arbitrary_number_of_named_contrasts() -> None:
    design, _ = _ols_design(20, seed=8)
    rng = np.random.default_rng(9)
    y = design @ np.array([1.0, 0.5, -0.3]) + rng.normal(scale=0.4, size=20)
    contrasts = [
        ContrastSpec("a", np.array([0.0, 1.0, 0.0])),
        ContrastSpec("b", np.array([0.0, 0.0, 1.0])),
        ContrastSpec("a_minus_b", np.array([0.0, 1.0, -1.0])),
        ContrastSpec("a_plus_b", np.array([0.0, 1.0, 1.0])),
        ContrastSpec("neg_a", np.array([0.0, -1.0, 0.0])),
    ]
    result = fit_ols_voxelwise(design, y[:, None], contrasts)
    assert len(result.contrasts) == 5
    reference = sm.OLS(y, design).fit()
    assert result.contrast("a").effect[0] == pytest.approx(reference.params[1])
    assert result.contrast("neg_a").effect[0] == pytest.approx(-reference.params[1])
    assert result.contrast("a_minus_b").effect[0] == pytest.approx(
        reference.params[1] - reference.params[2]
    )


def test_ols_requires_at_least_one_contrast() -> None:
    design, _ = _ols_design(10)
    with pytest.raises(VoxelEngineError):
        fit_ols_voxelwise(design, np.zeros((10, 1)), [])


def test_ols_rejects_a_contrast_with_the_wrong_width() -> None:
    design, _ = _ols_design(10)
    with pytest.raises(VoxelEngineError):
        fit_ols_voxelwise(design, np.zeros((10, 1)), [ContrastSpec("x", np.zeros(2))])


# ---------------------------------------------------------------------------
# ANCOVA (per-voxel baseline)
# ---------------------------------------------------------------------------


def _ancova_reference(
    base: np.ndarray,
    baseline_values: np.ndarray,
    response: np.ndarray,
    contrast_vector: np.ndarray,
    policy: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Independent per-voxel statsmodels OLS with a rebuilt baseline column."""
    n_voxels = response.shape[1]
    effects = np.full(n_voxels, np.nan)
    ses = np.full(n_voxels, np.nan)
    ts = np.full(n_voxels, np.nan)
    dfs = np.full(n_voxels, np.nan)
    for voxel in range(n_voxels):
        design = base.copy()
        standardized, _c, _s = standardize(baseline_values[:, voxel], policy)
        design[:, 1] = standardized
        fit = sm.OLS(response[:, voxel], design).fit()
        effects[voxel] = float(contrast_vector @ fit.params)
        cov = fit.cov_params()
        ses[voxel] = float(np.sqrt(contrast_vector @ cov @ contrast_vector))
        ts[voxel] = effects[voxel] / ses[voxel]
        dfs[voxel] = fit.df_resid
    return effects, ses, ts, dfs


def test_ancova_matches_statsmodels_with_a_per_voxel_baseline() -> None:
    rng = np.random.default_rng(11)
    n_rows, n_voxels = 16, 4
    group = np.array([0.0] * 8 + [1.0] * 8)
    age = rng.normal(size=n_rows)
    base = np.column_stack([np.ones(n_rows), np.zeros(n_rows), age])
    baseline_values = rng.normal(size=(n_rows, n_voxels))
    response = np.empty((n_rows, n_voxels))
    for voxel in range(n_voxels):
        response[:, voxel] = (
            0.7 * group
            + 0.4 * baseline_values[:, voxel]
            + 0.1 * age
            + rng.normal(scale=0.3, size=n_rows)
        )

    contrast = ContrastSpec("walking_vs_control", np.array([0.0, 1.0, 0.0]))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response, baseline_values, columns, [contrast], standardization="center"
    )

    effects, ses, ts, dfs = _ancova_reference(
        base, baseline_values, response, contrast.vector, "center"
    )
    assert result.valid_mask.all()
    np.testing.assert_allclose(result.contrasts[0].effect, effects, rtol=1e-9)
    np.testing.assert_allclose(result.contrasts[0].se, ses, rtol=1e-9)
    np.testing.assert_allclose(result.contrasts[0].statistic, ts, rtol=1e-9)
    np.testing.assert_allclose(result.df_per_voxel.astype(float), dfs, rtol=0)
    assert result.metadata["baseline_rebuilt_per_voxel"] is True
    assert result.metadata["baseline_scalar_is_cohort_precheck_only"] is True


def test_ancova_ignores_the_compiled_scalar_baseline_column() -> None:
    """The compiled scalar baseline is a cohort pre-check, never the regressor."""
    rng = np.random.default_rng(12)
    n_rows = 14
    group = np.array([0.0] * 7 + [1.0] * 7)
    base = np.column_stack([np.ones(n_rows), np.full(n_rows, 7.0), group])
    baseline_values = rng.normal(size=(n_rows, 1)) * 3.0 + 20.0
    response = 0.5 * group + 0.2 * baseline_values[:, 0] + rng.normal(
        scale=0.3, size=n_rows
    )
    contrast = ContrastSpec("group_effect", np.array([0.0, 0.0, 1.0]))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response[:, None], baseline_values, columns, [contrast]
    )
    effects, _ses, _ts, _dfs = _ancova_reference(
        base, baseline_values, response[:, None], contrast.vector, "center"
    )
    assert result.valid_mask[0]
    assert result.contrasts[0].effect[0] == pytest.approx(effects[0], rel=1e-9)
    # a design that actually used the constant 7.0 column would be rank deficient
    assert not result.failure_reasons["rank_deficient"][0]


def test_ancova_recomputes_the_centering_per_voxel() -> None:
    rng = np.random.default_rng(13)
    n_rows, n_voxels = 12, 3
    group = np.array([0.0] * 6 + [1.0] * 6)
    base = np.column_stack([np.ones(n_rows), np.zeros(n_rows), group])
    baseline_values = np.column_stack(
        [
            rng.normal(loc=0.0, scale=1.0, size=n_rows),
            rng.normal(loc=100.0, scale=1.0, size=n_rows),
            rng.normal(loc=-50.0, scale=1.0, size=n_rows),
        ]
    )
    response = rng.normal(size=(n_rows, n_voxels))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response, baseline_values, columns, [ContrastSpec("g", np.array([0.0, 0.0, 1.0]))]
    )
    assert result.metadata["baseline_center_min"] == pytest.approx(
        float(np.min(baseline_values.mean(axis=0)))
    )
    assert result.metadata["baseline_center_max"] == pytest.approx(
        float(np.max(baseline_values.mean(axis=0)))
    )
    assert result.metadata["baseline_scale_min"] is not None


def test_ancova_masks_a_constant_baseline_voxel() -> None:
    rng = np.random.default_rng(14)
    n_rows = 12
    group = np.array([0.0] * 6 + [1.0] * 6)
    base = np.column_stack([np.ones(n_rows), np.zeros(n_rows), group])
    baseline_values = np.column_stack(
        [rng.normal(size=n_rows), np.full(n_rows, 4.0)]
    )
    response = rng.normal(size=(n_rows, 2))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response, baseline_values, columns, [ContrastSpec("g", np.array([0.0, 0.0, 1.0]))]
    )
    assert result.valid_mask.tolist() == [True, False]
    assert result.failure_reasons["constant_baseline"].tolist() == [False, True]
    assert np.isnan(result.contrasts[0].statistic[1])


def test_ancova_masks_a_nonfinite_baseline_voxel() -> None:
    rng = np.random.default_rng(15)
    n_rows = 12
    group = np.array([0.0] * 6 + [1.0] * 6)
    base = np.column_stack([np.ones(n_rows), np.zeros(n_rows), group])
    baseline_values = rng.normal(size=(n_rows, 2))
    baseline_values[2, 1] = np.inf
    response = rng.normal(size=(n_rows, 2))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response, baseline_values, columns, [ContrastSpec("g", np.array([0.0, 0.0, 1.0]))]
    )
    assert result.valid_mask.tolist() == [True, False]
    assert result.failure_reasons["nonfinite_baseline"][1]


def test_ancova_rebuilds_a_group_by_baseline_interaction_column() -> None:
    rng = np.random.default_rng(16)
    n_rows = 16
    group = np.array([0.0] * 8 + [1.0] * 8)
    base = np.column_stack(
        [np.ones(n_rows), np.zeros(n_rows), group, np.zeros(n_rows)]
    )
    baseline_values = rng.normal(size=(n_rows, 1))
    response = (
        0.3 * group
        + 0.2 * baseline_values[:, 0]
        + 0.5 * group * (baseline_values[:, 0] - baseline_values[:, 0].mean())
        + rng.normal(scale=0.2, size=n_rows)
    )
    columns = (
        BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),
        BaselineColumn(index=3, name="group[T.Walking]:baseline", static_factor=group),
    )
    contrast = ContrastSpec("interaction", np.array([0.0, 0.0, 0.0, 1.0]))
    result = fit_ancova_voxelwise(
        base, response[:, None], baseline_values, columns, [contrast]
    )
    assert result.valid_mask[0]

    design = base.copy()
    standardized, _c, _s = standardize(baseline_values[:, 0], "center")
    design[:, 1] = standardized
    design[:, 3] = group * standardized
    reference = sm.OLS(response, design).fit()
    assert result.contrasts[0].effect[0] == pytest.approx(reference.params[3], rel=1e-9)
    assert result.contrasts[0].statistic[0] == pytest.approx(reference.tvalues[3], rel=1e-9)


def test_ancova_requires_a_baseline_column() -> None:
    base = np.column_stack([np.ones(8), np.zeros(8)])
    with pytest.raises(VoxelEngineError):
        fit_ancova_voxelwise(
            base,
            np.zeros((8, 1)),
            np.zeros((8, 1)),
            (),
            [ContrastSpec("x", np.array([0.0, 1.0]))],
        )


# ---------------------------------------------------------------------------
# Pooled two-group delta t
# ---------------------------------------------------------------------------


def test_pooled_delta_t_matches_scipy() -> None:
    rng = np.random.default_rng(17)
    delta = rng.normal(size=(11, 25))
    delta[:5] += 0.8
    result = pooled_delta_t(delta, 5)
    reference = stats.ttest_ind(delta[:5], delta[5:], equal_var=True, axis=0)
    assert result.df == 5 + 6 - 2
    assert result.valid.all()
    np.testing.assert_allclose(result.t, reference.statistic, rtol=1e-10)
    np.testing.assert_allclose(result.effect, delta[:5].mean(0) - delta[5:].mean(0))


def test_pooled_delta_t_is_pooled_not_welch() -> None:
    rng = np.random.default_rng(18)
    delta = rng.normal(size=(9, 6))
    delta[:4] *= 4.0
    result = pooled_delta_t(delta, 4)
    welch = stats.ttest_ind(delta[:4], delta[4:], equal_var=False, axis=0)
    np.testing.assert_allclose(
        result.t, stats.ttest_ind(delta[:4], delta[4:], equal_var=True, axis=0).statistic
    )
    assert not np.allclose(result.t, welch.statistic)


def test_pooled_delta_t_zero_variance_is_invalid_not_null() -> None:
    delta = np.ones((8, 3))
    delta[:4, 1] = 2.0
    result = pooled_delta_t(delta, 4)
    assert result.valid.tolist() == [False, False, False]
    assert np.isnan(result.t).all()
    assert not np.any(result.t == 0.0)


def test_pooled_delta_t_requires_two_per_group() -> None:
    with pytest.raises(VoxelEngineError):
        pooled_delta_t(np.zeros((3, 2)), 2)


def test_pooled_delta_t_marks_nonfinite_as_invalid() -> None:
    rng = np.random.default_rng(19)
    delta = rng.normal(size=(8, 2))
    delta[0, 1] = np.nan
    result = pooled_delta_t(delta, 4)
    assert result.valid.tolist() == [True, False]


def test_pooled_delta_t_voxelwise_both_directions() -> None:
    rng = np.random.default_rng(20)
    delta = rng.normal(size=(10, 5))
    delta[:5] += 1.5  # Walking larger
    groups = ["Walking"] * 5 + ["Control"] * 5
    forward = ContrastSpec(
        "walking_vs_control",
        np.array([0.0, 1.0]),
        kind="group",
        cells=_group_cells("Walking", "Control"),
    )
    backward = ContrastSpec(
        "control_vs_walking",
        np.array([0.0, -1.0]),
        kind="group",
        cells=_group_cells("Control", "Walking"),
    )
    result = fit_pooled_delta_t_voxelwise(
        delta, groups, ("Control", "Walking"), "group", [forward, backward]
    )
    assert result.valid_mask.all()
    forward_t = result.contrast("walking_vs_control").statistic
    backward_t = result.contrast("control_vs_walking").statistic
    assert np.all(forward_t > 0)
    np.testing.assert_allclose(backward_t, -forward_t, rtol=1e-12)
    np.testing.assert_allclose(
        result.contrast("walking_vs_control").z,
        -result.contrast("control_vs_walking").z,
        rtol=1e-12,
    )
    assert result.residual_df == 8
    assert result.metadata["equal_variances"] is True
    assert result.metadata["welch"] is False
    assert result.metadata["n_subjects_by_group"] == {"Control": 5, "Walking": 5}


def test_pooled_delta_t_rejects_a_covariate_contrast() -> None:
    delta = np.random.default_rng(21).normal(size=(8, 2))
    contrast = ContrastSpec(
        "age", np.array([0.0, 0.0]), covariate_weights=(("age", 1.0),)
    )
    with pytest.raises(VoxelEngineError):
        fit_pooled_delta_t_voxelwise(
            delta, ["A"] * 4 + ["B"] * 4, ("A", "B"), "group", [contrast]
        )


def test_pooled_delta_t_rejects_a_three_cell_contrast() -> None:
    delta = np.random.default_rng(22).normal(size=(8, 2))
    contrast = ContrastSpec(
        "x",
        np.array([0.0, 1.0]),
        cells=_group_cells("A", "B") + ((((("group", "C")),), 0.0),),
    )
    with pytest.raises(VoxelEngineError):
        fit_pooled_delta_t_voxelwise(
            delta, ["A"] * 4 + ["B"] * 4, ("A", "B"), "group", [contrast]
        )


# ---------------------------------------------------------------------------
# MixedLM
# ---------------------------------------------------------------------------


def _mixedlm_data(seed: int = 23, n_subjects: int = 14, k: int = 2):
    rng = np.random.default_rng(seed)
    groups = [f"s{i:02d}" for i in range(n_subjects) for _ in range(k)]
    n = len(groups)
    subject_effect = {g: rng.normal(scale=1.2) for g in sorted(set(groups))}
    a = rng.normal(size=n)
    b = rng.normal(size=n)
    y = (
        1.0
        + 0.5 * a
        - 0.3 * b
        + np.array([subject_effect[g] for g in groups])
        + rng.normal(scale=0.3, size=n)
    )
    design = np.column_stack([np.ones(n), a, b])
    return design, y, groups, ("intercept", "a", "b")


def test_mixedlm_wald_ratio_matches_a_statsmodels_formula_reference() -> None:
    design, y, groups, columns = _mixedlm_data()
    contrast = ContrastSpec("a_effect", np.array([0.0, 1.0, 0.0]))
    result = fit_mixedlm_voxelwise(design, y[:, None], groups, columns, [contrast])

    frame = pd.DataFrame(design, columns=list(columns))
    frame["y"] = y
    frame["g"] = groups
    # the reference must use the SAME optimizer the chain tries first
    reference = smf.mixedlm("y ~ a + b", frame, groups=frame["g"]).fit(
        reml=True, method=engine.DEFAULT_MIXEDLM_METHODS[0]
    )
    got = result.contrasts[0]
    assert result.valid_mask.tolist() == [True]
    assert result.converged_mask.tolist() == [True]
    assert got.effect[0] == pytest.approx(reference.params["a"], rel=1e-8)
    assert got.se[0] == pytest.approx(reference.bse["a"], rel=1e-8)
    wald = reference.params["a"] / reference.bse["a"]
    # the retained asymptotic Wald-Z
    assert got.statistic[0] == pytest.approx(wald, rel=1e-8)
    np.testing.assert_allclose(got.z_asymptotic, got.statistic)
    # the map handed downstream is the df-corrected Z
    expected_z = t_to_z(np.asarray([wald]), got.df)[0]
    assert got.z[0] == pytest.approx(expected_z, rel=1e-10)


def test_mixedlm_retains_the_asymptotic_z_but_hands_down_the_df_corrected_one() -> None:
    design, y, groups, columns = _mixedlm_data(seed=24)
    result = fit_mixedlm_voxelwise(
        design, y[:, None], groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    got = result.contrasts[0]
    assert got.statistic_name == "wald_ratio_asymptotic"
    assert got.corrected_statistic_name == "wald_ratio_df_corrected"
    assert got.z_map_statistic == "wald_ratio_df_corrected"
    assert result.metadata["t_to_z_applied"] is True
    assert result.metadata["asymptotic_fields_retained"] is True
    assert result.metadata["df_rule"] == "between_within_random_intercept"
    # the retained asymptotic Z equals the Wald ratio ...
    np.testing.assert_allclose(got.z_asymptotic, got.statistic)
    # ... but the Z map is strictly smaller in magnitude (a t with finite df
    # has heavier tails than the normal), i.e. it is NOT the asymptotic Z.
    assert abs(got.z[0]) < abs(got.z_asymptotic[0])
    assert got.df is not None and got.df > 0
    assert result.residual_df is None
    assert "large-sample approximation" in " ".join(result.metadata["approximation_labels"])
    assert result.metadata["large_sample_warning"]


def test_mixedlm_corrected_z_matches_the_reference_t_conversion() -> None:
    """The corrected Z must equal sign(t) * norm.isf(t.sf(|t|, df))."""
    design, y, groups, columns = _mixedlm_data(seed=77)
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        groups,
        columns,
        [
            ContrastSpec("a", np.array([0.0, 1.0, 0.0])),
            ContrastSpec("neg_a", np.array([0.0, -1.0, 0.0])),
        ],
    )
    for contrast in result.contrasts:
        t = contrast.statistic[0]
        reference = np.sign(t) * stats.norm.isf(stats.t.sf(abs(t), contrast.df))
        assert contrast.z[0] == pytest.approx(reference, rel=1e-9)


def test_mixedlm_records_per_group_subject_counts() -> None:
    """Without experimental labels the per-group count is None, never {subject: 1}."""
    design, y, groups, columns = _mixedlm_data(seed=25, n_subjects=6, k=2)
    result = fit_mixedlm_voxelwise(
        design, y[:, None], groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert result.metadata["n_subjects"] == 6
    assert result.metadata["n_subjects_by_group"] is None
    assert result.metadata["n_subjects_by_group_available"] is False
    assert sum(result.metadata["rows_per_subject"].values()) == design.shape[0]
    assert len(result.metadata["rows_per_subject"]) == 6


def test_mixedlm_nonconvergence_is_masked_and_never_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    design, y, groups, columns = _mixedlm_data(seed=26)

    def fake(y_, design_, groups_, column_names, policy):
        return np.empty(0), np.empty((0, 0)), False, "nonconverged"

    monkeypatch.setattr(engine, "_fit_mixedlm_one", fake)
    result = fit_mixedlm_voxelwise(
        design, y[:, None], groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert not result.valid_mask[0]
    assert result.failure_reasons["nonconverged"][0]
    assert not result.converged_mask[0]
    assert np.isnan(result.contrasts[0].statistic[0])
    assert np.isnan(result.contrasts[0].z[0])
    assert result.metadata["n_nonconverged"] == 1


def test_mixedlm_fit_error_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    design, y, groups, columns = _mixedlm_data(seed=27)

    def boom(*_args, **_kwargs):
        raise RuntimeError("synthetic fitter failure")

    monkeypatch.setattr(engine, "_fit_mixedlm_one", boom)
    result = fit_mixedlm_voxelwise(
        design, y[:, None], groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert not result.valid_mask[0]
    assert result.failure_reasons["fit_error"][0]
    assert result.metadata["n_fit_error"] == 1


def test_mixedlm_masks_a_constant_response_voxel() -> None:
    design, y, groups, columns = _mixedlm_data(seed=28)
    response = np.column_stack([y, np.full(len(y), 2.0)])
    result = fit_mixedlm_voxelwise(
        design, response, groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert result.valid_mask.tolist() == [True, False]
    assert result.failure_reasons["constant_response"][1]


def _no_between_subject_variance_data(seed: int = 91, n_subjects: int = 8):
    """A real design whose response carries NO between-subject variance.

    Every subject has the identical subject mean, so the random intercept has
    nothing to estimate: statsmodels either raises ``LinAlgError: Singular
    matrix`` or returns a fit whose random-effect variance has collapsed onto
    the boundary.  Nothing here is monkeypatched -- this exercises the real
    ``statsmodels.MixedLM`` seam.
    """
    rng = np.random.default_rng(seed)
    groups: list[str] = []
    a_values: list[float] = []
    b_values: list[float] = []
    for index in range(n_subjects):
        for _wave in range(2):
            groups.append(f"s{index:02d}")
            a_values.append(float(rng.normal()))
            b_values.append(float(rng.normal()))
    n = len(groups)
    a = np.asarray(a_values)
    b = np.asarray(b_values)
    design = np.column_stack([np.ones(n), a, b])
    # no subject term at all -> between-subject variance is exactly zero
    y = 1.0 + 0.5 * a - 0.3 * b + rng.normal(scale=0.5, size=n)
    return design, y, groups, ("intercept", "a", "b")


def test_mixedlm_real_singular_and_boundary_fits_are_classified_separately() -> None:
    """Real statsmodels, no monkeypatch: singular / boundary != fit_error."""
    design, y, groups, columns = _no_between_subject_variance_data()
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        groups,
        columns,
        [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))],
    )
    assert not result.valid_mask[0]
    assert np.isnan(result.contrasts[0].statistic[0])
    assert np.isnan(result.contrasts[0].z[0])
    assert not result.converged_mask[0]

    reasons = result.failure_counts()
    assert reasons, "an invalid voxel must be reported with a reason"
    # the classification is specific, never the catch-all
    assert "fit_error" not in reasons
    # an optimizer exception is optimizer_error, never singular_fit
    assert set(reasons) <= {"optimizer_error", "singular_fit", "boundary_fit"}
    assert result.metadata["n_fit_error"] == 0
    assert (
        result.metadata["n_optimizer_error"]
        + result.metadata["n_singular_fit"]
        + result.metadata["n_boundary_fit"]
        == 1
    )
    assert result.metadata["failure_counts"] == reasons


def test_mixedlm_boundary_and_singular_counts_are_reported_over_many_voxels() -> None:
    """Many no-between-subject-variance voxels: counts, never a silent drop."""
    design, y, groups, columns = _no_between_subject_variance_data(seed=97)
    rng = np.random.default_rng(97)
    n = design.shape[0]
    voxels = np.column_stack(
        [1.0 + 0.5 * design[:, 1] - 0.3 * design[:, 2] + rng.normal(scale=0.5, size=n)
         for _ in range(12)]
    )
    result = fit_mixedlm_voxelwise(
        design, voxels, groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    counts = result.failure_counts()
    # REML may still return a positive variance estimate for a few voxels; every
    # voxel that IS invalid must be classified specifically, never as fit_error.
    assert "fit_error" not in counts
    assert set(counts) <= {"optimizer_error", "singular_fit", "boundary_fit"}
    assert sum(counts.values()) == int(np.count_nonzero(result.failure_mask))
    assert result.metadata["n_fit_error"] == 0
    assert (
        result.metadata["n_optimizer_error"]
        + result.metadata["n_singular_fit"]
        + result.metadata["n_boundary_fit"]
        == int(np.count_nonzero(result.failure_mask))
    )
    assert result.metadata["n_valid"] == int(np.count_nonzero(result.valid_mask))
    assert result.metadata["n_valid"] + int(
        np.count_nonzero(result.failure_mask)
    ) == result.n_voxels


def test_random_effects_on_boundary_helper() -> None:
    """The boundary detector is numeric and independent of the warning filter."""

    class _Result:
        def __init__(self, cov_re):
            self.cov_re = cov_re

    y = np.array([1.0, 2.0, 3.0, 4.0])
    assert engine._random_effects_on_boundary(_Result(np.array([[0.0]])), y)
    assert engine._random_effects_on_boundary(_Result(np.array([[1e-12]])), y)
    assert not engine._random_effects_on_boundary(_Result(np.array([[0.5]])), y)
    # a non-finite covariance is NOT a boundary fit (the caller reports it as
    # nonfinite_estimate instead)
    assert not engine._random_effects_on_boundary(
        _Result(np.array([[np.nan]])), y
    )
    assert not engine._random_effects_on_boundary(_Result(None), y)


def test_mixedlm_policy_is_explicit_and_recorded() -> None:
    design, y, groups, columns = _mixedlm_data(seed=29)
    policy = MixedLMPolicy(reml=True, methods=("powell",), maxiter=50)
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        groups,
        columns,
        [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))],
        policy=policy,
    )
    assert result.metadata["policy"] == {
        "reml": True,
        "methods": ["powell"],
        "maxiter": 50,
        "chain_policy": "single_method_diagnostic",
        "single_method_diagnostic": True,
        "advance_on": ["exception", "nonconvergence", "nonfinite_estimate"],
    }


def test_mixedlm_default_policy_is_the_recorded_fallback_chain() -> None:
    policy = MixedLMPolicy()
    assert policy.methods == ("bfgs", "powell", "nm")
    assert policy.single_method_diagnostic is False
    assert policy.to_dict()["chain_policy"] == "recorded_fallback_chain"
    with pytest.raises(VoxelEngineError):
        MixedLMPolicy(methods="bfgs")
    with pytest.raises(VoxelEngineError):
        MixedLMPolicy(methods=())
    with pytest.raises(VoxelEngineError):
        MixedLMPolicy(methods=("bfgs", "bfgs"))


def test_mixedlm_single_method_helper_is_diagnostic_only() -> None:
    policy = MixedLMPolicy.single_method("lbfgs")
    assert policy.methods == ("lbfgs",)
    assert policy.single_method_diagnostic is True
    assert policy.to_dict()["chain_policy"] == "single_method_diagnostic"


def test_mixedlm_both_contrast_directions() -> None:
    design, y, groups, columns = _mixedlm_data(seed=30)
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        groups,
        columns,
        [
            ContrastSpec("a", np.array([0.0, 1.0, 0.0])),
            ContrastSpec("neg_a", np.array([0.0, -1.0, 0.0])),
        ],
    )
    np.testing.assert_allclose(
        result.contrast("neg_a").z, -result.contrast("a").z, rtol=1e-12
    )


# ---------------------------------------------------------------------------
# Deterministic synthetic null / effect
# ---------------------------------------------------------------------------


def test_synthetic_null_gives_small_z_and_effect_gives_the_right_sign() -> None:
    rng = np.random.default_rng(31)
    n_rows = 30
    group = np.array([0.0] * 15 + [1.0] * 15)
    base = np.column_stack([np.ones(n_rows), group])
    null = rng.normal(size=(n_rows, 200))
    effect = rng.normal(size=(n_rows, 200)) + 2.0 * group[:, None]
    response = np.hstack([null, effect])
    contrast = ContrastSpec("group", np.array([0.0, 1.0]))
    result = fit_ols_voxelwise(base, response, [contrast])
    assert result.valid_mask.all()
    z = result.contrasts[0].z
    assert np.abs(np.mean(z[:200])) < 0.35
    assert np.all(z[200:] > 2.0)
    assert result.metadata["engine_version"] == ENGINE_VERSION


# ---------------------------------------------------------------------------
# Pooled delta: zero-sum weight validation and scale-invariant statistic
# ---------------------------------------------------------------------------


def _pooled_cells(target: str, reference: str, weight: float = 1.0, variable: str = "group"):
    return (
        (((variable, target),), weight),
        (((variable, reference),), -weight),
    )


def _pooled_setup(seed: int = 40, n_first: int = 5, n_second: int = 6, n_voxels: int = 8):
    rng = np.random.default_rng(seed)
    delta = rng.normal(size=(n_first + n_second, n_voxels))
    delta[:n_first] += 0.9
    groups = ["Walking"] * n_first + ["Control"] * n_second
    return delta, groups


def test_pooled_delta_t_statistic_is_invariant_to_zero_sum_rescaling() -> None:
    """(+2, -2) must give exactly the same t and Z as the canonical (+1, -1)."""
    delta, groups = _pooled_setup()
    canonical = ContrastSpec(
        "canonical",
        np.array([0.0, 1.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 1.0),
    )
    doubled = ContrastSpec(
        "doubled",
        np.array([0.0, 2.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 2.0),
    )
    halved = ContrastSpec(
        "halved",
        np.array([0.0, 0.5]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 0.5),
    )
    result = fit_pooled_delta_t_voxelwise(
        delta, groups, ("Control", "Walking"), "group", [canonical, doubled, halved]
    )
    assert result.valid_mask.all()
    base = result.contrast("canonical")
    for name, factor in (("doubled", 2.0), ("halved", 0.5)):
        other = result.contrast(name)
        np.testing.assert_allclose(other.statistic, base.statistic, rtol=1e-12)
        np.testing.assert_allclose(other.z, base.z, rtol=1e-12)
        # effect and se DO scale with the weight
        np.testing.assert_allclose(other.effect, factor * base.effect, rtol=1e-12)
        np.testing.assert_allclose(other.se, factor * base.se, rtol=1e-12)


def test_pooled_delta_t_statistic_is_always_effect_over_se() -> None:
    delta, groups = _pooled_setup(seed=41)
    contrast = ContrastSpec(
        "weighted",
        np.array([0.0, 3.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 3.0),
    )
    result = fit_pooled_delta_t_voxelwise(
        delta, groups, ("Control", "Walking"), "group", [contrast]
    )
    got = result.contrasts[0]
    assert result.valid_mask.all()
    np.testing.assert_allclose(
        got.statistic, got.effect / got.se, rtol=1e-12, atol=0.0
    )
    np.testing.assert_allclose(got.z, t_to_z(got.statistic, result.residual_df), rtol=1e-12)


def test_pooled_delta_t_both_directions_are_invariant_at_a_custom_weight() -> None:
    delta, groups = _pooled_setup(seed=42)
    forward = ContrastSpec(
        "walking_vs_control",
        np.array([0.0, 2.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 2.0),
    )
    backward = ContrastSpec(
        "control_vs_walking",
        np.array([0.0, -2.0]),
        kind="group",
        cells=_pooled_cells("Control", "Walking", 2.0),
    )
    result = fit_pooled_delta_t_voxelwise(
        delta, groups, ("Control", "Walking"), "group", [forward, backward]
    )
    np.testing.assert_allclose(
        result.contrast("control_vs_walking").statistic,
        -result.contrast("walking_vs_control").statistic,
        rtol=1e-12,
    )
    assert result.metadata["contrast_weights"] == {
        "walking_vs_control": 2.0,
        "control_vs_walking": 2.0,
    }


def test_pooled_delta_t_rejects_unequal_magnitudes() -> None:
    delta, groups = _pooled_setup(seed=43)
    contrast = ContrastSpec(
        "unequal",
        np.array([0.0, 1.0]),
        kind="group",
        cells=(
            (((("group", "Walking")),), 2.0),
            (((("group", "Control")),), -1.0),
        ),
    )
    with pytest.raises(VoxelEngineError, match="equal magnitude"):
        fit_pooled_delta_t_voxelwise(
            delta, groups, ("Control", "Walking"), "group", [contrast]
        )


def test_pooled_delta_t_rejects_two_positive_cells() -> None:
    delta, groups = _pooled_setup(seed=44)
    contrast = ContrastSpec(
        "two_positive",
        np.array([0.0, 1.0]),
        kind="group",
        cells=(
            (((("group", "Walking")),), 1.0),
            (((("group", "Control")),), 1.0),
        ),
    )
    with pytest.raises(VoxelEngineError, match="two positive cells"):
        fit_pooled_delta_t_voxelwise(
            delta, groups, ("Control", "Walking"), "group", [contrast]
        )


def test_pooled_delta_t_rejects_two_negative_cells() -> None:
    delta, groups = _pooled_setup(seed=45)
    contrast = ContrastSpec(
        "two_negative",
        np.array([0.0, 1.0]),
        kind="group",
        cells=(
            (((("group", "Walking")),), -1.0),
            (((("group", "Control")),), -1.0),
        ),
    )
    with pytest.raises(VoxelEngineError, match="two negative cells"):
        fit_pooled_delta_t_voxelwise(
            delta, groups, ("Control", "Walking"), "group", [contrast]
        )


def test_pooled_delta_t_rejects_a_nonfinite_weight() -> None:
    delta, groups = _pooled_setup(seed=46)
    with pytest.raises(VoxelEngineError, match="not finite"):
        ContrastSpec(
            "nan_weight",
            np.array([0.0, 1.0]),
            kind="group",
            cells=(
                (((("group", "Walking")),), float("nan")),
                (((("group", "Control")),), -1.0),
            ),
        )


def test_pooled_delta_t_rejects_a_contrast_of_a_level_with_itself() -> None:
    delta, groups = _pooled_setup(seed=47)
    contrast = ContrastSpec(
        "self",
        np.array([0.0, 0.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Walking", 1.0),
    )
    with pytest.raises(VoxelEngineError, match="with itself"):
        fit_pooled_delta_t_voxelwise(
            delta, groups, ("Control", "Walking"), "group", [contrast]
        )


# ---------------------------------------------------------------------------
# ContrastSpec structural validation (actionable errors, no raw crashes)
# ---------------------------------------------------------------------------

# ``cells`` is a sequence of ``(levels, weight)`` where ``levels`` is a
# sequence of ``[variable, level]`` pairs.
_VALID_LEVELS = (("group", "Walking"),)
_VALID_CELL = (_VALID_LEVELS, 1.0)
_VALID_CELLS = (_VALID_CELL,)


def _cell(levels, weight):
    """One ``(levels, weight)`` cell."""
    return (levels, weight)


def _cells(*cells):
    """A ``cells`` sequence."""
    return tuple(cells)


def _malformed_cell_cases():
    """Build the malformed ``cells`` fixtures with readable names.

    Each entry is ``(cells, expected message fragment)``.
    """
    cases: list[tuple[object, str]] = []
    # cells itself is not a sequence
    cases.append(("not-a-sequence", "must be a sequence"))
    # a cell item is not a (levels, weight) pair
    cases.append((_cells(123), r"must be a \(levels, weight\) pair"))
    # a cell item has the wrong arity
    cases.append((_cells(("a", "b", "c")), "exactly 2 elements"))
    # levels is a plain string, not a sequence of pairs
    cases.append((_cells(_cell("group", 1.0)), "levels must be a sequence"))
    # levels is empty
    cases.append((_cells(_cell((), 1.0)), "at least one variable/level"))
    # a [variable, level] pair with only one element
    cases.append(
        (_cells(_cell((("group",),), 1.0)), r"must be a \[variable, level\] pair")
    )
    # the same variable twice in one cell
    cases.append(
        (
            _cells(_cell(_VALID_LEVELS + (("group", "Control"),), 1.0)),
            "repeats a variable",
        )
    )
    # non-string variable
    cases.append(
        (_cells(_cell(((1, "Walking"),), 1.0)), "variable must be a non-empty string")
    )
    # non-string level
    cases.append(
        (_cells(_cell((("group", 2),), 1.0)), "level must be a non-empty string")
    )
    # non-numeric weight
    cases.append((_cells(_cell(_VALID_LEVELS, "x")), "weight must be a finite number"))
    # non-finite weight
    cases.append((_cells(_cell(_VALID_LEVELS, float("inf"))), "is not finite"))
    # boolean weight is not a number
    cases.append((_cells(_cell(_VALID_LEVELS, True)), "weight must be a finite number"))
    return cases


@pytest.mark.parametrize("cells, match", _malformed_cell_cases())
def test_contrast_spec_rejects_a_malformed_cell_structure(cells, match) -> None:
    with pytest.raises(VoxelEngineError, match=match):
        ContrastSpec("bad", np.array([0.0, 1.0]), cells=cells)


_MALFORMED_COVARIATE_WEIGHTS = [
    ("nope", "must be a sequence"),
    ((("age",),), r"must be a \[name, weight\] pair"),
    ((("age", 1.0, 2.0),), r"must be a \[name, weight\] pair"),
    (((1, 1.0),), "name must be a non-empty string"),
    ((("age", "x"),), "weight must be a finite number"),
    ((("age", float("nan")),), "is not finite"),
    ((("age", 1.0), ("age", 2.0)), "repeats a covariate"),
]


@pytest.mark.parametrize("covariate_weights, match", _MALFORMED_COVARIATE_WEIGHTS)
def test_contrast_spec_rejects_malformed_covariate_weights(covariate_weights, match) -> None:
    with pytest.raises(VoxelEngineError, match=match):
        ContrastSpec(
            "bad", np.array([0.0, 1.0]), covariate_weights=covariate_weights
        )


def test_contrast_spec_rejects_an_empty_name() -> None:
    with pytest.raises(VoxelEngineError, match="non-empty string"):
        ContrastSpec("", np.array([0.0, 1.0]))


def test_contrast_spec_accepts_a_well_formed_custom_contrast() -> None:
    spec = ContrastSpec(
        "ok",
        np.array([0.0, 1.0]),
        kind="group",
        cells=_pooled_cells("Walking", "Control", 2.0),
        covariate_weights=(("age", 1.0),),
    )
    assert spec.cells[0][1] == 2.0
    assert spec.covariate_weights == (("age", 1.0),)


# ---------------------------------------------------------------------------
# Non-finite design reason
# ---------------------------------------------------------------------------


def test_ols_reports_a_nonfinite_design_as_nonfinite_design() -> None:
    rng = np.random.default_rng(48)
    design = np.column_stack([np.ones(12), rng.normal(size=12)])
    design[3, 1] = np.nan
    y = rng.normal(size=12)
    result = fit_ols_voxelwise(design, y[:, None], [ContrastSpec("a", np.array([0.0, 1.0]))])
    assert not result.valid_mask[0]
    assert result.failure_reasons["nonfinite_design"][0]
    assert not result.failure_reasons["rank_deficient"][0]


def test_ancova_reports_a_nonfinite_rebuilt_design() -> None:
    rng = np.random.default_rng(49)
    n_rows = 12
    group = np.array([0.0] * 6 + [1.0] * 6)
    base = np.column_stack([np.ones(n_rows), np.zeros(n_rows), group])
    base[2, 2] = np.inf
    baseline_values = rng.normal(size=(n_rows, 1))
    response = rng.normal(size=(n_rows, 1))
    columns = (BaselineColumn(index=1, name="baseline", static_factor=np.ones(n_rows)),)
    result = fit_ancova_voxelwise(
        base, response, baseline_values, columns, [ContrastSpec("g", np.array([0.0, 0.0, 1.0]))]
    )
    assert not result.valid_mask[0]
    assert result.failure_reasons["nonfinite_design"][0]
    assert not result.failure_reasons["rank_deficient"][0]


# ---------------------------------------------------------------------------
# MixedLM experimental group counts
# ---------------------------------------------------------------------------


def test_mixedlm_reports_experimental_group_subject_counts() -> None:
    """Unbalanced + single-wave cohort: exact per-group SUBJECT counts."""
    rng = np.random.default_rng(50)
    # 5 Control subjects (one of them single-wave) and 3 Walking subjects
    layout = [
        ("c01", "Control", 2),
        ("c02", "Control", 2),
        ("c03", "Control", 2),
        ("c04", "Control", 2),
        ("c05", "Control", 1),  # single-wave
        ("w01", "Walking", 2),
        ("w02", "Walking", 2),
        ("w03", "Walking", 2),
    ]
    groups: list[str] = []
    group_values: list[str] = []
    for subject, group, waves in layout:
        for _ in range(waves):
            groups.append(subject)
            group_values.append(group)
    n = len(groups)
    a = rng.normal(size=n)
    y = 1.0 + 0.4 * a + rng.normal(scale=0.5, size=n)
    design = np.column_stack([np.ones(n), a])
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        groups,
        ("intercept", "a"),
        [ContrastSpec("a", np.array([0.0, 1.0]))],
        group_values=group_values,
        grouping_levels=("Control", "Walking"),
        group_variable="group",
    )
    assert result.metadata["n_subjects"] == 8
    assert result.metadata["n_subjects_by_group"] == {"Control": 5, "Walking": 3}
    assert result.metadata["n_rows_by_group"] == {"Control": 9, "Walking": 6}
    assert result.metadata["rows_per_subject"] == {
        "c01": 2,
        "c02": 2,
        "c03": 2,
        "c04": 2,
        "c05": 1,
        "w01": 2,
        "w02": 2,
        "w03": 2,
    }
    assert result.metadata["group_variable"] == "group"
    assert result.metadata["n_subjects_by_group_available"] is True
    # never a {subject: 1} placeholder
    assert set(result.metadata["n_subjects_by_group"]) == {"Control", "Walking"}


def test_mixedlm_n_subjects_by_group_is_none_without_labels() -> None:
    design, y, groups, columns = _mixedlm_data(seed=51)
    result = fit_mixedlm_voxelwise(
        design, y[:, None], groups, columns, [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))]
    )
    assert result.metadata["n_subjects_by_group"] is None
    assert result.metadata["n_subjects_by_group_available"] is False
    assert sum(result.metadata["rows_per_subject"].values()) == design.shape[0]


def test_mixedlm_rejects_unknown_experimental_group_levels() -> None:
    design, y, groups, columns = _mixedlm_data(seed=52)
    group_values = ["Control"] * design.shape[0]
    group_values[0] = "Unknown"
    with pytest.raises(VoxelEngineError, match="unknown grouping level"):
        fit_mixedlm_voxelwise(
            design,
            y[:, None],
            groups,
            columns,
            [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))],
            group_values=group_values,
            grouping_levels=("Control", "Walking"),
        )


def test_mixedlm_rejects_a_group_label_count_mismatch() -> None:
    design, y, groups, columns = _mixedlm_data(seed=53)
    with pytest.raises(VoxelEngineError, match="experimental group label"):
        fit_mixedlm_voxelwise(
            design,
            y[:, None],
            groups,
            columns,
            [ContrastSpec("a", np.array([0.0, 1.0, 0.0]))],
            group_values=["Control"] * (design.shape[0] - 1),
        )
