"""Focused tests for the Stage 3 custom-voxel pipeline orchestration.

Synthetic only: tiny ``4x4x4`` NIfTI maps, synthetic identifiers outside the
real study range, no real paths, no external tool.  The pTFCE step is driven
by a fake runner that records the exact argument lists; no R and no FSL are
ever launched.
"""

from __future__ import annotations

import json
import subprocess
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
    ContinuousCovariate,
    GroupingFactor,
    Identifiers,
    ModelSpec,
    RandomIntercept,
    group_contrast,
    session_contrast,
)
from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PINNED_PTFCE_VERSION,
    PTFCEConfig,
)
from neuconn_app.utils.group_voxel_pipeline import (  # noqa: E402
    FAILURE_FRACTION_POLICY,
    MAP_PATH_COLUMN,
    VoxelPipelineError,
    VoxelPlan,
    check_failure_fraction,
    compile_plan,
    estimate_workload,
    execute_plan,
    join_participant_metadata,
    load_map_manifest,
    plan_fingerprint,
    preview_plan,
    run_voxel_model_chunked,
)

PRE, POST = "ses-01", "ses-02"
SHAPE = (4, 4, 4)
AFFINE = np.eye(4)
SUBJECTS = [f"sub-{900 + n:03d}" for n in range(1, 9)]
GROUPS = ["Control", "Control", "Control", "Control",
          "Walking", "Walking", "Walking", "Walking"]


def identifiers() -> Identifiers:
    return Identifiers(
        subject="participant_id",
        session="session_id",
        map_id="map_id",
        session_pair=(PRE, POST),
    )


def grouping() -> GroupingFactor:
    return GroupingFactor(variable="group", levels=("Control", "Walking"),
                          reference="Control")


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


def manifest_frame() -> pd.DataFrame:
    rows = []
    for subject, group in zip(SUBJECTS, GROUPS):
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": subject,
                    "session_id": session,
                    "map_id": f"{subject}_{session}",
                    MAP_PATH_COLUMN: "",
                    "age": 60.0 + SUBJECTS.index(subject),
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


def write_manifest(tmp_path: Path) -> Path:
    frame = manifest_frame()
    for position, row in frame.iterrows():
        frame.loc[position, MAP_PATH_COLUMN] = str(
            write_nifti(
                tmp_path / f"{row['map_id']}.nii.gz",
                np.random.default_rng(position).normal(size=SHAPE),
            )
        )
    path = tmp_path / "manifest.tsv"
    frame.to_csv(path, sep="\t", index=False)
    return path


def delta_spec(**kwargs) -> ModelSpec:
    payload = dict(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group",),
        estimator="pooled_delta_t",
        contrasts=(group_contrast("walking_vs_control", variable="group",
                                  target="Walking", reference="Control"),),
    )
    payload.update(kwargs)
    return ModelSpec(**payload)


def build_plan(tmp_path: Path, spec: ModelSpec, **kwargs) -> VoxelPlan:
    manifest = load_map_manifest(write_manifest(tmp_path), spec)
    table = join_participant_metadata(
        manifest, participants_frame(), subject_column=spec.identifiers.subject
    )
    map_paths = {
        str(row[spec.identifiers.map_id]): str(row[MAP_PATH_COLUMN])
        for _, row in manifest.iterrows()
    }
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    payload = dict(
        spec=spec,
        analysis_table=table,
        map_paths=map_paths,
        mask_path=str(mask),
        output_dir=str(tmp_path / "derivatives" / "run"),
        allowed_root=str(tmp_path / "derivatives"),
        inference=spec.inference,
        alpha=spec.alpha,
    )
    if spec.estimator == "mixedlm":
        # Every MixedLM run is gated.  The gate itself (default OFF, refusal
        # without an explicit acknowledgement) is tested in
        # tests/test_group_voxel_stage4.py; these tests exercise the
        # estimator, so the acknowledgement is supplied here.
        payload.setdefault("research_acknowledged", True)
    payload.update(kwargs)
    return VoxelPlan(**payload)


class FakeRunner:
    """Records commands and emulates ``smoothest`` + ``Rscript``."""

    SMOOTHEST_OUTPUT = "DLH 0.0415231\nVOLUME 292019\nRESELS 111.183\n"

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        command = [str(item) for item in command]
        self.commands.append(command)
        if "smoothest" in command[0]:
            return subprocess.CompletedProcess(
                command, 0, self.SMOOTHEST_OUTPUT, ""
            )
        out_dir = Path(command[4])
        out_dir.mkdir(parents=True, exist_ok=True)
        mask = np.asanyarray(nib.load(command[3]).dataobj) > 0.5
        values = np.zeros(SHAPE)
        values[mask] = np.linspace(2.0, 6.0, int(mask.sum()))
        nib.save(nib.Nifti1Image(values.astype(np.float32), AFFINE),
                 str(out_dir / "enhanced_z.nii.gz"))
        nib.save(nib.Nifti1Image(np.zeros(SHAPE, dtype=np.float32), AFFINE),
                 str(out_dir / "enhanced_p.nii.gz"))
        summary = "\n".join(
            [
                "key\tvalue",
                "elapsed_seconds\t1.0",
                f"ptfce_version\t{PINNED_PTFCE_VERSION}",
                "r_version\tR version 4.4.1",
                "oro_nifti_version\t0.11.4",
                "mmand_version\t1.7.0",
                "status\tok",
                "",
            ]
        )
        (out_dir / "summary.tsv").write_text(summary, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "R log\n", "")


# ---------------------------------------------------------------------------
# Manifest + metadata join
# ---------------------------------------------------------------------------


def test_manifest_must_carry_the_declared_identifiers(tmp_path: Path) -> None:
    spec = delta_spec()
    bad = tmp_path / "bad.tsv"
    pd.DataFrame({"participant_id": ["sub-901"], "path": ["x"]}).to_csv(
        bad, sep="\t", index=False
    )
    with pytest.raises(VoxelPipelineError, match="missing column"):
        load_map_manifest(bad, spec)


def test_manifest_rejects_duplicate_map_ids(tmp_path: Path) -> None:
    spec = delta_spec()
    frame = manifest_frame()
    frame.loc[1, "map_id"] = frame.loc[0, "map_id"]
    path = tmp_path / "dup.tsv"
    frame.to_csv(path, sep="\t", index=False)
    with pytest.raises(VoxelPipelineError, match="duplicate map id"):
        load_map_manifest(path, spec)


def test_participant_metadata_is_joined_back_by_subject_id() -> None:
    spec = delta_spec()
    manifest = manifest_frame()
    merged = join_participant_metadata(
        manifest, participants_frame(), subject_column=spec.identifiers.subject
    )
    assert len(merged) == len(manifest)
    # covariates that a filtered table would have dropped are present again
    assert "sex" in merged.columns
    assert set(merged["group"]) == {"Control", "Walking"}
    # the manifest columns survive untouched
    assert list(merged[spec.identifiers.map_id]) == list(manifest[spec.identifiers.map_id])


def test_participant_join_accepts_a_subject_alias() -> None:
    spec = delta_spec()
    manifest = manifest_frame()
    participants = participants_frame().rename(columns={"participant_id": "subject_id"})
    merged = join_participant_metadata(
        manifest, participants, subject_column=spec.identifiers.subject
    )
    assert "sex" in merged.columns


def test_participant_join_refuses_duplicate_subjects() -> None:
    spec = delta_spec()
    manifest = manifest_frame()
    participants = participants_frame()
    participants = pd.concat([participants, participants.iloc[[0]]], ignore_index=True)
    with pytest.raises(VoxelPipelineError, match="duplicate subject"):
        join_participant_metadata(
            manifest, participants, subject_column=spec.identifiers.subject
        )


# ---------------------------------------------------------------------------
# Plan validation and fingerprint
# ---------------------------------------------------------------------------


def test_plan_requires_an_explicit_allowed_root_and_mask(tmp_path: Path) -> None:
    spec = delta_spec()
    manifest = load_map_manifest(write_manifest(tmp_path), spec)
    base = dict(
        spec=spec,
        analysis_table=manifest,
        map_paths={},
        mask_path=str(tmp_path / "mask.nii.gz"),
        output_dir=str(tmp_path / "d" / "run"),
        allowed_root=str(tmp_path / "d"),
        inference=spec.inference,
    )
    with pytest.raises(VoxelPipelineError, match="allowed derivatives root"):
        VoxelPlan(**{**base, "allowed_root": ""})
    with pytest.raises(VoxelPipelineError, match="mask path"):
        VoxelPlan(**{**base, "mask_path": " "})
    with pytest.raises(VoxelPipelineError, match="output directory"):
        VoxelPlan(**{**base, "output_dir": ""})


def test_plan_inference_must_match_the_spec(tmp_path: Path) -> None:
    spec = delta_spec(inference="none")
    plan = build_plan(tmp_path, spec)
    with pytest.raises(VoxelPipelineError, match="does not match the spec"):
        VoxelPlan(
            spec=spec,
            analysis_table=plan.analysis_table,
            map_paths=plan.map_paths,
            mask_path=plan.mask_path,
            output_dir=plan.output_dir,
            allowed_root=plan.allowed_root,
            inference="fdr",
        )


def test_ptfce_plan_requires_a_tool_configuration(tmp_path: Path) -> None:
    spec = delta_spec(inference="ptfce")
    manifest = load_map_manifest(write_manifest(tmp_path), spec)
    table = join_participant_metadata(
        manifest, participants_frame(), subject_column=spec.identifiers.subject
    )
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    with pytest.raises(VoxelPipelineError, match="external tool configuration"):
        VoxelPlan(
            spec=spec,
            analysis_table=table,
            map_paths={},
            mask_path=str(mask),
            output_dir=str(tmp_path / "derivatives" / "run"),
            allowed_root=str(tmp_path / "derivatives"),
            inference="ptfce",
        )


def test_plan_fingerprint_changes_with_any_configuration_change(
    tmp_path: Path,
) -> None:
    spec = delta_spec()
    plan = build_plan(tmp_path, spec)
    baseline = plan_fingerprint(plan)
    assert baseline == plan_fingerprint(build_plan(tmp_path, spec))

    other_alpha = build_plan(tmp_path, delta_spec(alpha=0.01))
    assert plan_fingerprint(other_alpha) != baseline

    other_mask = build_plan(tmp_path, spec, mask_path=str(tmp_path / "other.nii.gz"))
    assert plan_fingerprint(other_mask) != baseline

    other_output = build_plan(tmp_path, spec, output_dir=str(tmp_path / "derivatives" / "x"))
    assert plan_fingerprint(other_output) != baseline

    table = plan.analysis_table.copy()
    table.loc[0, "age"] = 99.0
    changed_cohort = VoxelPlan(
        spec=spec,
        analysis_table=table,
        map_paths=plan.map_paths,
        mask_path=plan.mask_path,
        output_dir=plan.output_dir,
        allowed_root=plan.allowed_root,
        inference=plan.inference,
        alpha=plan.alpha,
    )
    assert plan_fingerprint(changed_cohort) != baseline


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------


def test_preview_reports_cohort_design_contrasts_and_hashes(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    preview = preview_plan(plan)
    assert preview["valid"] is True
    assert preview["errors"] == []
    assert preview["plan_fingerprint"] == plan_fingerprint(plan)
    assert preview["hashes"]["model_hash"]
    assert preview["hashes"]["cohort_hash"]
    assert preview["design_columns"][0] == "intercept"
    contrast = preview["contrasts"][0]
    assert contrast["name"] == "walking_vs_control"
    assert contrast["estimable"] is True
    assert contrast["weight_map"]
    assert "Walking" in contrast["interpretation"]
    assert preview["cohort_counts"]["n_subjects"] == len(SUBJECTS)
    assert preview["response_construction"]["unit"] == "delta"
    # the one-sided pTFCE fields belong to pTFCE only; a plan without a
    # correction must not claim them
    assert "one_sided" not in preview["inference"]
    assert "two_sided_map" not in preview["inference"]
    assert "NOT a permutation correction" in preview["inference"]["correction_scope"]
    assert preview["failure_fraction_policy"] == FAILURE_FRACTION_POLICY["default"]


def test_preview_returns_compile_errors_instead_of_raising(tmp_path: Path) -> None:
    # group * session after a delta collapse is rejected by the compiler
    spec = ModelSpec(
        response_unit="delta",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        estimator="ols",
        contrasts=(group_contrast("g", variable="group", target="Walking",
                                  reference="Control"),),
    )
    plan = build_plan(tmp_path, spec)
    preview = preview_plan(plan)
    assert preview["valid"] is False
    assert preview["errors"]
    assert "session_term_in_collapsed_unit" in preview["errors"][0]["message"]


def test_preview_uses_compile_model_strict_like_execution(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    compiled = compile_plan(plan)
    preview = preview_plan(plan)
    assert preview["hashes"] == dict(compiled.hashes)
    assert preview["design_columns"] == list(compiled.design_columns)


def test_preview_reports_missing_covariates_as_an_exclusion(tmp_path: Path) -> None:
    spec = ModelSpec(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id", "age"),
        estimator="mixedlm",
        random_intercept=RandomIntercept(grouping="participant_id"),
        continuous_covariates=(ContinuousCovariate("age", temporal_scope="session"),),
        contrasts=(
            group_contrast("g", variable="group", target="Walking",
                           reference="Control"),
            session_contrast("s", variable="session_id", post=POST, pre=PRE),
        ),
    )
    plan = build_plan(tmp_path, spec)
    table = plan.analysis_table.copy()
    table.loc[table["participant_id"] == SUBJECTS[0], "age"] = np.nan
    plan = VoxelPlan(
        spec=spec,
        analysis_table=table,
        map_paths=plan.map_paths,
        mask_path=plan.mask_path,
        output_dir=plan.output_dir,
        allowed_root=plan.allowed_root,
        inference=spec.inference,
        alpha=spec.alpha,
        # every MixedLM run is gated; the gate itself is tested in
        # tests/test_group_voxel_stage4.py
        research_acknowledged=True,
    )
    preview = preview_plan(plan)
    assert preview["valid"] is True
    assert preview["exclusions"], "a subject with no age must be excluded and reported"
    assert any(
        record["subject"] == SUBJECTS[0] for record in preview["exclusions"]
    )


def test_preview_statistic_summary_distinguishes_the_df_corrected_ratio_from_t_to_z(
    tmp_path: Path,
) -> None:
    mixed = ModelSpec(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        estimator="mixedlm",
        random_intercept=RandomIntercept(grouping="participant_id"),
        contrasts=(
            group_contrast("g", variable="group", target="Walking",
                           reference="Control"),
        ),
    )
    plan = build_plan(tmp_path, mixed)
    preview = preview_plan(plan)
    assert preview["statistic"]["statistic"] == "wald_ratio_df_corrected"
    assert (
        preview["statistic"]["retained_asymptotic_statistic"]
        == "wald_ratio_asymptotic"
    )
    assert preview["statistic"]["large_sample"] is True
    assert preview["statistic"]["df"] is None
    assert "large-sample" in preview["statistic"]["label"].lower()
    assert preview["statistic"]["df_rule"] == "between_within_random_intercept"
    assert preview["statistic"]["calibration_status"] == "NOT CALIBRATED"

    pooled = preview_plan(build_plan(tmp_path, delta_spec()))
    assert pooled["statistic"]["statistic"] == "pooled_t"
    assert pooled["statistic"]["large_sample"] is False
    assert pooled["statistic"]["df"] == len(SUBJECTS) - 2


# ---------------------------------------------------------------------------
# Workload / failure policy
# ---------------------------------------------------------------------------


def test_workload_estimate_is_serial_and_honest() -> None:
    workload = estimate_workload("mixedlm", 200_000)
    assert workload["serial"] is True
    assert workload["estimated_seconds"] > 0
    assert "not interactive" in workload["note"]
    assert estimate_workload("pooled_delta_t", 1000)["estimated_seconds"] < (
        estimate_workload("mixedlm", 1000)["estimated_seconds"]
    )


def test_failure_fraction_policy_is_tighter_for_mixedlm() -> None:
    class _Result:
        estimator = "mixedlm"
        n_voxels = 100

        def __init__(self, invalid: int) -> None:
            self.failure_mask = np.zeros(100, dtype=bool)
            self.failure_mask[:invalid] = True

        def failure_counts(self):
            return {"singular_fit": int(self.failure_mask.sum())}

    assert check_failure_fraction(_Result(0))["stop"] is False
    assert check_failure_fraction(_Result(2))["warn"] is True
    assert check_failure_fraction(_Result(2))["stop"] is False
    assert check_failure_fraction(_Result(10))["stop"] is True
    assert FAILURE_FRACTION_POLICY["mixedlm"]["stop"] < (
        FAILURE_FRACTION_POLICY["default"]["stop"]
    )


# ---------------------------------------------------------------------------
# Chunked execution is deterministic
# ---------------------------------------------------------------------------


def test_chunked_execution_matches_the_unchunked_result(tmp_path: Path) -> None:
    from neuconn_app.utils.group_voxel_run import load_voxel_inputs, run_voxel_model

    plan = build_plan(tmp_path, delta_spec())
    compiled = compile_plan(plan)
    inputs = load_voxel_inputs(compiled, plan.map_paths, plan.mask_path)
    plain = run_voxel_model(compiled, inputs)
    chunked = run_voxel_model_chunked(compiled, inputs, chunk_size=2)

    np.testing.assert_array_equal(plain.valid_mask, chunked.valid_mask)
    np.testing.assert_array_equal(plain.failure_mask, chunked.failure_mask)
    for left, right in zip(plain.contrasts, chunked.contrasts):
        np.testing.assert_allclose(left.statistic, right.statistic, equal_nan=True)
        np.testing.assert_allclose(left.z, right.z, equal_nan=True)
        np.testing.assert_allclose(left.effect, right.effect, equal_nan=True)
    assert chunked.metadata["chunked"] is True
    assert chunked.metadata["n_chunks"] == 3


def _mixedlm_plan(tmp_path: Path):
    spec = ModelSpec(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        estimator="mixedlm",
        random_intercept=RandomIntercept(grouping="participant_id"),
        contrasts=(
            group_contrast("g", variable="group", target="Walking",
                           reference="Control"),
        ),
    )
    return build_plan(tmp_path, spec)


def test_chunked_metadata_recomputes_every_count_from_the_merged_masks(
    tmp_path: Path,
) -> None:
    """A failure that only appears in a LATER chunk must still be counted."""
    from neuconn_app.utils.group_voxel_run import load_voxel_inputs, run_voxel_model

    plan = _mixedlm_plan(tmp_path)
    compiled = compile_plan(plan)
    inputs = load_voxel_inputs(compiled, plan.map_paths, plan.mask_path)

    # Make the FIRST chunk perfectly healthy and the LATER chunks fail, so a
    # merge that inherited the first chunk's counts would report zero failures.
    response = inputs.response.copy()
    n_rows, n_voxels = response.shape
    rng = np.random.default_rng(17)
    subject_effect = {
        subject: rng.normal(scale=1.5)
        for subject in sorted(set(compiled.analysis_table["participant_id"]))
    }
    for voxel in range(n_voxels):
        subject_term = np.array(
            [
                subject_effect[str(value)]
                for value in compiled.analysis_table["participant_id"]
            ]
        )
        noise = rng.normal(scale=0.3, size=n_rows)
        if voxel < 2:
            # healthy: real between-subject variance
            response[:, voxel] = 1.0 + subject_term + noise
        else:
            # no between-subject variance -> singular / boundary fit
            response[:, voxel] = 1.0 + noise

    healthy = type(inputs)(
        response=response,
        baseline=inputs.baseline,
        mask=inputs.mask,
        affine=inputs.affine,
        shape=inputs.shape,
        row_map_ids=inputs.row_map_ids,
        baseline_map_ids=inputs.baseline_map_ids,
        input_hashes=inputs.input_hashes,
        nonfinite_policy=inputs.nonfinite_policy,
    )

    plain = run_voxel_model(compiled, healthy)
    chunked = run_voxel_model_chunked(compiled, healthy, chunk_size=2)

    # the later chunks really do fail, so the counts are non-trivial
    assert plain.metadata["n_invalid"] > 0
    assert plain.metadata["n_valid"] > 0

    for key in (
        "n_voxels",
        "n_valid",
        "n_invalid",
        "n_converged",
        "n_nonconverged",
        "n_singular_fit",
        "n_boundary_fit",
        "n_fit_error",
        "failure_counts",
    ):
        assert chunked.metadata[key] == plain.metadata[key], key

    # the counts are recomputed from the merged masks, not from the first chunk
    merged = chunked.failure_reasons
    assert chunked.metadata["n_converged"] == int(
        np.count_nonzero(chunked.converged_mask)
    )
    assert chunked.metadata["n_nonconverged"] == int(
        np.count_nonzero(merged["nonconverged"])
    )
    assert chunked.metadata["n_singular_fit"] == int(
        np.count_nonzero(merged["singular_fit"])
    )
    assert chunked.metadata["n_boundary_fit"] == int(
        np.count_nonzero(merged["boundary_fit"])
    )
    assert chunked.metadata["n_fit_error"] == int(
        np.count_nonzero(merged["fit_error"])
    )
    # the first chunk alone had no failures at all
    first_only = run_voxel_model(
        compiled,
        type(inputs)(
            response=response[:, :2],
            baseline=None,
            mask=inputs.mask,
            affine=inputs.affine,
            shape=inputs.shape,
            row_map_ids=inputs.row_map_ids,
            baseline_map_ids=inputs.baseline_map_ids,
            input_hashes=inputs.input_hashes,
            nonfinite_policy=inputs.nonfinite_policy,
        ),
    )
    assert first_only.metadata["n_invalid"] == 0
    assert chunked.metadata["n_invalid"] > first_only.metadata["n_invalid"]


def test_chunked_metadata_matches_the_full_run_exactly(tmp_path: Path) -> None:
    """Everything except the chunk bookkeeping keys is identical."""
    from neuconn_app.utils.group_voxel_run import load_voxel_inputs, run_voxel_model

    plan = _mixedlm_plan(tmp_path)
    compiled = compile_plan(plan)
    inputs = load_voxel_inputs(compiled, plan.map_paths, plan.mask_path)
    plain = run_voxel_model(compiled, inputs)
    chunked = run_voxel_model_chunked(compiled, inputs, chunk_size=2)

    bookkeeping = {"chunked", "chunk_size", "n_chunks"}
    assert set(chunked.metadata) - bookkeeping == set(plain.metadata)
    for key in sorted(set(plain.metadata)):
        if key in bookkeeping:
            continue
        assert chunked.metadata[key] == plain.metadata[key], key


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def test_execute_writes_a_run_and_no_inference(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    summary = execute_plan(plan)
    run_dir = Path(summary["run_dir"])
    assert (run_dir / "validation.json").exists()
    assert (run_dir / "execution_summary.json").exists()
    contrast_dir = run_dir / "model_outputs" / "walking_vs_control"
    assert (contrast_dir / "zstat.nii.gz").exists()
    assert not (contrast_dir / "q.nii.gz").exists()
    assert not (run_dir / "ptfce_outputs").exists()
    assert summary["stopped"] is False


def test_execute_fdr_writes_bh_outputs_on_valid_voxels(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    assert (contrast_dir / "p.nii.gz").exists()
    assert (contrast_dir / "q.nii.gz").exists()
    assert (contrast_dir / "fdr_significant_mask.nii.gz").exists()
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())
    assert metadata["method"].startswith("Benjamini-Hochberg")
    assert "this single map only" in metadata["correction_scope"]
    q = np.asanyarray(nib.load(str(contrast_dir / "q.nii.gz")).dataobj)
    valid = np.asanyarray(
        nib.load(str(contrast_dir / "valid_mask.nii.gz")).dataobj
    ).astype(bool)
    invalid_in_brain = mask_array() & ~valid
    # an invalid in-brain voxel keeps NaN; it is never a "not significant" 0
    assert np.all(np.isnan(q[invalid_in_brain]))


def test_execute_ptfce_uses_the_effective_mask_and_mandatory_hashes(
    tmp_path: Path,
) -> None:
    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    runner = FakeRunner()
    summary = execute_plan(plan, runner=runner)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    effective_path = contrast_dir / "ptfce_effective_mask.nii.gz"
    assert effective_path.exists()
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())
    assert metadata["input_z_hash"]
    assert metadata["model_hash"] == summary["validation"]["hashes"]["model_hash"]
    assert metadata["cohort_hash"] == summary["validation"]["hashes"]["cohort_hash"]
    assert metadata["effective_mask_voxel_count"] <= metadata["brain_mask_voxel_count"]

    # the pTFCE mask actually used is the effective mask, never the raw brain mask
    assert len(runner.commands) == 2
    smooth_command, r_command = runner.commands
    assert str(effective_path) in smooth_command
    assert str(effective_path) in r_command
    # only smoothest and Rscript were launched, never randomise
    for command in runner.commands:
        assert not any("randomise" in argument.lower() for argument in command)

    ptfce_meta = json.loads(
        (Path(summary["run_dir"]) / "ptfce_outputs" / "walking_vs_control-positive"
         / "metadata.json").read_text()
    )
    assert ptfce_meta["input_z_hash"] == metadata["input_z_hash"]
    assert ptfce_meta["model_hash"] == metadata["model_hash"]
    assert ptfce_meta["cohort_hash"] == metadata["cohort_hash"]
    assert "this map only" in ptfce_meta["resel_scope"]


def test_execute_ptfce_never_corrects_an_invalid_voxel(tmp_path: Path) -> None:
    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    runner = FakeRunner()
    summary = execute_plan(plan, runner=runner)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    effective = np.asanyarray(
        nib.load(str(contrast_dir / "ptfce_effective_mask.nii.gz")).dataobj
    ).astype(bool)
    valid = np.asanyarray(
        nib.load(str(contrast_dir / "valid_mask.nii.gz")).dataobj
    ).astype(bool)
    brain = mask_array()
    # effective == brain AND valid
    np.testing.assert_array_equal(effective, brain & valid)
    # an invalid voxel is outside the effective mask
    assert not effective[brain & ~valid].any()


def test_execute_stops_before_inference_on_a_large_failure_fraction(
    tmp_path: Path,
) -> None:
    spec = ModelSpec(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        estimator="mixedlm",
        inference="ptfce",
        random_intercept=RandomIntercept(grouping="participant_id"),
        contrasts=(
            group_contrast("g", variable="group", target="Walking",
                           reference="Control"),
        ),
    )
    plan = build_plan(
        tmp_path,
        spec,
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
        research_acknowledged=True,
    )
    # constant maps -> every voxel is a constant_response failure
    for path in plan.map_paths.values():
        write_nifti(Path(path), np.ones(SHAPE))
    runner = FakeRunner()
    with pytest.raises(VoxelPipelineError, match="failed to"):
        execute_plan(plan, runner=runner)
    assert runner.commands == []
    summary = json.loads(
        (Path(plan.output_dir) / "execution_summary.json").read_text()
    )
    assert summary["stopped"] is True
    assert summary["failure_fraction"]["stop"] is True


def test_execute_refuses_a_run_dir_outside_the_allowed_root(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    outside = VoxelPlan(
        spec=plan.spec,
        analysis_table=plan.analysis_table,
        map_paths=plan.map_paths,
        mask_path=plan.mask_path,
        output_dir=str(tmp_path / "elsewhere" / "run"),
        allowed_root=str(tmp_path / "derivatives"),
        inference=plan.inference,
        alpha=plan.alpha,
    )
    with pytest.raises(VoxelPipelineError, match="outside the allowed derivatives root"):
        execute_plan(outside)


def test_execute_refuses_an_existing_run_unless_overwrite(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    execute_plan(plan)
    with pytest.raises(VoxelPipelineError, match="already exists and is not empty"):
        execute_plan(plan)
    overwrite = VoxelPlan(
        spec=plan.spec,
        analysis_table=plan.analysis_table,
        map_paths=plan.map_paths,
        mask_path=plan.mask_path,
        output_dir=plan.output_dir,
        allowed_root=plan.allowed_root,
        inference=plan.inference,
        alpha=plan.alpha,
        overwrite=True,
    )
    execute_plan(overwrite)


# ---------------------------------------------------------------------------
# Inference metadata calibration stamp (FDR)
# ---------------------------------------------------------------------------


def test_execute_fdr_metadata_carries_the_complete_calibration_stamp(
    tmp_path: Path,
) -> None:
    """A non-MixedLM FDR map must not be readable without its caveat."""
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())

    assert metadata["estimator"] == "pooled_delta_t"
    assert metadata["calibration_status"] == "NOT CALIBRATED"
    stamp = metadata["calibration"]
    assert stamp["calibration_status"] == "NOT CALIBRATED"
    assert stamp["use_status"] == "exploratory"
    assert "NOT CALIBRATED" in stamp["labels"]
    assert "exploratory" in stamp["labels"]
    # the pooled path is not a gated combination
    assert stamp["gated_estimator"] is False
    assert stamp["gated_combination"] is False
    assert stamp["research_acknowledgement_required"] is False
    assert stamp["research_acknowledgement_given"] is None
    assert stamp["research_gate_version"]
    # the FDR payload itself is unchanged
    assert metadata["method"].startswith("Benjamini-Hochberg")
    assert metadata["z_map_file"] == "zstat.nii.gz"


def test_execute_fdr_metadata_stamps_a_gated_mixedlm_run(tmp_path: Path) -> None:
    """The gated MixedLM + FDR combination records the acknowledgement given."""
    spec = ModelSpec(
        response_unit="session",
        identifiers=identifiers(),
        grouping=grouping(),
        main_effects=("group", "session_id"),
        estimator="mixedlm",
        inference="fdr",
        random_intercept=RandomIntercept(grouping="participant_id"),
        contrasts=(
            group_contrast("g", variable="group", target="Walking",
                           reference="Control"),
        ),
    )
    plan = build_plan(tmp_path, spec, research_acknowledged=True)
    # these tiny synthetic maps produce a couple of boundary_fit voxels, which
    # would trip the MixedLM stop threshold; the override is used only so the
    # FDR metadata of a gated run can be inspected
    summary = execute_plan(plan, allow_failure_stop_override=True)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "g"
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())

    assert metadata["estimator"] == "mixedlm"
    assert metadata["calibration_status"] == "NOT CALIBRATED"
    stamp = metadata["calibration"]
    assert stamp["gated_estimator"] is True
    assert stamp["gated_combination"] is True
    assert stamp["research_acknowledgement_required"] is True
    assert stamp["research_acknowledgement_given"] is True
    assert stamp["acknowledgement_text"]
    assert metadata["z_map_statistic"] == "wald_ratio_df_corrected"


def test_ungated_fdr_metadata_does_not_claim_an_acknowledgement(
    tmp_path: Path,
) -> None:
    """An ungated estimator never claims an acknowledgement it did not need."""
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)
    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())
    assert metadata["calibration"]["research_acknowledgement_given"] is None


# ---------------------------------------------------------------------------
# Run status semantics
# ---------------------------------------------------------------------------


def _run_status(run_dir: Path) -> dict:
    return json.loads((run_dir / "status.json").read_text())


def test_run_status_is_success_when_the_inference_step_completes(tmp_path: Path) -> None:
    from neuconn_app.utils.group_voxel_run import (
        RUN_LAYOUT_VERSION,
        RUN_LIFECYCLE_VERSION,
    )

    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)
    status = _run_status(Path(summary["run_dir"]))

    assert status["status"] == "success"
    assert status["lifecycle"] == "success"
    assert status["lifecycle_version"] == RUN_LIFECYCLE_VERSION
    assert status["inference"] == "fdr"
    assert status["inference_status"] == "ok"
    assert "inference_failure_reason" not in status
    # every key the run writer produced is preserved
    assert status["run_layout_version"] == RUN_LAYOUT_VERSION
    assert status["calibration_status"] == "NOT CALIBRATED"
    assert status["model_hash"] == summary["validation"]["hashes"]["model_hash"]
    assert status["n_valid"] == summary["validation"]["n_valid_voxels"]
    assert status["n_invalid"] == summary["validation"]["n_excluded_voxels"]
    # the returned summary carries the same terminal lifecycle
    assert summary["lifecycle"] == "success"


def test_run_status_is_failed_when_the_inference_step_fails(tmp_path: Path) -> None:
    from neuconn_app.utils.group_custom_run_results import discover_custom_runs

    class _FailingSmoothest:
        """``smoothest`` exits non-zero, so the pTFCE step cannot run."""

        def __init__(self) -> None:
            self.commands: list[list[str]] = []

        def __call__(self, command, capture_output=True, text=True, check=False, env=None):
            command = [str(item) for item in command]
            self.commands.append(command)
            return subprocess.CompletedProcess(command, 1, "", "smoothest exploded")

    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    runner = _FailingSmoothest()
    with pytest.raises(VoxelPipelineError):
        execute_plan(plan, runner=runner)

    run_dir = Path(plan.output_dir)
    status = _run_status(run_dir)
    # no contrast's inference completed, so the run is `failed`, not `partial`
    assert status["status"] == "failed"
    assert status["lifecycle"] == "failed"
    assert status["inference"] == "ptfce"
    assert status["inference_status"] == "failed"
    assert "smoothest" in status["inference_failure_reason"]
    # the model outputs written before inference are still there and valid
    assert (run_dir / "model_outputs" / "walking_vs_control" / "zstat.nii.gz").exists()
    assert (run_dir / "validation.json").exists()
    # no execution summary is written for a run that did not complete
    assert not (run_dir / "execution_summary.json").exists()
    # the readback contract is unchanged: a failed run is still discoverable
    discovered = discover_custom_runs(tmp_path / "derivatives")
    assert any(Path(entry["run_dir"]) == run_dir for entry in discovered)


def test_run_status_is_refused_when_the_failure_policy_refuses_inference(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    # constant maps -> every voxel is a zero-variance failure
    for path in plan.map_paths.values():
        write_nifti(Path(path), np.ones(SHAPE))
    with pytest.raises(VoxelPipelineError, match="failed to"):
        execute_plan(plan)

    run_dir = Path(plan.output_dir)
    status = _run_status(run_dir)
    assert status["status"] == "refused"
    assert status["lifecycle"] == "refused"
    assert status["inference_status"] == "refused"
    assert status["inference_failure_reason"]
    # the refusal is still reported through the execution summary
    summary = json.loads((run_dir / "execution_summary.json").read_text())
    assert summary["stopped"] is True
    assert summary["lifecycle"] == "refused"
    # no inference output was written
    assert not (
        run_dir / "model_outputs" / "walking_vs_control" / "q.nii.gz"
    ).exists()


def test_no_run_status_is_written_when_execution_fails_before_the_write(
    tmp_path: Path,
) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    for path in plan.map_paths.values():
        write_nifti(Path(path), np.full(SHAPE, np.nan))
    with pytest.raises(VoxelPipelineError):
        execute_plan(plan)
    assert not Path(plan.output_dir).exists()


# ---------------------------------------------------------------------------
# pTFCE alpha must be the plan alpha (refused before any execution)
# ---------------------------------------------------------------------------


def test_plan_rejects_a_ptfce_config_alpha_that_differs_from_the_plan_alpha(
    tmp_path: Path,
) -> None:
    """The adapter threshold must use the alpha the model was previewed with."""
    with pytest.raises(VoxelPipelineError, match="does not match the plan alpha"):
        build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha=0.01),
        )
    # refused at construction: nothing was written and nothing was executed
    assert not (tmp_path / "derivatives" / "run").exists()


def test_plan_accepts_a_ptfce_config_alpha_equal_to_the_plan_alpha(
    tmp_path: Path,
) -> None:
    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(alpha=0.05),
    )
    assert plan.alpha == 0.05
    assert plan.ptfce_config is not None
    assert plan.ptfce_config.alpha == 0.05
    # an equal value expressed differently is still equal
    same = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(alpha=float(plan.alpha)),
    )
    assert same.ptfce_config.alpha == plan.alpha


def test_plan_rejects_a_non_numeric_or_non_finite_ptfce_config_alpha(
    tmp_path: Path,
) -> None:
    with pytest.raises(VoxelPipelineError, match="must be a number"):
        build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha="not-a-number"),
        )
    with pytest.raises(VoxelPipelineError, match="must be a number"):
        build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha=None),
        )
    with pytest.raises(VoxelPipelineError, match="must be a finite number"):
        build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha=float("nan")),
        )
    with pytest.raises(VoxelPipelineError, match="must be a finite number"):
        build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha=float("inf")),
        )


def test_execute_plan_is_never_reached_with_a_mismatched_ptfce_alpha(
    tmp_path: Path,
) -> None:
    """A mismatched configuration cannot be executed at all."""
    runner = FakeRunner()
    with pytest.raises(VoxelPipelineError, match="does not match the plan alpha"):
        plan = build_plan(
            tmp_path,
            delta_spec(inference="ptfce"),
            ptfce_config=PTFCEConfig(alpha=0.01),
            ptfce_directions=("positive",),
        )
        execute_plan(plan, runner=runner)
    assert runner.commands == []
    assert not (tmp_path / "derivatives" / "run").exists()


def _load_cli_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "group_custom_voxel_stats_phase3a",
        REPO_ROOT / "script" / "group_custom_voxel_stats.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["group_custom_voxel_stats_phase3a"] = module
    spec.loader.exec_module(module)
    return module


def _cli_argv(tmp_path: Path, tools: Path) -> list[str]:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(delta_spec(inference="ptfce").to_dict()), encoding="utf-8"
    )
    participants_path = tmp_path / "participants.tsv"
    participants_frame().to_csv(participants_path, sep="\t", index=False)
    mask = write_nifti(tmp_path / "mask.nii.gz", mask_array().astype(np.float32))
    return [
        "--spec", str(spec_path),
        "--map-manifest", str(write_manifest(tmp_path)),
        "--participants", str(participants_path),
        "--mask", str(mask),
        "--output", str(tmp_path / "derivatives" / "run"),
        "--allowed-derivatives-root", str(tmp_path / "derivatives"),
        "--external-tool-config", str(tools),
        "--dry-run",
    ]


def test_cli_external_tool_config_alpha_override_is_refused_before_execution(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An ``alpha`` key in the external tool JSON must not silently win."""
    module = _load_cli_module()
    tools = tmp_path / "tools.json"
    tools.write_text(
        json.dumps({"rscript": "Rscript", "smoothest": "smoothest", "alpha": 0.01}),
        encoding="utf-8",
    )
    assert module.main(_cli_argv(tmp_path, tools)) == module.EXIT_INVALID
    captured = capsys.readouterr()
    # refused while the plan is built, i.e. before any compile / write
    assert "INVALID PLAN" in captured.err
    assert "does not match the plan alpha" in captured.err
    assert not (tmp_path / "derivatives").exists()


def test_cli_external_tool_config_without_an_alpha_uses_the_spec_alpha(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No override means no mismatch: the dry run still succeeds."""
    module = _load_cli_module()
    tools = tmp_path / "tools.json"
    tools.write_text(
        json.dumps({"rscript": "Rscript", "smoothest": "smoothest"}),
        encoding="utf-8",
    )
    assert module.main(_cli_argv(tmp_path, tools)) == module.EXIT_OK
    captured = capsys.readouterr()
    assert "INVALID PLAN" not in captured.err
    assert not (tmp_path / "derivatives" / "run").exists()


# ---------------------------------------------------------------------------
# Sidedness metadata: the one-sided pTFCE fields are pTFCE-only
# ---------------------------------------------------------------------------


def test_fdr_metadata_never_claims_the_one_sided_ptfce_fields(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    preview = preview_plan(plan)
    assert preview["inference"]["method"] == "fdr"
    assert "one_sided" not in preview["inference"]
    assert "two_sided_map" not in preview["inference"]
    assert preview["inference"]["p_value_sidedness"] == "two-sided"

    summary = execute_plan(plan)
    assert "one_sided" not in summary["inference"]
    assert "two_sided_map" not in summary["inference"]
    assert summary["inference"]["p_value_sidedness"] == "two-sided"

    validation = json.loads((Path(summary["run_dir"]) / "validation.json").read_text())
    extra_inference = validation["extra"]["inference"]
    assert "one_sided" not in extra_inference
    assert "two_sided_map" not in extra_inference

    contrast_dir = Path(summary["run_dir"]) / "model_outputs" / "walking_vs_control"
    metadata = json.loads((contrast_dir / "inference_metadata.json").read_text())
    assert "one_sided" not in metadata
    assert "two_sided_map" not in metadata
    # the FDR payload still states its own two-sided p definition
    assert "two-sided" in metadata["p_value_definition"]


def test_ptfce_metadata_still_declares_the_one_sided_contract(tmp_path: Path) -> None:
    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    preview = preview_plan(plan)
    assert preview["inference"]["method"] == "ptfce"
    assert preview["inference"]["one_sided"] is True
    assert preview["inference"]["two_sided_map"] is False

    summary = execute_plan(plan, runner=FakeRunner())
    assert summary["inference"]["one_sided"] is True
    assert summary["inference"]["two_sided_map"] is False
    ptfce_meta = json.loads(
        (Path(summary["run_dir"]) / "ptfce_outputs" / "walking_vs_control-positive"
         / "metadata.json").read_text()
    )
    assert ptfce_meta["one_sided"] is True
    assert ptfce_meta["two_sided_map"] is False


def test_an_uncorrected_run_declares_no_sidedness_fields(tmp_path: Path) -> None:
    plan = build_plan(tmp_path, delta_spec())
    preview = preview_plan(plan)
    assert preview["inference"]["method"] == "none"
    assert "one_sided" not in preview["inference"]
    assert "two_sided_map" not in preview["inference"]
    assert "p_value_sidedness" not in preview["inference"]


# ---------------------------------------------------------------------------
# Recording the inference status is an annotation: it never changes the outcome
# ---------------------------------------------------------------------------


def test_a_status_write_failure_after_completed_inference_does_not_fail_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A completed run must not be reported as failed because the annotation failed."""
    from neuconn_app.utils import group_voxel_pipeline as pipeline

    attempts: list[dict] = []

    def _boom(*_args, **kwargs):
        attempts.append(kwargs)
        raise OSError("status.json is not writable")

    monkeypatch.setattr(pipeline, "_record_inference_status", _boom)

    plan = build_plan(tmp_path, delta_spec(inference="fdr"))
    summary = execute_plan(plan)  # must not raise

    run_dir = Path(summary["run_dir"])
    assert summary["contrasts"]
    assert (run_dir / "execution_summary.json").exists()
    # the annotation really was attempted on the success path …
    assert len(attempts) == 1
    assert attempts[0]["inference_status"] == "ok"
    # … and its failure left the writer's `running` payload untouched, which
    # reads back as an unconfirmed run rather than as a silent success
    status = json.loads((run_dir / "status.json").read_text())
    assert status["status"] == "running"
    assert status["lifecycle"] == "running"
    assert "inference_status" not in status
    # and the read-only classifier agrees: completion is not confirmed
    from neuconn_app.utils.group_voxel_run import classify_run_lifecycle

    classification = classify_run_lifecycle(run_dir)
    assert classification["complete"] is False
    assert classification["lifecycle"] == "running"


def test_a_status_write_failure_does_not_mask_an_inference_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original inference error must still be the one that propagates."""
    from neuconn_app.utils import group_voxel_pipeline as pipeline

    class _FailingSmoothest:
        def __init__(self) -> None:
            self.commands: list[list[str]] = []

        def __call__(self, command, capture_output=True, text=True, check=False, env=None):
            command = [str(item) for item in command]
            self.commands.append(command)
            return subprocess.CompletedProcess(command, 1, "", "smoothest exploded")

    attempts: list[dict] = []

    def _boom(*_args, **kwargs):
        attempts.append(kwargs)
        raise OSError("status.json is not writable")

    monkeypatch.setattr(pipeline, "_record_inference_status", _boom)

    plan = build_plan(
        tmp_path,
        delta_spec(inference="ptfce"),
        ptfce_config=PTFCEConfig(),
        ptfce_directions=("positive",),
    )
    with pytest.raises(VoxelPipelineError, match="smoothest"):
        execute_plan(plan, runner=_FailingSmoothest())
    # the annotation was attempted, and its failure did not replace the
    # original inference error
    assert len(attempts) == 1
    assert attempts[0]["inference_status"] == "failed"
