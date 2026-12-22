"""Focused tests for the generic BH-FDR-on-valid-voxels module (Stage 3).

Everything is synthetic and tiny.  The BH q-values are checked against the
independent ``statsmodels`` reference, never against this module.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_voxel_fdr import (  # noqa: E402
    FDR_METHOD,
    FDR_VERSION,
    bh_q_values,
    fdr_from_z,
    two_sided_p_from_z,
)

multipletests = pytest.importorskip(
    "statsmodels.stats.multitest"
).multipletests


def test_bh_q_values_match_the_statsmodels_reference() -> None:
    rng = np.random.default_rng(3)
    p = rng.uniform(0.0, 1.0, size=200)
    expected = multipletests(p, method="fdr_bh")[1]
    np.testing.assert_allclose(bh_q_values(p), expected, rtol=0, atol=1e-12)


def test_bh_q_values_are_permutation_invariant() -> None:
    p = np.array([0.04, 0.001, 0.5, 0.01, 0.03, 0.02])
    forward = bh_q_values(p)
    reverse = bh_q_values(p[::-1])
    np.testing.assert_allclose(forward, reverse[::-1], rtol=0, atol=1e-12)


def test_bh_q_values_reject_non_finite_and_out_of_range() -> None:
    with pytest.raises(ValueError):
        bh_q_values(np.array([0.1, np.nan]))
    with pytest.raises(ValueError):
        bh_q_values(np.array([0.1, 1.5]))
    with pytest.raises(ValueError):
        bh_q_values(np.array([[0.1, 0.2]]))


def test_two_sided_p_from_z_matches_scipy() -> None:
    z = np.array([-3.0, -1.0, 0.0, 1.0, 3.0, np.nan])
    got = two_sided_p_from_z(z)
    expected = 2.0 * stats.norm.sf(np.abs(z[:-1]))
    np.testing.assert_allclose(got[:-1], expected, rtol=0, atol=1e-15)
    assert np.isnan(got[-1])


def test_fdr_runs_only_over_valid_voxels() -> None:
    z = np.array([4.0, 3.0, 0.2, np.nan, 5.0])
    valid = np.array([True, True, True, True, False])
    result = fdr_from_z(z, valid, alpha=0.05)
    # the NaN voxel and the invalid voxel are both excluded from the test count
    assert result.n_tests == 3
    assert np.isnan(result.p[3])
    assert np.isnan(result.q[3])
    assert np.isnan(result.p[4])
    assert np.isnan(result.q[4])
    assert not result.significant[3]
    assert not result.significant[4]
    # the invalid voxels are never counted as non-significant results
    assert result.n_significant == int(np.count_nonzero(result.significant))


def test_fdr_significance_matches_the_q_threshold() -> None:
    rng = np.random.default_rng(11)
    z = rng.normal(0.0, 2.5, size=400)
    valid = np.ones(z.shape, dtype=bool)
    result = fdr_from_z(z, valid, alpha=0.05)
    np.testing.assert_array_equal(result.significant, result.q <= 0.05)
    assert result.n_tests == z.size


def test_fdr_metadata_states_the_scope() -> None:
    result = fdr_from_z(np.array([1.0, 2.0]), np.array([True, True]), alpha=0.01)
    metadata = result.to_metadata()
    assert metadata["fdr_version"] == FDR_VERSION
    assert metadata["method"] == FDR_METHOD
    assert metadata["alpha"] == 0.01
    assert "this single map only" in metadata["correction_scope"]
    assert "NOT a permutation correction" in metadata["correction_scope"]
    assert "never treated as non-significant" in metadata["invalid_voxel_policy"]


def test_fdr_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        fdr_from_z(np.zeros((2, 2)), np.ones((2, 2), dtype=bool))
    with pytest.raises(ValueError):
        fdr_from_z(np.zeros(3), np.ones(4, dtype=bool))
    with pytest.raises(ValueError):
        fdr_from_z(np.zeros(3), np.ones(3, dtype=bool), alpha=1.5)
    with pytest.raises(ValueError):
        fdr_from_z(np.zeros(3), np.ones(3, dtype=bool), alpha=True)


def test_fdr_with_no_valid_voxel_is_empty_not_a_null_result() -> None:
    result = fdr_from_z(np.array([1.0, 2.0]), np.array([False, False]))
    assert result.n_tests == 0
    assert result.n_significant == 0
    assert np.all(np.isnan(result.p))
    assert np.all(np.isnan(result.q))
