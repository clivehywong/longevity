"""Focused tests for the voxelwise run I/O and run layout (Stage 2).

Tiny ``4x4x4`` synthetic NIfTI maps only.  No real subject identifiers, no
real paths, no study data, no external tool.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_model_spec import (  # noqa: E402
    BaselineCovariate,
    CellWeight,
    ContinuousCovariate,
    GroupingFactor,
    Identifiers,
    InteractionTerm,
    ModelSpec,
    RandomIntercept,
    compile_model,
    compile_model_strict,
    custom_contrast,
    group_contrast,
    interaction_contrast,
    session_contrast,
)
from neuconn_app.utils.group_voxel_run import (  # noqa: E402
    RESERVED_RUN_DIR_NAMES,
    VoxelRunError,
    build_baseline_columns,
    build_contrast_specs,
    load_voxel_inputs,
    run_voxel_model,
    write_run_outputs,
)

PRE, POST = "ses-01", "ses-02"
SHAPE = (4, 4, 4)
AFFINE = np.eye(4)
SUBJECTS = [f"sub-{900 + n:03d}" for n in range(1, 9)]


def identifiers() -> Identifiers:
    return Identifiers(
        subject="participant_id",
        session="session_id",
        map_id="map_id",
        session_pair=(PRE, POST),
    )


def grouping() -> GroupingFactor:
    return GroupingFactor(
        variable="group", levels=("Control", "Walking"), reference="Control"
    )


def mask_array() -> np.ndarray:
    mask = np.zeros(SHAPE, dtype=bool)
    mask[0, 0, 0] = True
    mask[1, 1, 1] = True
    mask[2, 2, 2] = True
    mask[3, 3, 3] = True
    mask[0, 1, 2] = True
    mask[2, 1, 0] = True
    return mask


def write_nifti(path: Path, data: np.ndarray, affine: np.ndarray = AFFINE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.asarray(data, dtype=np.float32), affine), str(path))
    return path


def ancova_spec(**overrides) -> ModelSpec:
    kwargs = dict(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "baseline"),
        baseline=BaselineCovariate("baseline", standardization="center"),
        estimator="ancova",
        contrasts=(
            group_contrast(
                "walking_vs_control",
                variable="group",
                target="Walking",
                reference="Control",
            ),
        ),
    )
    kwargs.update(overrides)
    return ModelSpec(**kwargs)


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
                "walking_vs_control",
                variable="group",
                target="Walking",
                reference="Control",
            ),
            session_contrast("post_minus_pre", variable="session_id", post=POST, pre=PRE),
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


def pooled_spec() -> ModelSpec:
    return ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        contrasts=(
            group_contrast(
                "walking_vs_control",
                variable="group",
                target="Walking",
                reference="Control",
            ),
            group_contrast(
                "control_vs_walking",
                variable="group",
                target="Control",
                reference="Walking",
            ),
        ),
    )


def _frame(n_per_group: int = 4, *, baseline: bool = True) -> pd.DataFrame:
    rows = []
    for index, subject in enumerate(SUBJECTS[: 2 * n_per_group]):
        group = "Control" if index < n_per_group else "Walking"
        for session in (PRE, POST):
            row = {
                "participant_id": subject,
                "session_id": session,
                "map_id": f"{subject}_{session}",
                "group": group,
            }
            if baseline:
                # cohort pre-check scalar only; the engine never uses it
                row["baseline"] = 10.0 + index
            rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Loading and validation
# ---------------------------------------------------------------------------


def _write_maps(tmp_path: Path, frame: pd.DataFrame, seed: int = 0):
    rng = np.random.default_rng(seed)
    paths: dict[str, Path] = {}
    for map_id in frame["map_id"]:
        paths[str(map_id)] = write_nifti(
            tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE)
        )
    return paths


def test_load_voxel_inputs_requires_a_nonempty_mask(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    empty_mask = write_nifti(tmp_path / "mask.nii.gz", np.zeros(SHAPE))
    with pytest.raises(VoxelRunError, match="empty"):
        load_voxel_inputs(compiled, paths, empty_mask)


def test_load_voxel_inputs_rejects_a_shape_mismatch(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    bad = write_nifti(
        tmp_path / "bad.nii.gz", np.zeros((2, 2, 2)), np.eye(4)
    )
    paths[str(frame["map_id"].iloc[0])] = bad
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelRunError, match="shape"):
        load_voxel_inputs(compiled, paths, mask)


def test_load_voxel_inputs_rejects_an_affine_mismatch(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    shifted = np.eye(4)
    shifted[0, 3] = 5.0
    paths[str(frame["map_id"].iloc[0])] = write_nifti(
        tmp_path / "shifted.nii.gz", np.zeros(SHAPE), shifted
    )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelRunError, match="affine"):
        load_voxel_inputs(compiled, paths, mask)


def test_load_voxel_inputs_rejects_a_missing_map(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    paths.pop(str(frame["map_id"].iloc[0]))
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelRunError, match="not supplied"):
        load_voxel_inputs(compiled, paths, mask)


def test_load_voxel_inputs_rejects_a_map_shared_by_two_rows(tmp_path: Path) -> None:
    frame = _frame()
    frame.loc[frame["map_id"] == f"{SUBJECTS[1]}_{PRE}", "map_id"] = (
        f"{SUBJECTS[0]}_{PRE}"
    )
    # the compiler itself rejects the duplicate id
    with pytest.raises(Exception):
        compile_model_strict(ancova_spec(), frame)


def test_load_voxel_inputs_rejects_nonfinite_by_default(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    data = np.zeros(SHAPE)
    data[mask_array()] = 1.0
    data[0, 0, 0] = np.nan
    paths[str(frame["map_id"].iloc[0])] = write_nifti(tmp_path / "nan.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelRunError, match="non-finite"):
        load_voxel_inputs(compiled, paths, mask)


def test_load_voxel_inputs_masks_nonfinite_when_asked(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    data = np.zeros(SHAPE)
    data[mask_array()] = 1.0
    data[0, 0, 0] = np.nan
    paths[str(frame["map_id"].iloc[0])] = write_nifti(tmp_path / "nan.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask, nonfinite_policy="mask")
    assert inputs.nonfinite_policy == "mask"
    result = run_voxel_model(compiled, inputs)
    assert not result.valid_mask[0]
    assert result.failure_reasons["nonfinite_response"][0] or result.failure_reasons[
        "nonfinite_baseline"
    ][0]


def test_load_voxel_inputs_uses_only_the_listed_maps(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    # an extra, unlisted map must never be read
    paths["unlisted_map"] = write_nifti(tmp_path / "unlisted.nii.gz", np.full(SHAPE, 99.0))
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    assert "unlisted_map" not in inputs.input_hashes
    assert set(inputs.input_hashes) == {"mask"} | set(frame["map_id"])
    assert inputs.n_rows == len(compiled.analysis_table)


def test_load_voxel_inputs_rejects_a_nonfinite_mask(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = _write_maps(tmp_path, frame)
    bad_mask = mask_array().astype(np.float32)
    bad_mask[0, 0, 0] = np.nan
    mask = write_nifti(tmp_path / "mask.nii.gz", bad_mask)
    with pytest.raises(VoxelRunError, match="non-finite"):
        load_voxel_inputs(compiled, paths, mask)


# ---------------------------------------------------------------------------
# Response units and baseline wiring
# ---------------------------------------------------------------------------


def test_delta_response_is_post_minus_pre(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    mask_bool = mask_array()
    paths: dict[str, Path] = {}
    for index, map_id in enumerate(frame["map_id"]):
        data = np.zeros(SHAPE)
        data[mask_bool] = float(index)
        paths[str(map_id)] = write_nifti(tmp_path / f"{map_id}.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)

    table = compiled.analysis_table
    for position, row in enumerate(table.to_dict(orient="records")):
        pre = paths[row["map_id_pre"]]
        post = paths[row["map_id_post"]]
        pre_values = np.asanyarray(nib.load(str(pre)).dataobj)[mask_bool]
        post_values = np.asanyarray(nib.load(str(post)).dataobj)[mask_bool]
        np.testing.assert_allclose(
            inputs.response[position], post_values - pre_values, rtol=1e-6
        )


def test_subject_mean_response_is_the_mean_of_both_sessions(tmp_path: Path) -> None:
    frame = _frame()
    spec = ModelSpec(
        response_unit="subject_mean",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="ols",
        contrasts=(
            group_contrast(
                "walking_vs_control",
                variable="group",
                target="Walking",
                reference="Control",
            ),
        ),
    )
    compiled = compile_model_strict(spec, frame)
    mask_bool = mask_array()
    paths: dict[str, Path] = {}
    for index, map_id in enumerate(frame["map_id"]):
        data = np.zeros(SHAPE)
        data[mask_bool] = float(index)
        paths[str(map_id)] = write_nifti(tmp_path / f"{map_id}.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    table = compiled.analysis_table
    row = table.to_dict(orient="records")[0]
    pre_values = np.asanyarray(nib.load(str(paths[row["map_id_pre"]])).dataobj)[mask_bool]
    post_values = np.asanyarray(nib.load(str(paths[row["map_id_post"]])).dataobj)[mask_bool]
    np.testing.assert_allclose(
        inputs.response[0], (post_values + pre_values) / 2.0, rtol=1e-6
    )


def test_ancova_baseline_comes_from_the_baseline_map(tmp_path: Path) -> None:
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    mask_bool = mask_array()
    paths: dict[str, Path] = {}
    for index, map_id in enumerate(frame["map_id"]):
        data = np.zeros(SHAPE)
        data[mask_bool] = float(index) + 0.25
        paths[str(map_id)] = write_nifti(tmp_path / f"{map_id}.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    assert inputs.baseline is not None
    table = compiled.analysis_table
    for position, row in enumerate(table.to_dict(orient="records")):
        assert row["baseline_map_id"] == row["map_id_pre"]
        values = np.asanyarray(nib.load(str(paths[row["baseline_map_id"]])).dataobj)[
            mask_bool
        ]
        np.testing.assert_allclose(inputs.baseline[position], values, rtol=1e-6)


def test_build_baseline_columns_describes_the_rebuild(tmp_path: Path) -> None:
    spec = ancova_spec(interactions=(InteractionTerm("group", "baseline"),))
    compiled = compile_model_strict(spec, _frame())
    columns = build_baseline_columns(compiled)
    names = [column.name for column in columns]
    assert names == ["baseline", "group[T.Walking]:baseline"]
    group_values = np.asarray(
        [
            1.0 if value == "Walking" else 0.0
            for value in compiled.analysis_table["group"]
        ]
    )
    np.testing.assert_allclose(columns[0].static_factor, np.ones(len(group_values)))
    np.testing.assert_allclose(columns[1].static_factor, group_values)


def test_build_contrast_specs_preserves_declaration_order() -> None:
    compiled = compile_model_strict(session_spec(), _frame())
    specs = build_contrast_specs(compiled)
    assert [spec.name for spec in specs] == [
        "walking_vs_control",
        "post_minus_pre",
        "group_x_session",
    ]
    for spec in specs:
        assert spec.vector.shape == (compiled.n_columns,)


# ---------------------------------------------------------------------------
# End-to-end estimator runs
# ---------------------------------------------------------------------------


def test_ancova_run_matches_a_per_voxel_statsmodels_reference(tmp_path: Path) -> None:
    import statsmodels.api as sm

    rng = np.random.default_rng(5)
    mask_bool = mask_array()
    n_voxels = int(mask_bool.sum())
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    table = compiled.analysis_table
    n_rows = len(table)

    baseline = rng.normal(size=(n_rows, n_voxels))
    response = rng.normal(size=(n_rows, n_voxels))
    paths: dict[str, Path] = {}
    for position, row in enumerate(table.to_dict(orient="records")):
        pre = np.zeros(SHAPE)
        pre[mask_bool] = baseline[position]
        post = np.zeros(SHAPE)
        post[mask_bool] = baseline[position] + response[position]
        paths[row["map_id_pre"]] = write_nifti(
            tmp_path / f"{row['map_id_pre']}.nii.gz", pre
        )
        paths[row["map_id_post"]] = write_nifti(
            tmp_path / f"{row['map_id_post']}.nii.gz", post
        )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))

    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    assert result.valid_mask.all()

    group = np.asarray(
        [1.0 if value == "Walking" else 0.0 for value in table["group"]]
    )
    contrast_vector = compiled.contrast("walking_vs_control").vector
    baseline_index = compiled.design_columns.index("baseline")
    assert baseline_index == 2
    base_design = np.asarray(compiled.design_matrix, dtype=float)
    for voxel in range(n_voxels):
        design = base_design.copy()
        design[:, baseline_index] = baseline[:, voxel] - baseline[:, voxel].mean()
        fit = sm.OLS(response[:, voxel], design).fit()
        expected = float(contrast_vector @ fit.params)
        assert result.contrasts[0].effect[voxel] == pytest.approx(expected, rel=1e-6)
        assert result.contrasts[0].statistic[voxel] == pytest.approx(
            float(contrast_vector @ fit.params)
            / float(np.sqrt(contrast_vector @ fit.cov_params() @ contrast_vector)),
            rel=1e-6,
        )


def test_pooled_delta_t_run_matches_scipy(tmp_path: Path) -> None:
    from scipy import stats

    rng = np.random.default_rng(6)
    mask_bool = mask_array()
    n_voxels = int(mask_bool.sum())
    frame = _frame()
    compiled = compile_model_strict(pooled_spec(), frame)
    table = compiled.analysis_table

    delta = rng.normal(size=(len(table), n_voxels))
    walking = np.asarray([value == "Walking" for value in table["group"]])
    delta[walking] += 1.2

    paths: dict[str, Path] = {}
    for position, row in enumerate(table.to_dict(orient="records")):
        pre = np.zeros(SHAPE)
        pre[mask_bool] = 0.0
        post = np.zeros(SHAPE)
        post[mask_bool] = delta[position]
        paths[row["map_id_pre"]] = write_nifti(
            tmp_path / f"{row['map_id_pre']}.nii.gz", pre
        )
        paths[row["map_id_post"]] = write_nifti(
            tmp_path / f"{row['map_id_post']}.nii.gz", post
        )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))

    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    assert result.valid_mask.all()
    reference = stats.ttest_ind(
        delta[walking], delta[~walking], equal_var=True, axis=0
    )
    np.testing.assert_allclose(
        result.contrast("walking_vs_control").statistic,
        reference.statistic,
        rtol=1e-5,
    )
    np.testing.assert_allclose(
        result.contrast("control_vs_walking").statistic,
        -reference.statistic,
        rtol=1e-5,
    )


def test_mixedlm_run_produces_the_df_corrected_ratio_and_a_convergence_mask(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(7)
    mask_bool = mask_array()
    n_voxels = int(mask_bool.sum())
    frame = _frame()
    compiled = compile_model_strict(session_spec(), frame)
    table = compiled.analysis_table
    n_rows = len(table)

    subjects = list(table["participant_id"])
    subject_effect = {s: rng.normal(scale=1.0) for s in sorted(set(subjects))}
    group = np.asarray([1.0 if value == "Walking" else 0.0 for value in table["group"]])
    session = np.asarray(
        [1.0 if value == POST else 0.0 for value in table["session_id"]]
    )
    values = (
        1.0
        + 0.8 * group * session
        + np.array([subject_effect[s] for s in subjects])
        + rng.normal(scale=0.2, size=n_rows)
    )

    paths: dict[str, Path] = {}
    for position, row in enumerate(table.to_dict(orient="records")):
        data = np.zeros(SHAPE)
        data[mask_bool] = values[position]
        paths[row["map_id"]] = write_nifti(tmp_path / f"{row['map_id']}.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))

    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    assert result.valid_mask.all()
    assert result.converged_mask is not None
    assert result.contrasts[0].statistic_name == "wald_ratio_asymptotic"
    assert (
        result.contrasts[0].corrected_statistic_name == "wald_ratio_df_corrected"
    )
    assert result.contrasts[0].z_map_statistic == "wald_ratio_df_corrected"
    # the group x session interaction is positive by construction
    assert result.contrast("group_x_session").effect[0] > 0
    assert result.metadata["n_subjects"] == len(set(subjects))


def test_unbalanced_session_data_still_runs(tmp_path: Path) -> None:
    rng = np.random.default_rng(8)
    mask_bool = mask_array()
    frame = _frame()
    frame = frame[
        ~((frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST))
    ].reset_index(drop=True)
    compiled = compile_model_strict(session_spec(), frame)
    assert compiled.cohort_counts["single_wave_subjects"] == [SUBJECTS[0]]

    subjects = list(compiled.analysis_table["participant_id"])
    effect = {name: rng.normal(scale=1.5) for name in sorted(set(subjects))}
    paths: dict[str, Path] = {}
    for map_id in frame["map_id"]:
        subject = str(map_id).rsplit("_", 1)[0]
        data = rng.normal(size=SHAPE) + effect[subject]
        paths[str(map_id)] = write_nifti(tmp_path / f"{map_id}.nii.gz", data)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)

    # the single-wave subject is retained: every analysis row is used
    assert result.n_rows == len(compiled.analysis_table)
    assert result.metadata["n_subjects"] == len(set(subjects))
    # a failed / non-converged voxel is masked and NaN, never t = 0 / p = 1
    invalid = ~result.valid_mask
    if invalid.any():
        assert np.isnan(result.contrasts[0].statistic[invalid]).all()
        assert np.isnan(result.contrasts[0].z[invalid]).all()
    if result.valid_mask.any():
        assert np.isfinite(result.contrasts[0].z[result.valid_mask]).all()


# ---------------------------------------------------------------------------
# Run layout
# ---------------------------------------------------------------------------


def test_write_run_outputs_produces_the_documented_layout(tmp_path: Path) -> None:
    rng = np.random.default_rng(9)
    mask_bool = mask_array()
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths: dict[str, Path] = {}
    for map_id in frame["map_id"]:
        paths[str(map_id)] = write_nifti(
            tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE)
        )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)

    run_dir = tmp_path / "custom_model_run"
    validation = write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)

    for name in (
        "model_spec.json",
        "compiled_model.json",
        "analysis_rows.tsv",
        "design.tsv",
        "contrasts.tsv",
        "validation.json",
        "status.json",
    ):
        assert (run_dir / name).exists(), name

    contrast_dir = run_dir / "model_outputs" / "walking_vs_control"
    for name in (
        "effect.nii.gz",
        "se.nii.gz",
        "statistic.nii.gz",
        "zstat.nii.gz",
        "valid_mask.nii.gz",
        "failure_mask.nii.gz",
        "df.nii.gz",
        "contrast_metadata.json",
    ):
        assert (contrast_dir / name).exists(), name

    payload = json.loads((run_dir / "validation.json").read_text())
    assert payload["estimator"] == "ancova"
    assert payload["hashes"]["model_hash"] == compiled.hashes["model_hash"]
    assert payload["input_hashes"]["mask"]
    assert payload["diagnostics"]["baseline_scalar_is_cohort_precheck_only"] is True
    assert payload["engine_metadata"]["baseline_rebuilt_per_voxel"] is True
    assert validation["n_rows"] == inputs.n_rows

    design = pd.read_csv(run_dir / "design.tsv", sep="\t")
    assert list(design.columns) == list(compiled.design_columns)
    rows = pd.read_csv(run_dir / "analysis_rows.tsv", sep="\t")
    assert len(rows) == len(compiled.analysis_table)

    # masked voxels are exactly the invalid voxels
    valid = np.asanyarray(nib.load(str(contrast_dir / "valid_mask.nii.gz")).dataobj)
    failure = np.asanyarray(nib.load(str(contrast_dir / "failure_mask.nii.gz")).dataobj)
    assert np.array_equal(valid[mask_bool].astype(bool), result.valid_mask)
    assert np.array_equal(failure[mask_bool].astype(bool), ~result.valid_mask)
    # nothing outside the mask is ever marked valid
    assert not valid[~mask_bool].any()


def test_write_run_outputs_refuses_a_reserved_legacy_directory(tmp_path: Path) -> None:
    rng = np.random.default_rng(10)
    mask_bool = mask_array()
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = {
        str(map_id): write_nifti(tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE))
        for map_id in frame["map_id"]
    }
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    for reserved in RESERVED_RUN_DIR_NAMES:
        with pytest.raises(VoxelRunError, match="reserved"):
            write_run_outputs(tmp_path / reserved, compiled, inputs, result, allowed_root=tmp_path)


def test_write_run_outputs_does_not_delete_unrelated_files(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    mask_bool = mask_array()
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = {
        str(map_id): write_nifti(tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE))
        for map_id in frame["map_id"]
    }
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    sentinel = run_dir / "unrelated.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    # a non-empty run directory is refused by default ...
    with pytest.raises(VoxelRunError, match="already exists and is not empty"):
        write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    # ... and even an explicit overwrite refuses to touch unrelated content
    with pytest.raises(VoxelRunError, match="unrelated content"):
        write_run_outputs(
            run_dir, compiled, inputs, result, allowed_root=tmp_path, overwrite=True
        )
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not (run_dir / "validation.json").exists()


def test_write_run_outputs_refuses_an_existing_non_empty_run_by_default(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=30)
    run_dir = tmp_path / "run"
    write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    with pytest.raises(VoxelRunError, match="already exists and is not empty"):
        write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)


def test_write_run_outputs_overwrite_replaces_only_its_own_artifacts(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=31)
    run_dir = tmp_path / "run"
    write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    first = json.loads((run_dir / "validation.json").read_text())
    write_run_outputs(
        run_dir, compiled, inputs, result, allowed_root=tmp_path, overwrite=True
    )
    second = json.loads((run_dir / "validation.json").read_text())
    assert second["hashes"] == first["hashes"]
    assert (run_dir / "model_outputs" / "walking_vs_control").is_dir()


def test_write_run_outputs_overwrite_removes_stale_contrast_directories(
    tmp_path: Path,
) -> None:
    """Re-running with fewer contrasts must not leave a stale output behind."""
    import dataclasses

    compiled, inputs, result = _ancova_inputs(tmp_path, seed=32)
    run_dir = tmp_path / "run"
    write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    stale = run_dir / "model_outputs" / "stale_contrast"
    stale.mkdir(parents=True)
    for name in ("effect.nii.gz", "contrast_metadata.json"):
        (stale / name).write_bytes(b"stale")

    fewer = dataclasses.replace(
        result, contrasts=tuple(result.contrasts[:1])
    )
    write_run_outputs(
        run_dir, compiled, inputs, fewer, allowed_root=tmp_path, overwrite=True
    )
    assert not stale.exists()
    assert (run_dir / "model_outputs" / "walking_vs_control").is_dir()


def test_write_run_outputs_overwrite_refuses_an_unexpected_contrast_file(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=33)
    run_dir = tmp_path / "run"
    write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    sentinel = run_dir / "model_outputs" / "walking_vs_control" / "unrelated.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    with pytest.raises(VoxelRunError, match="unrelated content"):
        write_run_outputs(
            run_dir, compiled, inputs, result, allowed_root=tmp_path, overwrite=True
        )
    assert sentinel.read_text(encoding="utf-8") == "keep me"


def test_write_run_outputs_requires_an_explicit_allowed_root(tmp_path: Path) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=34)
    with pytest.raises(VoxelRunError, match="explicit allowed derivatives root"):
        write_run_outputs(tmp_path / "run", compiled, inputs, result, allowed_root="")


def test_write_run_outputs_rejects_a_run_dir_outside_the_allowed_root(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=35)
    allowed = tmp_path / "derivatives"
    allowed.mkdir()
    outside = tmp_path / "elsewhere" / "run"
    with pytest.raises(VoxelRunError, match="outside the allowed derivatives root"):
        write_run_outputs(outside, compiled, inputs, result, allowed_root=allowed)
    assert not outside.exists()


def test_write_run_outputs_rejects_traversal_out_of_the_allowed_root(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=36)
    allowed = tmp_path / "derivatives"
    allowed.mkdir()
    escape = allowed / ".." / "escaped_run"
    with pytest.raises(VoxelRunError, match="outside the allowed derivatives root"):
        write_run_outputs(escape, compiled, inputs, result, allowed_root=allowed)
    assert not (tmp_path / "escaped_run").exists()


def test_write_run_outputs_records_valid_mask_counts_and_exclusion_fraction(
    tmp_path: Path,
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=37)
    run_dir = tmp_path / "run"
    payload = write_run_outputs(
        run_dir, compiled, inputs, result, allowed_root=tmp_path
    )
    n_valid = int(np.count_nonzero(result.valid_mask))
    n_invalid = int(np.count_nonzero(result.failure_mask))
    assert payload["n_valid_voxels"] == n_valid
    assert payload["n_excluded_voxels"] == n_invalid
    assert payload["n_voxels"] == n_valid + n_invalid
    assert payload["exclusion_fraction"] == pytest.approx(
        n_invalid / (n_valid + n_invalid)
    )
    status = json.loads((run_dir / "status.json").read_text())
    assert status["n_valid"] == n_valid
    assert status["n_invalid"] == n_invalid


def test_load_voxel_inputs_refuses_a_compiled_model_with_errors(tmp_path: Path) -> None:
    from neuconn_app.utils.group_model_spec import compile_model

    frame = _frame()
    broken = compile_model(
        ancova_spec(main_effects=("group", "baseline", "session_id")), frame
    )
    assert broken.errors
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelRunError, match="errors"):
        load_voxel_inputs(broken, {}, mask)


# ---------------------------------------------------------------------------
# Reserved legacy directories (ANY path component)
# ---------------------------------------------------------------------------


def _ancova_inputs(tmp_path: Path, seed: int = 20):
    rng = np.random.default_rng(seed)
    mask_bool = mask_array()
    frame = _frame()
    compiled = compile_model_strict(ancova_spec(), frame)
    paths = {
        str(map_id): write_nifti(tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE))
        for map_id in frame["map_id"]
    }
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    return compiled, inputs, result


@pytest.mark.parametrize(
    "run_dir",
    [
        "randomise_outputs",
        "lmm_outputs",
        "randomise_logs",
        "custom/randomise_outputs/run",
        "legacy/lmm_outputs/nested/deeper/run",
        "a/b/randomise_logs/c",
    ],
)
def test_write_run_outputs_refuses_a_reserved_component_at_any_depth(
    tmp_path: Path, run_dir: str
) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path)
    target = tmp_path / run_dir
    with pytest.raises(VoxelRunError, match="reserved"):
        write_run_outputs(target, compiled, inputs, result, allowed_root=tmp_path)
    # nothing was created
    assert not target.exists()


def test_write_run_outputs_allows_a_run_dir_with_a_similar_name(tmp_path: Path) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=21)
    target = tmp_path / "randomise_outputs_custom" / "run"
    write_run_outputs(target, compiled, inputs, result, allowed_root=tmp_path)
    assert (target / "validation.json").exists()


# ---------------------------------------------------------------------------
# Contrast-name traversal at the output boundary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_name",
    ["../../escape", "../escape", "a/b", "/absolute", ".hidden", "..", "with space"],
)
def test_write_run_outputs_rejects_an_unsafe_contrast_name(
    tmp_path: Path, bad_name: str
) -> None:
    import dataclasses

    compiled, inputs, result = _ancova_inputs(tmp_path, seed=22)
    poisoned = dataclasses.replace(result.contrasts[0], name=bad_name)
    poisoned_result = dataclasses.replace(result, contrasts=(poisoned,))
    run_dir = tmp_path / "run"
    with pytest.raises(VoxelRunError, match="safe path component"):
        write_run_outputs(run_dir, compiled, inputs, poisoned_result, allowed_root=tmp_path)
    # rejected BEFORE any directory or file was created
    assert not run_dir.exists()
    assert not (tmp_path / "escape").exists()


def test_build_contrast_specs_rejects_an_unsafe_contrast_name() -> None:
    class _FakeContrast:
        name = "../../escape"
        vector = np.zeros(2)
        kind = "group"
        interpretation = ""
        cells = ()
        covariate_weights = ()

    class _FakeCompiled:
        contrasts = (_FakeContrast(),)

    with pytest.raises(VoxelRunError, match="safe path component"):
        build_contrast_specs(_FakeCompiled())


# ---------------------------------------------------------------------------
# Atomic TSV writes
# ---------------------------------------------------------------------------


def test_tsv_writes_are_atomic_and_leave_no_temp_files(tmp_path: Path) -> None:
    compiled, inputs, result = _ancova_inputs(tmp_path, seed=23)
    run_dir = tmp_path / "run"
    write_run_outputs(run_dir, compiled, inputs, result, allowed_root=tmp_path)
    for name in ("analysis_rows.tsv", "design.tsv", "contrasts.tsv"):
        assert (run_dir / name).exists()
    leftovers = sorted(p.name for p in run_dir.rglob("*.tmp"))
    assert leftovers == []


# ---------------------------------------------------------------------------
# End-to-end pooled delta with custom zero-sum weights
# ---------------------------------------------------------------------------


def _pooled_weighted_spec() -> ModelSpec:
    return ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        contrasts=(
            group_contrast(
                "canonical",
                variable="group",
                target="Walking",
                reference="Control",
            ),
            custom_contrast(
                "doubled",
                cells=(
                    CellWeight((("group", "Walking"),), 2.0),
                    CellWeight((("group", "Control"),), -2.0),
                ),
            ),
            custom_contrast(
                "doubled_reversed",
                cells=(
                    CellWeight((("group", "Control"),), 2.0),
                    CellWeight((("group", "Walking"),), -2.0),
                ),
            ),
        ),
    )


def test_end_to_end_custom_weights_give_the_identical_t_and_z(tmp_path: Path) -> None:
    rng = np.random.default_rng(24)
    mask_bool = mask_array()
    n_voxels = int(mask_bool.sum())
    frame = _frame()
    compiled = compile_model_strict(_pooled_weighted_spec(), frame)
    table = compiled.analysis_table
    assert compiled.is_valid, compiled.errors

    delta = rng.normal(size=(len(table), n_voxels))
    walking = np.asarray([value == "Walking" for value in table["group"]])
    delta[walking] += 1.2

    paths: dict[str, Path] = {}
    for position, row in enumerate(table.to_dict(orient="records")):
        pre = np.zeros(SHAPE)
        post = np.zeros(SHAPE)
        post[mask_bool] = delta[position]
        paths[row["map_id_pre"]] = write_nifti(
            tmp_path / f"{row['map_id_pre']}.nii.gz", pre
        )
        paths[row["map_id_post"]] = write_nifti(
            tmp_path / f"{row['map_id_post']}.nii.gz", post
        )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))

    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)
    assert result.valid_mask.all()

    canonical = result.contrast("canonical")
    doubled = result.contrast("doubled")
    reversed_ = result.contrast("doubled_reversed")

    np.testing.assert_allclose(doubled.statistic, canonical.statistic, rtol=1e-5)
    np.testing.assert_allclose(doubled.z, canonical.z, rtol=1e-5)
    np.testing.assert_allclose(doubled.effect, 2.0 * canonical.effect, rtol=1e-5)
    np.testing.assert_allclose(doubled.se, 2.0 * canonical.se, rtol=1e-5)
    np.testing.assert_allclose(reversed_.statistic, -canonical.statistic, rtol=1e-5)
    np.testing.assert_allclose(reversed_.z, -canonical.z, rtol=1e-5)
    assert result.metadata["contrast_weights"] == {
        "canonical": 1.0,
        "doubled": 2.0,
        "doubled_reversed": 2.0,
    }


def test_end_to_end_unequal_custom_weights_are_rejected(tmp_path: Path) -> None:
    """Stage 1 rejects a non-zero-sum contrast, so it never reaches the engine."""
    frame = _frame()
    spec = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        contrasts=(
            custom_contrast(
                "unequal",
                cells=(
                    CellWeight((("group", "Walking"),), 2.0),
                    CellWeight((("group", "Control"),), -1.0),
                ),
            ),
        ),
    )
    compiled = compile_model(spec, frame)
    assert not compiled.is_valid
    assert "contrast_not_zero_sum" in compiled.error_codes


# ---------------------------------------------------------------------------
# MixedLM experimental group counts end to end
# ---------------------------------------------------------------------------


def test_end_to_end_mixedlm_reports_real_group_counts(tmp_path: Path) -> None:
    rng = np.random.default_rng(25)
    mask_bool = mask_array()
    frame = _frame()
    # drop one post row -> one single-wave Control subject
    frame = frame[
        ~((frame.participant_id == SUBJECTS[0]) & (frame.session_id == POST))
    ].reset_index(drop=True)
    compiled = compile_model_strict(session_spec(), frame)
    assert compiled.cohort_counts["single_wave_subjects"] == [SUBJECTS[0]]

    table = compiled.analysis_table
    subjects = list(table["participant_id"])
    effect = {name: rng.normal(scale=1.5) for name in sorted(set(subjects))}
    paths: dict[str, Path] = {}
    for map_id in frame["map_id"]:
        subject = str(map_id).rsplit("_", 1)[0]
        paths[str(map_id)] = write_nifti(
            tmp_path / f"{map_id}.nii.gz", rng.normal(size=SHAPE) + effect[subject]
        )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    inputs = load_voxel_inputs(compiled, paths, mask)
    result = run_voxel_model(compiled, inputs)

    assert result.metadata["n_subjects_by_group"] == {"Control": 4, "Walking": 4}
    assert result.metadata["n_rows_by_group"] == {"Control": 7, "Walking": 8}
    assert result.metadata["group_variable"] == "group"
    assert result.metadata["rows_per_subject"][SUBJECTS[0]] == 1
    assert sum(result.metadata["rows_per_subject"].values()) == len(table)
