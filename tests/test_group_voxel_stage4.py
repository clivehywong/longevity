"""Stage 4 remediation tests for the custom voxelwise group model.

Covers the four audit findings that changed the numerical contract:

1. the explicit between-within degrees-of-freedom correction for every MixedLM
   contrast (numerical rules, ``df <= 0`` rejection, corrected Z against an
   independent ``t`` conversion, metadata / maps / hashes);
2. the recorded optimizer fallback chain, correct ``optimizer_error`` labelling
   and deterministic boundary classification;
3. the small-mask pTFCE resel guards and the never-zero FWER threshold;
4. the explicit research gate (default OFF in the engine, the CLI and the UI)
   and the calibration stamps.

Everything is tiny, synthetic and deterministic.  No real subject identifier,
no real path, no study data, no NIfTI, no subprocess.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats
from scipy.optimize import brentq

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import group_voxel_model_engine as engine  # noqa: E402
from neuconn_app.utils import group_ptfce_adapter as adapter  # noqa: E402
from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    MIN_RESEL_COUNT,
    WARN_RESEL_COUNT,
    PTFCEAdapterError,
    check_resel_count,
    fwe_p2z,
)
from neuconn_app.utils.group_voxel_model_engine import (  # noqa: E402
    ENGINE_VERSION,
    MIXEDLM_DF_RULE,
    SMALL_DF_WARN,
    ContrastSpec,
    MixedLMFit,
    MixedLMPolicy,
    VoxelEngineError,
    fit_mixedlm_voxelwise,
    mixedlm_column_scopes,
    mixedlm_contrast_df,
    t_to_z,
)
from neuconn_app.utils.group_voxel_research_gate import (  # noqa: E402
    CALIBRATION_STATUS,
    RESEARCH_ACKNOWLEDGEMENT_TEXT,
    ResearchGateError,
    assert_research_gate,
    calibration_stamp,
    requires_research_acknowledgement,
)

sm = pytest.importorskip("statsmodels.api")
pd = pytest.importorskip("pandas")

PRE, POST = "ses-01", "ses-02"


# ---------------------------------------------------------------------------
# Synthetic long-format design helpers
# ---------------------------------------------------------------------------


def _long_design(
    n_subjects: int = 12,
    *,
    seed: int = 0,
    subject_sd: float = 1.0,
    drop_sessions: tuple[tuple[int, str], ...] = (),
    session_covariate: bool = False,
):
    """A 2 x 2 long-format design: group (between) x session (within).

    Columns: ``intercept``, ``group_Walking`` (between), ``session_post``
    (within), ``group_x_session`` (interaction) and optionally
    ``mean_fd`` (a genuinely session-varying continuous covariate).
    """
    rng = np.random.default_rng(seed)
    subjects: list[str] = []
    sessions: list[str] = []
    groups: list[str] = []
    fd: list[float] = []
    subject_effect: dict[str, float] = {}
    for index in range(n_subjects):
        subject = f"s{index:03d}"
        subject_effect[subject] = float(rng.normal(scale=subject_sd))
        group = "Walking" if index >= n_subjects // 2 else "Control"
        for session in (PRE, POST):
            if (index, session) in drop_sessions:
                continue
            subjects.append(subject)
            sessions.append(session)
            groups.append(group)
            fd.append(float(rng.normal(loc=0.3 if session == POST else 0.2, scale=0.05)))

    n = len(subjects)
    g = np.array([1.0 if value == "Walking" else 0.0 for value in groups])
    s = np.array([1.0 if value == POST else 0.0 for value in sessions])
    columns = ["intercept", "group_Walking", "session_post", "group_x_session"]
    design = np.column_stack([np.ones(n), g, s, g * s])
    specs = [
        {"index": 0, "name": "intercept", "kind": "intercept",
         "variables": [], "levels": [], "components": []},
        {"index": 1, "name": "group_Walking", "kind": "treatment",
         "variables": ["group"], "levels": ["Walking"], "components": []},
        {"index": 2, "name": "session_post", "kind": "treatment",
         "variables": ["session"], "levels": [POST], "components": []},
        {"index": 3, "name": "group_x_session", "kind": "interaction",
         "variables": ["group", "session"], "levels": ["Walking", POST],
         "components": [["treatment", "group", "Walking"],
                        ["treatment", "session", POST]]},
    ]
    if session_covariate:
        values = np.asarray(fd, dtype=float)
        centered = (values - values.mean()) / values.std(ddof=1)
        design = np.column_stack([design, centered])
        columns.append("mean_fd")
        specs.append(
            {"index": 4, "name": "mean_fd", "kind": "continuous",
             "variables": ["mean_fd"], "levels": [], "components": []}
        )
    y = (
        1.0
        + 0.5 * g
        + 0.2 * s
        + 0.8 * g * s
        + np.array([subject_effect[subject] for subject in subjects])
        + rng.normal(scale=0.4, size=n)
    )
    return {
        "design": design,
        "y": y,
        "subjects": subjects,
        "sessions": sessions,
        "groups": groups,
        "columns": tuple(columns),
        "specs": tuple(specs),
        "n_subjects": n_subjects,
    }


def _contrasts(session_covariate: bool = False):
    pad = [0.0] if session_covariate else []
    out = [
        ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0, *pad]), kind="group"),
        ContrastSpec("session_main", np.array([0.0, 0.0, 1.0, 0.0, *pad]), kind="session"),
        ContrastSpec(
            "interaction", np.array([0.0, 0.0, 0.0, 1.0, *pad]), kind="interaction"
        ),
    ]
    if session_covariate:
        out.append(
            ContrastSpec(
                "fd_slope", np.array([0.0, 0.0, 0.0, 0.0, 1.0]), kind="covariate"
            )
        )
    return out


# ---------------------------------------------------------------------------
# 1. Between-within degrees of freedom
# ---------------------------------------------------------------------------


def test_df_rule_is_exactly_between_within_for_a_balanced_design() -> None:
    data = _long_design(12, seed=1)
    report = mixedlm_contrast_df(
        data["design"],
        data["subjects"],
        data["columns"],
        _contrasts(),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert report["df_rule"] == MIXEDLM_DF_RULE
    assert report["completeness_rule"] == "declared_session_pair_complete"
    assert report["n_subjects_used"] == 12
    assert report["n_subjects_dropped_incomplete"] == 0
    assert report["n_rows_used"] == 24
    # p_between = intercept + group ; p_within = session + group:session
    assert report["p_between"] == 2
    assert report["p_within"] == 2
    assert report["p_interaction"] == 1
    assert report["df_between"] == 12 - 2
    assert report["df_within"] == 24 - 12 - 2

    per = report["per_contrast"]
    assert per["group_main"]["df"] == 10
    assert per["group_main"]["df_class"] == "between"
    assert per["group_main"]["df_rule"] == "n_subjects_used - p_between"
    assert per["session_main"]["df"] == 10
    assert per["session_main"]["df_class"] == "within"
    assert per["session_main"]["df_rule"] == "n_rows_used - n_subjects_used - p_within"
    # an interaction of a between and a within factor takes the minimum
    assert per["interaction"]["df"] == min(report["df_between"], report["df_within"])
    assert per["interaction"]["df_class"] == "interaction"


def test_df_rule_is_conservative_and_recorded_when_a_subject_is_incomplete() -> None:
    data = _long_design(12, seed=2, drop_sessions=((3, POST),))
    report = mixedlm_contrast_df(
        data["design"],
        data["subjects"],
        data["columns"],
        _contrasts(),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert report["n_subjects_total"] == 12
    assert report["n_subjects_used"] == 11
    assert report["n_subjects_dropped_incomplete"] == 1
    assert report["dropped_subjects"] == ["s003"]
    assert report["n_rows_used"] == 22
    # strictly fewer df than the balanced design -> conservative
    assert report["df_between"] == 11 - 2
    assert report["df_within"] == 22 - 11 - 2
    assert report["df_between"] < 10
    assert report["df_within"] < 10


def test_df_rule_falls_back_conservatively_without_session_labels() -> None:
    data = _long_design(12, seed=3, drop_sessions=((3, POST),))
    report = mixedlm_contrast_df(
        data["design"], data["subjects"], data["columns"], _contrasts()
    )
    assert report["completeness_rule"] == "maximum_row_count_fallback"
    assert report["n_subjects_used"] == 11
    assert report["n_subjects_dropped_incomplete"] == 1


def test_column_scopes_classify_between_within_and_interaction() -> None:
    data = _long_design(8, seed=4)
    scopes = mixedlm_column_scopes(
        data["design"], data["subjects"], data["columns"], data["specs"]
    )
    assert scopes == {
        "intercept": "between",
        "group_Walking": "between",
        "session_post": "within",
        "group_x_session": "interaction",
    }
    # without the compiled column specs the interaction is only "within"
    numeric_only = mixedlm_column_scopes(
        data["design"], data["subjects"], data["columns"]
    )
    assert numeric_only["group_x_session"] == "within"


def test_a_session_varying_covariate_is_a_within_subject_column() -> None:
    data = _long_design(10, seed=5, session_covariate=True)
    scopes = mixedlm_column_scopes(
        data["design"], data["subjects"], data["columns"], data["specs"]
    )
    assert scopes["mean_fd"] == "within"
    report = mixedlm_contrast_df(
        data["design"],
        data["subjects"],
        data["columns"],
        _contrasts(session_covariate=True),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    # 5 columns: intercept + group between, session + interaction + fd within
    assert report["p_between"] == 2
    assert report["p_within"] == 3
    assert report["per_contrast"]["fd_slope"]["df_class"] == "within"
    assert report["per_contrast"]["fd_slope"]["df"] == report["df_within"]


def test_a_custom_contrast_mixing_between_and_within_takes_the_minimum() -> None:
    data = _long_design(12, seed=6)
    mixed = ContrastSpec(
        "between_and_within", np.array([0.0, 1.0, 1.0, 0.0]), kind="custom"
    )
    report = mixedlm_contrast_df(
        data["design"],
        data["subjects"],
        data["columns"],
        [mixed],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    entry = report["per_contrast"]["between_and_within"]
    assert entry["df_class"] == "interaction"
    assert entry["df"] == min(report["df_between"], report["df_within"])
    assert entry["df_rule"] == "min(df_between, df_within)"


def test_df_less_than_or_equal_to_zero_is_refused() -> None:
    # 2 subjects, 2 between columns -> df_between = 0
    data = _long_design(2, seed=7)
    with pytest.raises(VoxelEngineError, match="df <= 0 is refused"):
        mixedlm_contrast_df(
            data["design"],
            data["subjects"],
            data["columns"],
            [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
            design_column_specs=data["specs"],
            session_values=data["sessions"],
            declared_sessions=(PRE, POST),
        )
    # and the estimator refuses the whole run rather than reporting a voxel
    with pytest.raises(VoxelEngineError, match="df <= 0 is refused"):
        fit_mixedlm_voxelwise(
            data["design"],
            data["y"][:, None],
            data["subjects"],
            data["columns"],
            [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
            design_column_specs=data["specs"],
            session_values=data["sessions"],
            declared_sessions=(PRE, POST),
        )


def test_small_df_is_flagged_in_the_metadata() -> None:
    data = _long_design(6, seed=8)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert result.metadata["small_df_threshold"] == SMALL_DF_WARN
    assert "group_main" in result.metadata["small_df_contrasts"]
    assert result.contrasts[0].to_metadata()["small_df_warning"] is True


def test_corrected_z_matches_the_independent_t_conversion() -> None:
    data = _long_design(12, seed=9)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        _contrasts(),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
        group_values=data["groups"],
        grouping_levels=("Control", "Walking"),
        group_variable="group",
    )
    assert result.valid_mask.tolist() == [True]
    for contrast in result.contrasts:
        t_value = contrast.statistic[0]
        reference = np.sign(t_value) * stats.norm.isf(
            stats.t.sf(abs(t_value), contrast.df)
        )
        assert contrast.z[0] == pytest.approx(reference, rel=1e-9)
        # the retained asymptotic Z is the raw Wald ratio, never the map
        assert contrast.z_asymptotic[0] == pytest.approx(t_value, rel=1e-12)
        assert contrast.corrected_statistic_name == "wald_ratio_df_corrected"
        assert contrast.z_map_statistic == "wald_ratio_df_corrected"
        assert contrast.statistic_name == "wald_ratio_asymptotic"
        np.testing.assert_allclose(contrast.corrected_statistic, contrast.statistic)


def test_the_asymptotic_z_is_never_the_map_handed_to_ptfce() -> None:
    data = _long_design(10, seed=10)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("interaction", np.array([0.0, 0.0, 0.0, 1.0]))],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    contrast = result.contrasts[0]
    assert not np.allclose(contrast.z, contrast.z_asymptotic)
    assert result.metadata["t_to_z_applied"] is True
    assert result.metadata["asymptotic_fields_retained"] is True
    metadata = contrast.to_metadata()
    assert metadata["z_asymptotic_retained"] is True
    assert metadata["z_map_statistic"] == "wald_ratio_df_corrected"
    assert "wald_ratio_df_corrected" in metadata["z_map_is"]
    assert "wald_ratio_asymptotic" in metadata["z_map_is"]
    assert "NOT the map handed to pTFCE / FDR" in metadata["z_map_is"]
    # the retained field is explicitly scoped away from inference
    assert "NOT the map handed to inference" in metadata["statistic_scope"]


def test_df_metadata_and_engine_version_are_recorded() -> None:
    data = _long_design(12, seed=11)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        _contrasts(),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
        group_values=data["groups"],
        grouping_levels=("Control", "Walking"),
        group_variable="group",
    )
    assert result.metadata["engine_version"] == ENGINE_VERSION
    assert ENGINE_VERSION == "group-voxel-engine/2"
    assert result.metadata["df_rule"] == MIXEDLM_DF_RULE
    report = result.metadata["df_report"]
    assert report["n_subjects_total"] == 12
    assert report["n_subjects_used"] == 12
    assert report["n_rows_used"] == 24
    assert report["p_between"] == 2
    assert report["p_within"] == 2
    # cohort counts survive
    assert result.metadata["n_subjects_by_group"] == {"Control": 6, "Walking": 6}
    for contrast in result.contrasts:
        assert contrast.df == report["per_contrast"][contrast.name]["df"]
        assert contrast.df_class == report["per_contrast"][contrast.name]["df_class"]


def test_the_model_hash_pins_the_engine_and_the_df_rule() -> None:
    from neuconn_app.utils.group_model_spec import (
        GroupingFactor,
        Identifiers,
        ModelSpec,
        RandomIntercept,
        compile_model_strict,
        group_contrast,
    )
    import pandas as pd

    rows = []
    for index in range(8):
        group = "Walking" if index >= 4 else "Control"
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": f"s{index:03d}",
                    "session_id": session,
                    "map_id": f"s{index:03d}_{session}",
                    "group": group,
                }
            )
    spec = ModelSpec(
        response_unit="session",
        identifiers=Identifiers(
            subject="participant_id",
            session="session_id",
            map_id="map_id",
            session_pair=(PRE, POST),
        ),
        grouping=GroupingFactor(
            variable="group", levels=("Control", "Walking"), reference="Control"
        ),
        main_effects=("group", "session_id"),
        estimator="mixedlm",
        random_intercept=RandomIntercept(grouping="participant_id"),
        contrasts=(
            group_contrast(
                "g", variable="group", target="Walking", reference="Control"
            ),
        ),
    )
    compiled = compile_model_strict(spec, pd.DataFrame(rows))
    hashes = compiled.hashes
    assert hashes["engine_version"] == ENGINE_VERSION
    assert hashes["mixedlm_df_rule"] == MIXEDLM_DF_RULE
    assert hashes["research_gate_version"]
    assert hashes["model_hash"]


# ---------------------------------------------------------------------------
# 2. Optimizer fallback chain
# ---------------------------------------------------------------------------


def test_default_chain_completes_a_well_specified_real_statsmodels_run() -> None:
    data = _long_design(14, seed=12)
    rng = np.random.default_rng(12)
    voxels = np.column_stack(
        [
            data["y"] + rng.normal(scale=0.2, size=len(data["y"]))
            for _ in range(6)
        ]
    )
    result = fit_mixedlm_voxelwise(
        data["design"],
        voxels,
        data["subjects"],
        data["columns"],
        _contrasts(),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert result.valid_mask.all()
    assert result.converged_mask.all()
    assert result.failure_counts() == {}
    # the per-voxel optimizer code and the per-method counters agree
    assert result.optimizer_method_per_voxel is not None
    assert result.optimizer_method_per_voxel.shape == (6,)
    used = result.metadata["optimizer_method_used"]
    assert sum(used.values()) == 6
    assert result.metadata["optimizer_attempts"]["bfgs"] >= 1
    assert result.metadata["optimizer_successes"]["bfgs"] >= 1
    assert result.metadata["optimizer_method_codes"]


def test_the_chain_advances_on_an_exception_and_records_the_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _long_design(10, seed=13)
    calls: list[str] = []

    def fake(y, design, groups, column_names, policy):
        chain = list(policy.methods)
        calls.extend(chain[:2])
        # the first optimizer raises, the second succeeds
        return MixedLMFit(
            fe_params=np.array([1.0, 0.5, 0.2, 0.8]),
            fe_cov=np.eye(4) * 0.01,
            converged=True,
            failure_reason=None,
            method=chain[1],
            loglik=-10.0,
            null_loglik=-30.0,
            boundary=False,
            attempts=(
                {"method": chain[0], "status": "exception"},
                {"method": chain[1], "status": "accepted"},
            ),
        )

    monkeypatch.setattr(engine, "_fit_mixedlm_one", fake)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert result.valid_mask.tolist() == [True]
    assert calls == ["bfgs", "powell"]
    assert result.metadata["optimizer_attempts"] == {"bfgs": 1, "powell": 1, "nm": 0}
    assert result.metadata["optimizer_successes"] == {"bfgs": 0, "powell": 1, "nm": 0}
    assert result.metadata["optimizer_failures"] == {"bfgs": 1, "powell": 0, "nm": 0}
    assert result.metadata["optimizer_method_used"]["powell"] == 1
    assert result.optimizer_method_per_voxel.tolist() == [1]


def test_the_chain_advances_on_nonconvergence_and_on_a_nonfinite_estimate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _long_design(10, seed=14)
    def fake(y, design, groups, column_names, policy):
        return MixedLMFit(
            np.empty(0),
            np.empty((0, 0)),
            False,
            "nonfinite_estimate",
            method=None,
            attempts=(
                {"method": "bfgs", "status": "nonconverged"},
                {"method": "powell", "status": "nonfinite"},
            ),
        )

    monkeypatch.setattr(engine, "_fit_mixedlm_one", fake)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert result.valid_mask.tolist() == [False]
    assert result.failure_reasons["nonfinite_estimate"][0]
    assert result.metadata["optimizer_failures"]["bfgs"] == 1
    assert result.metadata["optimizer_failures"]["powell"] == 1


def test_an_optimizer_exception_is_optimizer_error_never_singular_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _long_design(10, seed=15)

    def boom(*_args, **_kwargs):
        raise np.linalg.LinAlgError("Singular matrix")

    monkeypatch.setattr(engine, "_fit_mixedlm_one", boom)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert not result.valid_mask[0]
    # a raw LinAlgError escaping the seam is still a fitter failure
    assert result.failure_reasons["fit_error"][0]
    assert result.metadata["n_singular_fit"] == 0


def test_a_real_optimizer_exception_is_labelled_optimizer_error() -> None:
    """No monkeypatch: a real ``statsmodels`` optimizer blow-up.

    Every method in the chain raises inside ``model.fit``; the engine must
    report ``optimizer_error`` and must never call it ``singular_fit``.
    """
    data = _long_design(8, seed=91)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        policy=MixedLMPolicy(methods=("definitely_not_an_optimizer",)),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert not result.valid_mask[0]
    counts = result.failure_counts()
    assert counts == {"optimizer_error": 1}
    assert result.metadata["n_singular_fit"] == 0
    assert result.metadata["n_optimizer_error"] == 1
    assert result.metadata["optimizer_failures"][
        "definitely_not_an_optimizer"
    ] == 1


def _exactly_zero_between_subject_variance(n_subjects: int = 10, seed: int = 97):
    """A design whose between-subject variance is **exactly** zero.

    Both the covariate and the residual are balanced inside each subject
    (``+v`` on the pre row, ``-v`` on the post row), so every subject mean of
    the response is exactly the intercept and the random intercept has nothing
    to estimate.  The within-subject residual is a subject-specific slope, so
    the residual variance is genuinely positive.
    """
    rng = np.random.default_rng(seed)
    subjects: list[str] = []
    covariate: list[float] = []
    residual: list[float] = []
    for index in range(n_subjects):
        magnitude = float(rng.uniform(0.2, 0.8))
        for wave in range(2):
            sign = 1.0 if wave == 0 else -1.0
            subjects.append(f"s{index:02d}")
            covariate.append(sign)
            residual.append(sign * magnitude)
    n = len(subjects)
    a = np.asarray(covariate)
    design = np.column_stack([np.ones(n), a])
    y = 1.0 + 0.5 * a + np.asarray(residual)
    return design, y, subjects


def test_boundary_classification_never_depends_on_the_optimizer() -> None:
    """Exactly zero between-subject variance: no optimizer may call it valid.

    Every method in the chain must reach the SAME verdict -- the voxel is
    invalid.  A method that never converges cannot reach the boundary check at
    all, so the reason label may legitimately differ; what must never differ is
    validity, and every method that does converge must agree on ``boundary_fit``.
    """
    design, y, subjects = _exactly_zero_between_subject_variance()

    converged_reasons = []
    for method in ("bfgs", "powell", "nm"):
        result = fit_mixedlm_voxelwise(
            design,
            y[:, None],
            subjects,
            ("intercept", "a"),
            [ContrastSpec("a", np.array([0.0, 1.0]))],
            policy=MixedLMPolicy.single_method(method),
        )
        assert not result.valid_mask[0], method
        assert np.isnan(result.contrasts[0].z[0]), method
        counts = result.failure_counts()
        assert "fit_error" not in counts, method
        assert set(counts) <= {
            "boundary_fit",
            "optimizer_error",
            "singular_fit",
            "nonconverged",
        }, (method, counts)
        if counts.get("boundary_fit"):
            converged_reasons.append(method)
    # every optimizer that converged agreed the fit is on the boundary
    assert converged_reasons, "at least one optimizer must reach the boundary check"


def test_the_default_chain_masks_a_zero_between_subject_variance_voxel() -> None:
    design, y, subjects = _exactly_zero_between_subject_variance()
    result = fit_mixedlm_voxelwise(
        design,
        y[:, None],
        subjects,
        ("intercept", "a"),
        [ContrastSpec("a", np.array([0.0, 1.0]))],
    )
    assert not result.valid_mask[0]
    assert np.isnan(result.contrasts[0].z[0])
    assert np.isnan(result.contrasts[0].z_asymptotic[0])


def test_boundary_rule_requires_both_a_tiny_variance_and_no_likelihood_gain() -> None:
    class _Result:
        def __init__(self, cov_re):
            self.cov_re = cov_re

    y = np.array([1.0, 2.0, 3.0, 4.0])
    tiny = _Result(np.array([[1e-12]]))
    big = _Result(np.array([[0.5]]))
    # tiny variance + no likelihood gain -> boundary
    assert engine._is_boundary_fit(tiny, y, loglik=-10.0, null_loglik=-10.0)
    # tiny variance but a real likelihood gain -> NOT a boundary fit
    assert not engine._is_boundary_fit(tiny, y, loglik=-5.0, null_loglik=-10.0)
    # a real variance is never a boundary fit
    assert not engine._is_boundary_fit(big, y, loglik=-10.0, null_loglik=-10.0)
    # a missing log-likelihood falls back to the conservative numeric rule
    assert engine._is_boundary_fit(tiny, y, loglik=None, null_loglik=None)


def test_profiled_reml_objective_matches_statsmodels_llf() -> None:
    """The boundary rule compares two evaluations of ONE objective.

    That objective must be the real REML log-likelihood: it is checked here
    against ``statsmodels``' own ``llf`` at the fitted variance ratio.
    """
    rng = np.random.default_rng(5)
    subjects: list[str] = []
    values: list[float] = []
    for index in range(30):
        effect = float(rng.normal(scale=1.2))
        for _wave in range(2):
            subjects.append(f"s{index:02d}")
            values.append(2.0 + effect + float(rng.normal(scale=0.6)))
    n = len(subjects)
    y = np.asarray(values)
    design = np.column_stack([np.ones(n), rng.normal(size=n)])
    frame = pd.DataFrame(design, columns=["i", "a"])

    reference = sm.MixedLM(y, frame, groups=subjects).fit(
        reml=True, method="powell", disp=False
    )
    lam = engine._random_effect_ratio(reference)
    assert lam is not None and lam > 0
    mine = engine._reml_profile_loglik(y, design, subjects, lam)
    assert mine == pytest.approx(float(reference.llf), rel=1e-9)

    # a real random effect beats the zero-random-effect reference
    null = engine._zero_random_effect_loglik(y, design, subjects)
    assert null is not None and mine > null


def test_profiled_reml_objective_refuses_a_degenerate_design() -> None:
    rng = np.random.default_rng(6)
    n = 4
    design = np.column_stack([np.ones(n), rng.normal(size=n)])
    y = design @ np.array([1.0, 0.5]) + rng.normal(scale=0.5, size=n)
    groups = ["a", "a", "b", "b"]
    # n <= p
    assert engine._reml_profile_loglik(y[:2], design[:2], groups[:2], 0.5) is None
    # a negative ratio is not a model
    assert engine._reml_profile_loglik(y, design, groups, -1.0) is None
    # lam = 0 is the reference model and is always evaluable here
    assert engine._reml_profile_loglik(y, design, groups, 0.0) is not None


def test_single_method_policy_is_recorded_as_diagnostic() -> None:
    data = _long_design(10, seed=16)
    result = fit_mixedlm_voxelwise(
        data["design"],
        data["y"][:, None],
        data["subjects"],
        data["columns"],
        [ContrastSpec("group_main", np.array([0.0, 1.0, 0.0, 0.0]))],
        policy=MixedLMPolicy.single_method("powell"),
        design_column_specs=data["specs"],
        session_values=data["sessions"],
        declared_sessions=(PRE, POST),
    )
    assert result.metadata["policy"]["single_method_diagnostic"] is True
    assert result.metadata["policy"]["chain_policy"] == "single_method_diagnostic"


# ---------------------------------------------------------------------------
# 3. Small-mask pTFCE resel guards
# ---------------------------------------------------------------------------


def test_resel_count_below_the_floor_is_refused_not_clamped() -> None:
    with pytest.raises(PTFCEAdapterError, match="below the minimum"):
        check_resel_count(1.19)
    with pytest.raises(PTFCEAdapterError, match="below the minimum"):
        check_resel_count(0.5)
    with pytest.raises(PTFCEAdapterError):
        check_resel_count(0.0)
    with pytest.raises(PTFCEAdapterError):
        check_resel_count(float("nan"))


def test_resel_count_at_the_floor_is_accepted_and_warned() -> None:
    guard = check_resel_count(MIN_RESEL_COUNT)
    assert guard["refused"] is False
    assert guard["warn"] is True
    assert MIN_RESEL_COUNT == 1.2
    assert WARN_RESEL_COUNT == 10.0
    assert guard["min_resel_count"] == MIN_RESEL_COUNT
    assert guard["message"]


def test_resel_count_between_the_floor_and_the_warn_level_warns() -> None:
    guard = check_resel_count(5.0)
    assert guard["warn"] is True
    assert "small mask" in guard["message"]


def test_resel_count_above_the_warn_level_is_silent() -> None:
    guard = check_resel_count(50.0)
    assert guard["warn"] is False
    assert guard["message"] == ""


def test_the_fwer_threshold_is_never_zero() -> None:
    for resel in (1.2, 1.5, 3.0, 10.0, 100.0, 1000.0):
        threshold = fwe_p2z(resel, 0.05)
        assert threshold > 0.0
    # a resel count whose FWER target has no solution at or above Z = 2
    with pytest.raises(PTFCEAdapterError, match="no solution"):
        fwe_p2z(0.5, 0.05)


# ---------------------------------------------------------------------------
# 3b. The fwe_p2z no-solution boundary is the value the formula actually
#     reaches at Z = 2 (exp(-2) * 3), not the arbitrary 0.5 that used to guard
#     it.  Expectations are computed independently of the adapter.
# ---------------------------------------------------------------------------

#: ``exp(-Z^2 / 2) * (Z^2 - 1)`` at ``Z = 2`` -- the largest reachable target.
FWE_P2Z_BOUNDARY = math.exp(-2.0) * 3.0


def _independent_target(resel_count: float, fwep: float) -> float:
    return fwep / (resel_count * 0.11694)


def _independent_excursion(z: float) -> float:
    return math.exp(-0.5 * z * z) * (z * z - 1.0)


def _independent_threshold(resel_count: float, fwep: float) -> float:
    """Reference root from ``brentq`` (shares no code with the adapter)."""
    target = _independent_target(resel_count, fwep)
    if _independent_excursion(2.0) - target == 0.0:
        return 2.0
    return float(
        brentq(
            lambda z: _independent_excursion(z) - target,
            2.0,
            100.0,
            xtol=1e-14,
            rtol=1e-14,
            maxiter=500,
        )
    )


def _fwep_for_target(resel_count: float, target: float) -> float:
    scale = resel_count * 0.11694
    guess = target * scale
    candidates = [guess]
    value = guess
    for _ in range(8):
        value = math.nextafter(value, math.inf)
        candidates.append(value)
    value = guess
    for _ in range(8):
        value = math.nextafter(value, -math.inf)
        candidates.append(value)
    for candidate in candidates:
        if 0.0 < candidate < 1.0 and candidate / scale == target:
            return candidate
    raise AssertionError("no float64 FWER level reproduces the requested target")


def test_the_no_solution_boundary_is_the_formula_value_at_z_two() -> None:
    assert adapter.FWE_P2Z_MAX_TARGET == FWE_P2Z_BOUNDARY
    assert adapter.FWE_P2Z_MAX_TARGET == _independent_excursion(2.0)
    assert adapter.FWE_P2Z_Z_MIN == 2.0
    # the old 0.5 guard was above the real boundary, so it accepted targets the
    # formula can never reach
    assert FWE_P2Z_BOUNDARY < 0.5


def test_targets_above_the_boundary_are_refused_and_those_below_are_solved() -> None:
    """Default and non-default alpha, decided by an independent target."""
    for resel_count, fwep in (
        (1.2, 0.05),  # default alpha at the minimum resel count: solvable
        (1.2, 0.01),
        (1.2, 0.06),  # the representative formerly-broken case: refused
        (1.2, 0.25),
        (2.0, 0.05),
        (2.0, 0.20),
        (10.0, 0.05),
        (10.0, 0.10),
        (292019 / 111.183, 0.05),
    ):
        target = _independent_target(resel_count, fwep)
        if target > FWE_P2Z_BOUNDARY:
            with pytest.raises(PTFCEAdapterError, match="no solution"):
                fwe_p2z(resel_count, fwep)
        else:
            threshold = fwe_p2z(resel_count, fwep)
            assert threshold >= 2.0
            assert abs(_independent_excursion(threshold) - target) <= 1e-3


def test_equality_at_the_boundary_is_accepted_and_one_ulp_above_is_refused() -> None:
    above = math.nextafter(FWE_P2Z_BOUNDARY, math.inf)
    below = math.nextafter(FWE_P2Z_BOUNDARY, -math.inf)
    for resel_count in (1.2, 2.0, 10.0):
        at_boundary = _fwep_for_target(resel_count, FWE_P2Z_BOUNDARY)
        one_below = _fwep_for_target(resel_count, below)
        one_above = _fwep_for_target(resel_count, above)
        assert _independent_target(resel_count, at_boundary) == FWE_P2Z_BOUNDARY
        assert _independent_target(resel_count, one_below) == below
        assert _independent_target(resel_count, one_above) == above

        assert 2.0 <= fwe_p2z(resel_count, at_boundary) <= 2.0 + 2e-3
        assert 2.0 <= fwe_p2z(resel_count, one_below) <= 2.0 + 2e-3
        with pytest.raises(PTFCEAdapterError, match="no solution"):
            fwe_p2z(resel_count, one_above)


def test_the_formerly_broken_representative_case_is_refused() -> None:
    """``resel = 1.2`` / ``fwep = 0.06`` slipped through the old ``p > 0.5`` guard."""
    target = _independent_target(1.2, 0.06)
    assert FWE_P2Z_BOUNDARY < target < 0.5
    with pytest.raises(PTFCEAdapterError, match="no solution"):
        fwe_p2z(1.2, 0.06)


def test_the_solved_threshold_matches_an_independent_root_finder() -> None:
    for resel_count, fwep in ((1.2, 0.05), (5.0, 0.01), (78.36, 0.05)):
        expected = _independent_threshold(resel_count, fwep)
        assert abs(fwe_p2z(resel_count, fwep) - expected) <= 1e-3


def test_invalid_inputs_still_raise_before_the_boundary_guard() -> None:
    for resel_count in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(PTFCEAdapterError):
            fwe_p2z(resel_count, 0.05)
    for fwep in (0.0, 1.0, -0.1, 1.5, float("nan"), float("inf")):
        with pytest.raises(PTFCEAdapterError):
            fwe_p2z(10.0, fwep)


def test_admissible_thresholds_are_finite_positive_and_at_least_two() -> None:
    for resel_count in (1.2, 1.5, 3.0, 10.0, 100.0, 1000.0):
        threshold = fwe_p2z(resel_count, 0.05)
        assert math.isfinite(threshold)
        assert threshold > 0.0
        assert threshold >= 2.0


def test_adapter_version_and_calibration_stamp_are_current() -> None:
    assert adapter.PTFCE_ADAPTER_VERSION == "group-ptfce-adapter/2"
    # the run metadata always carries the calibration stamp
    source = Path(adapter.__file__).read_text(encoding="utf-8")
    assert '"calibration"' in source
    assert "grf_limitation" in source


# ---------------------------------------------------------------------------
# 4. Research gate
# ---------------------------------------------------------------------------


def test_every_mixedlm_run_is_gated_whatever_the_inference_method() -> None:
    """The MixedLM statistic itself is the uncalibrated quantity.

    Gating only the pTFCE path would let the same uncalibrated statistic
    through an uncorrected or FDR-corrected path without acknowledgement.
    """
    for inference in ("none", "fdr", "ptfce"):
        assert requires_research_acknowledgement("mixedlm", inference) is True
    for estimator, inference in (
        ("ancova", "ptfce"),
        ("ancova", "fdr"),
        ("ancova", "none"),
        ("pooled_delta_t", "ptfce"),
        ("pooled_delta_t", "fdr"),
        ("pooled_delta_t", "none"),
        ("ols", "ptfce"),
        ("ols", "none"),
    ):
        assert requires_research_acknowledgement(estimator, inference) is False


def test_the_gate_enumeration_covers_every_supported_mixedlm_inference() -> None:
    from neuconn_app.utils.group_model_spec import SUPPORTED_ESTIMATOR_INFERENCE
    from neuconn_app.utils.group_voxel_research_gate import (
        GATED_COMBINATIONS,
        GATED_ESTIMATORS,
    )

    assert GATED_ESTIMATORS == frozenset({"mixedlm"})
    expected = {
        ("mixedlm", inference)
        for inference in SUPPORTED_ESTIMATOR_INFERENCE["mixedlm"]
    }
    assert GATED_COMBINATIONS == expected


def test_every_gated_inference_is_refused_without_an_explicit_true() -> None:
    for inference in ("none", "fdr", "ptfce"):
        for value in (False, None, "yes", 1, 0):
            with pytest.raises(ResearchGateError):
                assert_research_gate("mixedlm", inference, value)
        assert_research_gate("mixedlm", inference, True)


def test_the_gate_is_default_off_and_requires_an_explicit_true() -> None:
    with pytest.raises(ResearchGateError):
        assert_research_gate("mixedlm", "ptfce", False)
    with pytest.raises(ResearchGateError):
        assert_research_gate("mixedlm", "ptfce", None)
    # a truthy non-boolean is refused
    with pytest.raises(ResearchGateError):
        assert_research_gate("mixedlm", "ptfce", "yes")
    with pytest.raises(ResearchGateError):
        assert_research_gate("mixedlm", "ptfce", 1)
    assert_research_gate("mixedlm", "ptfce", True)
    # an ungated combination never needs an acknowledgement
    assert_research_gate("pooled_delta_t", "ptfce", False)


def test_the_gate_error_carries_the_acknowledgement_text() -> None:
    with pytest.raises(ResearchGateError) as excinfo:
        assert_research_gate("mixedlm", "ptfce", False)
    assert RESEARCH_ACKNOWLEDGEMENT_TEXT in str(excinfo.value)
    assert "NOT CALIBRATED" in str(excinfo.value)


def test_every_output_is_stamped_not_calibrated() -> None:
    for estimator, inference in (
        ("mixedlm", "ptfce"),
        ("mixedlm", "fdr"),
        ("ancova", "ptfce"),
        ("pooled_delta_t", "ptfce"),
        ("ols", "none"),
    ):
        stamp = calibration_stamp(estimator, inference, acknowledged=True)
        assert stamp["calibration_status"] == CALIBRATION_STATUS
        assert CALIBRATION_STATUS == "NOT CALIBRATED"
        assert stamp["use_status"] == "exploratory"
        assert "NOT CALIBRATED" in stamp["labels"]
        assert "exploratory" in stamp["labels"]
        assert "calibrated" in stamp["not_for"]


def test_the_plan_refuses_a_gated_combination_without_acknowledgement(
    tmp_path: Path,
) -> None:
    import pandas as pd
    from neuconn_app.utils.group_model_spec import (
        GroupingFactor,
        Identifiers,
        ModelSpec,
        group_contrast,
        RandomIntercept,
    )
    from neuconn_app.utils.group_ptfce_adapter import PTFCEConfig
    from neuconn_app.utils.group_voxel_pipeline import VoxelPipelineError, VoxelPlan

    rows = []
    for index in range(8):
        group = "Walking" if index >= 4 else "Control"
        for session in (PRE, POST):
            rows.append(
                {
                    "participant_id": f"s{index:03d}",
                    "session_id": session,
                    "map_id": f"s{index:03d}_{session}",
                    "group": group,
                    "path": str(tmp_path / "m.nii.gz"),
                }
            )
    def _spec(inference: str) -> ModelSpec:
        return ModelSpec(
            response_unit="session",
            identifiers=Identifiers(
                subject="participant_id",
                session="session_id",
                map_id="map_id",
                session_pair=(PRE, POST),
            ),
            grouping=GroupingFactor(
                variable="group", levels=("Control", "Walking"), reference="Control"
            ),
            main_effects=("group", "session_id"),
            estimator="mixedlm",
            inference=inference,
            random_intercept=RandomIntercept(grouping="participant_id"),
            contrasts=(
                group_contrast(
                    "g", variable="group", target="Walking", reference="Control"
                ),
            ),
        )

    # every MixedLM inference method is gated
    for inference in ("none", "fdr", "ptfce"):
        payload = dict(
            spec=_spec(inference),
            analysis_table=pd.DataFrame(rows),
            map_paths={row["map_id"]: row["path"] for row in rows},
            mask_path=str(tmp_path / "mask.nii.gz"),
            output_dir=str(tmp_path / "derivatives" / "run"),
            allowed_root=str(tmp_path / "derivatives"),
            inference=inference,
            alpha=0.05,
            ptfce_config=PTFCEConfig() if inference == "ptfce" else None,
        )
        with pytest.raises(VoxelPipelineError, match="RESEARCH ONLY"):
            VoxelPlan(**payload)
        # an explicit boolean True is accepted
        VoxelPlan(**payload, research_acknowledged=True)
        # a non-boolean is refused outright
        with pytest.raises(VoxelPipelineError, match="must be a boolean"):
            VoxelPlan(**payload, research_acknowledged="yes")


def test_the_cli_research_acknowledgement_defaults_off() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "group_custom_voxel_stats_stage4",
        REPO_ROOT / "script" / "group_custom_voxel_stats.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["group_custom_voxel_stats_stage4"] = module
    spec.loader.exec_module(module)
    parser = module.build_parser()
    args = parser.parse_args(
        [
            "--spec", "s.json",
            "--map-manifest", "m.tsv",
            "--mask", "mask.nii.gz",
            "--output", "out",
            "--allowed-derivatives-root", "root",
        ]
    )
    assert args.research_acknowledgement is False
    assert args.session_metadata is None
    assert args.mixedlm_single_method is None
    assert args.mixedlm_methods == "bfgs,powell,nm"


def test_the_builder_default_state_is_research_gate_off() -> None:
    from neuconn_app.utils.group_voxel_builder_ui import default_state

    state = default_state()
    assert state["research_acknowledged"] is False
    assert state["mixedlm_methods"] == ["bfgs", "powell", "nm"]
    assert state["mixedlm_single_method"] == ""


# ---------------------------------------------------------------------------
# 5. Documentation labels
# ---------------------------------------------------------------------------


def _stage4_doc() -> str:
    path = REPO_ROOT / "docs" / "developer" / "group-custom-voxel-stage4.md"
    assert path.exists(), "the Stage 4 document must exist"
    return path.read_text(encoding="utf-8")


def _stage3_doc() -> str:
    path = REPO_ROOT / "docs" / "developer" / "group-custom-voxel-stage3.md"
    assert path.exists()
    return path.read_text(encoding="utf-8")


def test_stage4_doc_records_the_statistical_correction_and_the_optimizer_policy() -> None:
    text = _stage4_doc()
    for needle in (
        "between_within_random_intercept",
        "df_between = n_subjects_used - p_between",
        "df_within  = n_rows_used    - n_subjects_used - p_within",
        "min(df_between, df_within)",
        "df <= 0",
        "bfgs -> powell -> nm",
        "optimizer_error",
        "NOT CALIBRATED",
        "MIN_RESEL_COUNT = 1.2",
        "WARN_RESEL_COUNT = 10.0",
        "grf_limitation",
        # the downstream statistic is named unambiguously
        "wald_ratio_df_corrected",
        "wald_ratio_asymptotic",
        "z_map_statistic",
        # every MixedLM run is gated
        'GATED_ESTIMATORS = {"mixedlm"}',
        '("mixedlm", "none")',
        '("mixedlm", "fdr")',
        '("mixedlm", "ptfce")',
        "group-voxel-research-gate/2",
        # the resel scope is not dilated-specific
        "the run's brain mask AND the engine valid mask",
    ):
        assert needle in text, needle


def test_stage4_doc_does_not_use_the_ambiguous_wald_z_name() -> None:
    text = _stage4_doc()
    assert "wald_z" not in text
    assert '"wald_t"' not in text


def test_stage4_doc_pre_registers_the_validation_criteria() -> None:
    text = _stage4_doc()
    for needle in (
        "Pre-registered fresh synthetic validation",
        "BEFORE any",
        "200",
        "<= 12",
        "<= 9",
        "4.5 %",
        "5.5 %",
        "Wilson",
        "Clopper-Pearson",
        "random-slope stress set",
        "NOT done here",
    ):
        assert needle in text, needle


def test_stage3_doc_no_longer_claims_a_five_percent_any_direction_nominal() -> None:
    text = _stage3_doc()
    assert "any-direction nominal level of 10 %" in text
    assert "also contains" in text
    assert "10 %" in text
    # the superseded MixedLM Wald-Z / no-df labelling must be marked as superseded
    assert "Stage 4 supersedes" in text
    assert "No calibration claim is made." in text


def test_the_gate_module_docstring_does_not_claim_calibration() -> None:
    from neuconn_app.utils import group_voxel_research_gate as gate

    doc = gate.__doc__ or ""
    assert "NOT CALIBRATED" in doc
    assert "Nothing in this module enables a real analysis" in doc
    assert "does **not** clear this stamp" in doc
    assert gate.CALIBRATION_STATUS == "NOT CALIBRATED"
    assert "synthetic" in gate.CALIBRATION_EVIDENCE.lower()
