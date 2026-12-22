"""Focused tests for the generic one-map pTFCE adapter (Stage 2).

No R and no FSL are launched: ``smoothest`` and ``Rscript`` are replaced by a
fake runner that records the exact argument lists.  The optional real-tool
integration test is marked ``integration`` and skipped unless
``LONGEVITY_PTFCE_R_INTEGRATION=1`` is set explicitly.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
from scipy.optimize import brentq

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import group_ptfce_adapter as adapter  # noqa: E402
from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PINNED_PTFCE_VERSION,
    PTFCEAdapterError,
    PTFCEConfig,
    REQUIRED_OUTPUTS,
    fwe_p2z,
    fwe_z2p,
    is_complete,
    parse_smoothest,
    run_ptfce_one_sided,
)

SHAPE = (4, 4, 4)
AFFINE = np.eye(4)
SMOOTHEST_OUTPUT = "DLH 0.0415231\nVOLUME 292019\nRESELS 111.183\n"


#: Every adapter call in this module goes through ``_run`` so the three
#: mandatory identity hashes and the mandatory allowed root are always
#: supplied.  The dedicated tests at the bottom of the file call
#: ``run_ptfce_one_sided`` directly to prove they are really required.
DEFAULT_INPUT_HASH = "input-hash"
DEFAULT_MODEL_HASH = "model-hash"
DEFAULT_COHORT_HASH = "cohort-hash"


def _run(z_path, mask_path, out_dir, config=None, **kwargs):
    kwargs.setdefault("allowed_root", Path(out_dir).parent)
    kwargs.setdefault("input_z_hash", DEFAULT_INPUT_HASH)
    kwargs.setdefault("model_hash", DEFAULT_MODEL_HASH)
    kwargs.setdefault("cohort_hash", DEFAULT_COHORT_HASH)
    return run_ptfce_one_sided(
        z_path, mask_path, out_dir, config or PTFCEConfig(), **kwargs
    )


def mask_array() -> np.ndarray:
    mask = np.zeros(SHAPE, dtype=bool)
    mask[0, 0, 0] = True
    mask[1, 1, 1] = True
    mask[2, 2, 2] = True
    mask[3, 3, 3] = True
    return mask


def write_nifti(path: Path, data: np.ndarray, affine: np.ndarray = AFFINE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.asarray(data, dtype=np.float32), affine), str(path))
    return path


def make_inputs(tmp_path: Path, *, z: np.ndarray | None = None, mask: np.ndarray | None = None):
    mask_bool = mask_array() if mask is None else mask
    z_data = np.zeros(SHAPE)
    if z is None:
        z_data[mask_bool] = np.array([1.0, 2.5, 3.5, 4.5])[: int(mask_bool.sum())]
    else:
        z_data = z
    z_path = write_nifti(tmp_path / "z.nii.gz", z_data)
    mask_path = write_nifti(tmp_path / "mask.nii.gz", mask_bool.astype(np.float32))
    return z_path, mask_path, mask_bool


class FakeRunner:
    """Records commands and emulates ``smoothest`` + ``Rscript run_ptfce_map.R``."""

    def __init__(
        self,
        *,
        smoothest_output: str = SMOOTHEST_OUTPUT,
        smoothest_returncode: int = 0,
        r_returncode: int = 0,
        ptfce_version: str = PINNED_PTFCE_VERSION,
        status: str = "ok",
        enhanced: np.ndarray | None = None,
        write_outputs: bool = True,
        nan_inside: bool = False,
    ) -> None:
        self.commands: list[list[str]] = []
        self.smoothest_output = smoothest_output
        self.smoothest_returncode = smoothest_returncode
        self.r_returncode = r_returncode
        self.ptfce_version = ptfce_version
        self.status = status
        self.enhanced = enhanced
        self.write_outputs = write_outputs
        self.nan_inside = nan_inside

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        command = [str(item) for item in command]
        self.commands.append(command)
        if "smoothest" in command[0]:
            return subprocess.CompletedProcess(
                command, self.smoothest_returncode, self.smoothest_output, ""
            )
        out_dir = Path(command[4])
        if self.write_outputs:
            out_dir.mkdir(parents=True, exist_ok=True)
            mask = np.asanyarray(nib.load(command[3]).dataobj) > 0.5
            if self.enhanced is not None:
                values = self.enhanced
            else:
                values = np.zeros(SHAPE)
                values[mask] = np.linspace(2.0, 6.0, int(mask.sum()))
            if self.nan_inside:
                values = values.copy()
                values[mask] = np.nan
            write_nifti(out_dir / "enhanced_z.nii.gz", values)
            write_nifti(out_dir / "enhanced_p.nii.gz", np.zeros(SHAPE))
            summary = "\n".join(
                [
                    "key\tvalue",
                    "elapsed_seconds\t1.25",
                    "number_of_resels\t111.183",
                    "fwer0.05_Z\t4.86",
                    "max_enhanced_Z\t6.0",
                    "n_significant\t3",
                    "n_nan_inside_mask\t0",
                    f"ptfce_version\t{self.ptfce_version}",
                    "r_version\tR version 4.4.1",
                    "oro_nifti_version\t0.11.4",
                    "mmand_version\t1.7.0",
                    "omp_threads\t1",
                    f"status\t{self.status}",
                    "",
                ]
            )
            (out_dir / "summary.tsv").write_text(summary, encoding="utf-8")
        return subprocess.CompletedProcess(command, self.r_returncode, "R log\n", "")


# ---------------------------------------------------------------------------
# Reusable numerical helpers (reference values shared with the motor tests)
# ---------------------------------------------------------------------------


def test_fwe_z2p_formula_and_branches() -> None:
    resel = 2626.47167282768
    z = np.array([0.0, 1.0, 1.5, 2.0, 3.0, 4.0, 100.0])
    p = fwe_z2p(resel, z)
    expected = np.ones_like(z)
    for index, value in enumerate(z):
        if value >= 2.0:
            expected[index] = min(
                1.0,
                resel * 0.11694 * np.exp(-0.5 * value**2) * (value**2 - 1.0),
            )
    np.testing.assert_allclose(p, expected, rtol=1e-12)
    assert p[0] == 1.0 and p[1] == 1.0 and p[2] == 1.0
    assert float(p.max()) <= 1.0
    assert np.all(np.diff(p[3:]) <= 0.0)


def test_fwe_p2z_matches_the_r_reference_value() -> None:
    resel = 292019 / 111.183
    assert abs(fwe_p2z(resel, 0.05) - 4.86735534667969) < 1e-4


def test_fwe_p2z_never_returns_a_zero_threshold() -> None:
    """A degenerate resel count must raise, never yield a permissive threshold."""
    with pytest.raises(PTFCEAdapterError):
        fwe_p2z(0.5, 0.05)
    # every admissible resel count yields a strictly positive threshold
    for resel in (1.2, 2.0, 10.0, 100.0, 292019 / 111.183):
        assert fwe_p2z(resel, 0.05) > 0.0


def test_fwe_p2z_rejects_invalid_inputs() -> None:
    with pytest.raises(PTFCEAdapterError):
        fwe_p2z(0.0, 0.05)
    with pytest.raises(PTFCEAdapterError):
        fwe_p2z(10.0, 1.5)


# ---------------------------------------------------------------------------
# fwe_p2z no-solution guard: the boundary is the value the formula actually
# reaches at Z = 2 (exp(-2) * 3), never an arbitrary 0.5.
#
# Every expected value below is computed **independently** of the adapter: the
# boundary and the FWER target come from ``math.exp`` / a plain division and the
# reference threshold from a ``scipy.optimize.brentq`` root find on the same
# closed-form excursion function.  Nothing here calls the adapter to obtain an
# expectation.
# ---------------------------------------------------------------------------

#: Largest value ``exp(-Z^2 / 2) * (Z^2 - 1)`` can reach on the ``Z >= 2`` domain.
INDEPENDENT_BOUNDARY = math.exp(-2.0) * 3.0


def _independent_target(resel_count: float, fwep: float) -> float:
    """The FWER target the bisection has to reach, computed independently."""
    return fwep / (resel_count * 0.11694)


def _independent_excursion(z: float) -> float:
    """``exp(-Z^2 / 2) * (Z^2 - 1)`` evaluated independently of the adapter."""
    return math.exp(-0.5 * z * z) * (z * z - 1.0)


def _independent_threshold(resel_count: float, fwep: float) -> float:
    """Reference root of the excursion equation on ``[2, 100]``.

    ``brentq`` is used instead of the adapter's bisection, so the two
    implementations share no code.  A target exactly at the boundary has its
    root exactly at the lower bracket end, which ``brentq`` cannot bracket.
    """
    target = _independent_target(resel_count, fwep)
    lower = _independent_excursion(2.0) - target
    if lower == 0.0:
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
    """A FWER level whose computed target is *exactly* ``target`` in float64.

    The round trip ``fwep / (resel * 0.11694)`` is not always exact, so the
    nearest float64 neighbours of ``target * resel * 0.11694`` are probed and
    the first one that lands exactly on ``target`` is returned.
    """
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
    raise AssertionError(
        f"no float64 FWER level reproduces target {target!r} at resel {resel_count!r}"
    )


def test_fwe_p2z_boundary_is_the_formula_value_at_z_equals_two() -> None:
    """The guard constant is ``exp(-2) * 3``, not an arbitrary 0.5."""
    assert adapter.FWE_P2Z_Z_MIN == 2.0
    assert adapter.FWE_P2Z_Z_MAX == 100.0
    assert adapter.FWE_P2Z_MAX_TARGET == INDEPENDENT_BOUNDARY
    assert adapter.FWE_P2Z_MAX_TARGET == _independent_excursion(2.0)
    # the previously used 0.5 was wrong in both directions: it is far above the
    # real boundary, so unsolvable targets between the two were accepted
    assert INDEPENDENT_BOUNDARY < 0.5
    assert 0.40 < INDEPENDENT_BOUNDARY < 0.41


def test_fwe_p2z_refuses_exactly_the_targets_above_the_boundary() -> None:
    """Accept iff the independently computed target is at or below the boundary."""
    cases = [
        # (resel count, FWER level) -- default alpha and non-default alphas
        (1.2, 0.05),
        (2.0, 0.05),
        (10.0, 0.05),
        (292019 / 111.183, 0.05),
        (1.2, 0.01),
        (1.2, 0.10),
        (1.2, 0.25),
        (1.2, 0.50),
        (2.0, 0.01),
        (2.0, 0.20),
        (5.0, 0.05),
        (5.0, 0.30),
        (10.0, 0.10),
        (50.0, 0.05),
        (50.0, 0.90),
        (1000.0, 0.05),
        # the representative formerly-broken case
        (1.2, 0.06),
    ]
    for resel_count, fwep in cases:
        target = _independent_target(resel_count, fwep)
        unsolvable = target > INDEPENDENT_BOUNDARY
        if unsolvable:
            with pytest.raises(PTFCEAdapterError, match="no solution"):
                fwe_p2z(resel_count, fwep)
        else:
            threshold = fwe_p2z(resel_count, fwep)
            assert math.isfinite(threshold) and threshold >= 2.0
            # the returned threshold reproduces the requested FWER level
            assert abs(
                _independent_excursion(threshold) - target
            ) <= 1e-3, (resel_count, fwep)


def test_fwe_p2z_accepts_equality_and_refuses_one_ulp_above() -> None:
    """Equality is solvable; one ULP above the boundary is genuinely refused."""
    above = math.nextafter(INDEPENDENT_BOUNDARY, math.inf)
    below = math.nextafter(INDEPENDENT_BOUNDARY, -math.inf)
    for resel_count in (1.2, 2.0, 5.0, 10.0):
        at_boundary = _fwep_for_target(resel_count, INDEPENDENT_BOUNDARY)
        one_below = _fwep_for_target(resel_count, below)
        one_above = _fwep_for_target(resel_count, above)

        # the constructed levels really do land on the intended float64 target
        assert _independent_target(resel_count, at_boundary) == INDEPENDENT_BOUNDARY
        assert _independent_target(resel_count, one_below) == below
        assert _independent_target(resel_count, one_above) == above

        # equality: accepted, and the solve sits on the Z = 2 search floor
        threshold = fwe_p2z(resel_count, at_boundary)
        assert 2.0 <= threshold <= 2.0 + 2e-3
        assert abs(_independent_excursion(threshold) - INDEPENDENT_BOUNDARY) <= 1e-3

        # one ULP below: accepted
        threshold_below = fwe_p2z(resel_count, one_below)
        assert 2.0 <= threshold_below <= 2.0 + 2e-3

        # one ULP above: refused (no tolerance band is applied)
        with pytest.raises(PTFCEAdapterError, match="no solution"):
            fwe_p2z(resel_count, one_above)


def test_fwe_p2z_formerly_broken_representative_case_is_now_refused() -> None:
    """``resel = 1.2`` / ``fwep = 0.06`` was accepted by the old ``p > 0.5`` guard."""
    target = _independent_target(1.2, 0.06)
    # the old guard would have let this through ...
    assert target < 0.5
    # ... even though the formula cannot reach it at or above Z = 2
    assert target > INDEPENDENT_BOUNDARY
    with pytest.raises(PTFCEAdapterError, match="no solution"):
        fwe_p2z(1.2, 0.06)
    # and the same resel count with the default alpha stays solvable
    assert _independent_target(1.2, 0.05) <= INDEPENDENT_BOUNDARY
    assert fwe_p2z(1.2, 0.05) > 2.0


def test_fwe_p2z_matches_an_independent_root_finder() -> None:
    """The bisection agrees with an independent ``brentq`` root of the same equation."""
    for resel_count, fwep in (
        (1.2, 0.05),
        (2.0, 0.05),
        (5.0, 0.01),
        (10.0, 0.05),
        (78.36, 0.05),
        (292019 / 111.183, 0.05),
    ):
        expected = _independent_threshold(resel_count, fwep)
        threshold = fwe_p2z(resel_count, fwep)
        # the bisection stops once hi - lo <= 0.001, so the root is within that
        assert abs(threshold - expected) <= 1e-3, (resel_count, fwep)
        assert abs(
            _independent_excursion(threshold) - _independent_target(resel_count, fwep)
        ) <= 1e-3


def test_fwe_p2z_thresholds_are_finite_positive_and_monotone() -> None:
    """A larger resel count can only raise the threshold, never lower it."""
    previous = 0.0
    for resel_count in (1.2, 2.0, 5.0, 10.0, 50.0, 500.0, 5000.0):
        threshold = fwe_p2z(resel_count, 0.05)
        assert math.isfinite(threshold)
        assert threshold > 0.0
        assert threshold >= 2.0
        assert threshold >= previous
        previous = threshold
    # a stricter FWER level at a fixed resel count also raises the threshold
    assert fwe_p2z(50.0, 0.01) > fwe_p2z(50.0, 0.05)


def test_fwe_p2z_rejects_every_invalid_input() -> None:
    for resel_count in (0.0, -1.0, float("nan"), float("inf"), -float("inf")):
        with pytest.raises(PTFCEAdapterError):
            fwe_p2z(resel_count, 0.05)
    for fwep in (0.0, 1.0, -0.1, 1.5, float("nan"), float("inf"), -float("inf")):
        with pytest.raises(PTFCEAdapterError):
            fwe_p2z(10.0, fwep)
    # the invalid-input guards still fire before the no-solution guard
    with pytest.raises(PTFCEAdapterError, match="invalid FWER level"):
        fwe_p2z(10.0, 1.5)


def test_parse_smoothest_reads_the_three_parameters() -> None:
    assert parse_smoothest(SMOOTHEST_OUTPUT) == {
        "DLH": 0.0415231,
        "VOLUME": 292019.0,
        "RESELS": 111.183,
    }


def test_parse_smoothest_rejects_missing_keys() -> None:
    with pytest.raises(PTFCEAdapterError):
        parse_smoothest("DLH 0.04\nVOLUME 100\n")


def test_parse_smoothest_rejects_non_positive_values() -> None:
    with pytest.raises(PTFCEAdapterError):
        parse_smoothest("DLH 0.04\nVOLUME 0\nRESELS 10\n")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_run_rejects_nonfinite_values_inside_the_mask(tmp_path: Path) -> None:
    mask = mask_array()
    z = np.zeros(SHAPE)
    z[mask] = np.array([1.0, np.nan, 3.0, 4.0])
    z_path, mask_path, _ = make_inputs(tmp_path, z=z, mask=mask)
    runner = FakeRunner()
    with pytest.raises(PTFCEAdapterError, match="non-finite"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=runner,
        )
    assert runner.commands == []


def test_run_rejects_an_empty_mask(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path, mask=np.zeros(SHAPE, dtype=bool))
    with pytest.raises(PTFCEAdapterError, match="empty"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(),
        )


def test_run_rejects_a_shape_mismatch(tmp_path: Path) -> None:
    z_path, _mask_path, _ = make_inputs(tmp_path)
    other_mask = write_nifti(tmp_path / "other_mask.nii.gz", np.ones((2, 2, 2)))
    with pytest.raises(PTFCEAdapterError, match="shape"):
        _run(
            z_path, other_mask, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(),
        )


def test_run_rejects_an_affine_mismatch(tmp_path: Path) -> None:
    z_path, _mask_path, _ = make_inputs(tmp_path)
    shifted = np.eye(4)
    shifted[0, 3] = 3.0
    mask_path = write_nifti(tmp_path / "shifted_mask.nii.gz", mask_array(), shifted)
    with pytest.raises(PTFCEAdapterError, match="affine"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(),
        )


def test_run_rejects_an_invalid_direction(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="direction"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            direction="two-sided", runner=FakeRunner(),
        )


def test_excluded_voxels_must_be_outside_the_ptfce_mask(tmp_path: Path) -> None:
    """An engine-excluded voxel is dropped from the mask, not zero-filled."""
    mask = mask_array()
    z = np.full(SHAPE, np.nan)
    z[mask] = np.array([1.0, 2.0, 3.0, 4.0])
    z_path, mask_path, _ = make_inputs(tmp_path, z=z, mask=mask)
    runner = FakeRunner()
    record = _run(
        z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
        runner=runner,
    )
    assert record["status"] == "ok"
    signed = np.asanyarray(nib.load(str(tmp_path / "out" / "zstat_input.nii.gz")).dataobj)
    assert np.isfinite(signed[mask]).all()
    # nothing outside the mask was filled in
    assert np.all(signed[~mask] == 0.0)


# ---------------------------------------------------------------------------
# Happy path, direction handling and failure propagation
# ---------------------------------------------------------------------------


def test_run_writes_the_documented_outputs_and_metadata(tmp_path: Path) -> None:
    z_path, mask_path, mask = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    runner = FakeRunner()
    record = _run(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        contrast="walking_vs_control",
        direction="positive",
        input_z_hash="abc",
        model_hash="def",
        cohort_hash="ghi",
        runner=runner,
    )
    assert record["status"] == "ok"
    for name in REQUIRED_OUTPUTS:
        assert (out_dir / name).exists(), name

    metadata = json.loads((out_dir / "metadata.json").read_text())
    assert metadata["status"] == "ok"
    assert metadata["sign_flip"] == 1.0
    assert metadata["one_sided"] is True
    assert metadata["two_sided_map"] is False
    assert metadata["randomise_used"] is False
    assert metadata["alpha"] == 0.05
    assert metadata["input_z_hash"] == "abc"
    assert metadata["model_hash"] == "def"
    assert metadata["cohort_hash"] == "ghi"
    assert metadata["smoothest"]["RESELS"] == 111.183
    assert metadata["resel_count"] == pytest.approx(292019 / 111.183)
    assert metadata["threshold_fwer_Z"] == pytest.approx(
        fwe_p2z(292019 / 111.183, 0.05)
    )
    assert metadata["package_versions"]["pTFCE"] == PINNED_PTFCE_VERSION
    assert "R" in metadata["package_versions"]
    assert metadata["timing"]["wall_seconds"] >= 0.0
    assert "within this single map" in metadata["correction_scope"]
    assert "NOT an empirical / permutation correction" in metadata["correction_scope"]

    # only smoothest and Rscript were launched
    assert len(runner.commands) == 2
    assert "smoothest" in runner.commands[0][0]
    assert runner.commands[0][1:] == ["-z", str(out_dir / "zstat_input.nii.gz"), "-m", str(mask_path)]
    assert runner.commands[1][0].endswith("Rscript")
    assert runner.commands[1][1].endswith("run_ptfce_map.R")
    for command in runner.commands:
        assert not any("randomise" in argument.lower() for argument in command)


def test_negative_direction_uses_a_sign_flipped_map_and_records_it(tmp_path: Path) -> None:
    z_path, mask_path, mask = make_inputs(tmp_path)
    out_dir = tmp_path / "out_negative"
    runner = FakeRunner()
    _run(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        contrast="walking_vs_control",
        direction="negative",
        source_contrast="walking_vs_control",
        runner=runner,
    )
    original = np.asanyarray(nib.load(str(z_path)).dataobj)
    signed = np.asanyarray(nib.load(str(out_dir / "zstat_input.nii.gz")).dataobj)
    np.testing.assert_allclose(signed[mask], -original[mask], rtol=1e-6)
    metadata = json.loads((out_dir / "metadata.json").read_text())
    assert metadata["direction"] == "negative"
    assert metadata["sign_flip"] == -1.0
    assert metadata["source_contrast"] == "walking_vs_control"
    assert metadata["two_sided_map"] is False


def test_run_fails_on_a_nonzero_smoothest_exit(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="smoothest failed"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(smoothest_returncode=2),
        )


def test_run_fails_on_a_nonzero_r_exit(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="pTFCE failed"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(r_returncode=1),
        )


def test_run_fails_when_the_r_summary_status_is_not_ok(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="status"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(status="nan_error"),
        )


def test_run_fails_when_the_ptfce_version_is_not_pinned(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="does not match the pin"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(ptfce_version="0.9.9"),
        )


def test_run_fails_when_the_r_step_writes_no_outputs(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="summary.tsv"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(write_outputs=False),
        )


def test_run_fails_when_enhanced_z_is_nonfinite(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="non-finite"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(), contrast="c1",
            runner=FakeRunner(nan_inside=True),
        )


def test_run_refuses_a_randomise_command(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    config = PTFCEConfig(smoothest="randomise")
    with pytest.raises(PTFCEAdapterError, match="randomise"):
        _run(
            z_path, mask_path, tmp_path / "out", config, contrast="c1",
            runner=FakeRunner(),
        )


def test_r_library_and_threads_are_passed_through_the_environment(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    captured: dict[str, dict[str, str]] = {}

    class EnvRunner(FakeRunner):
        def __call__(self, command, capture_output=True, text=True, check=False, env=None):
            if env is not None:
                captured["env"] = dict(env)
            return super().__call__(command, capture_output, text, check, env)

    config = PTFCEConfig(r_library=str(tmp_path / "Rlibs"), omp_threads=3)
    _run(
        z_path, mask_path, tmp_path / "out", config, contrast="c1",
        runner=EnvRunner(),
    )
    assert captured["env"]["R_LIBS_USER"] == str(tmp_path / "Rlibs")
    assert captured["env"]["OMP_NUM_THREADS"] == "3"
    assert "ALLOW_NAN" not in captured["env"]


# ---------------------------------------------------------------------------
# Resume / completeness
# ---------------------------------------------------------------------------


def test_resume_short_circuits_without_launching_any_tool(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        input_z_hash="abc", runner=FakeRunner(),
    )
    second = FakeRunner()
    record = _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        input_z_hash="abc", runner=second,
    )
    assert record["status"] == "exists"
    assert second.commands == []


def test_resume_reruns_when_the_input_hash_changes(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        input_z_hash="abc", runner=FakeRunner(),
    )
    second = FakeRunner()
    record = _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        input_z_hash="different", runner=second,
    )
    assert record["status"] == "ok"
    assert len(second.commands) == 2


def test_resume_reruns_when_the_model_or_cohort_hash_changes(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        model_hash="m1", cohort_hash="c1", runner=FakeRunner(),
    )
    common = {"expected_input_hash": DEFAULT_INPUT_HASH}
    assert not is_complete(out_dir, expected_model_hash="m2", expected_cohort_hash="c1", **common)
    assert not is_complete(out_dir, expected_model_hash="m1", expected_cohort_hash="c2", **common)
    assert is_complete(out_dir, expected_model_hash="m1", expected_cohort_hash="c1", **common)


def test_incomplete_output_is_not_trusted(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=FakeRunner()
    )
    (out_dir / "enhanced_z_fwer_p.nii.gz").unlink()
    assert not is_complete(
        out_dir,
        expected_input_hash=DEFAULT_INPUT_HASH,
        expected_model_hash=DEFAULT_MODEL_HASH,
        expected_cohort_hash=DEFAULT_COHORT_HASH,
    )
    third = FakeRunner()
    record = _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=third
    )
    assert record["status"] == "ok"
    assert (out_dir / "enhanced_z_fwer_p.nii.gz").exists()


def test_version_mismatch_is_not_trusted(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=FakeRunner()
    )
    status = json.loads((out_dir / "status.json").read_text())
    status["adapter_version"] = "group-ptfce-adapter/0"
    (out_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    assert not is_complete(
        out_dir,
        expected_input_hash=DEFAULT_INPUT_HASH,
        expected_model_hash=DEFAULT_MODEL_HASH,
        expected_cohort_hash=DEFAULT_COHORT_HASH,
    )


def test_a_rerun_does_not_delete_unrelated_outputs(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)
    sentinel = out_dir / "unrelated.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        force=True, runner=FakeRunner(),
    )
    assert sentinel.read_text(encoding="utf-8") == "keep me"


def test_a_rerun_removes_only_its_own_stale_artifacts(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=FakeRunner()
    )
    stale = out_dir / "enhanced_z.nii.gz"
    stale.write_bytes(b"stale")
    _run(
        z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1",
        force=True, runner=FakeRunner(),
    )
    assert stale.read_bytes() != b"stale"


# ---------------------------------------------------------------------------
# Mandatory identity hashes, containment and absolute tool paths
# ---------------------------------------------------------------------------


def test_identity_hashes_are_required_not_optional(tmp_path: Path) -> None:
    """The adapter refuses to run without all three current identity hashes."""
    z_path, mask_path, _ = make_inputs(tmp_path)
    for missing in ("input_z_hash", "model_hash", "cohort_hash"):
        kwargs = {
            "allowed_root": tmp_path,
            "contrast": "c1",
            "input_z_hash": DEFAULT_INPUT_HASH,
            "model_hash": DEFAULT_MODEL_HASH,
            "cohort_hash": DEFAULT_COHORT_HASH,
            "runner": FakeRunner(),
        }
        kwargs.pop(missing)
        with pytest.raises(TypeError):
            run_ptfce_one_sided(
                z_path, mask_path, tmp_path / "out", PTFCEConfig(), **kwargs
            )
    # an empty string is not an identity either
    for name in ("input_z_hash", "model_hash", "cohort_hash"):
        kwargs = {
            "allowed_root": tmp_path,
            "contrast": "c1",
            "input_z_hash": DEFAULT_INPUT_HASH,
            "model_hash": DEFAULT_MODEL_HASH,
            "cohort_hash": DEFAULT_COHORT_HASH,
            "runner": FakeRunner(),
        }
        kwargs[name] = "  "
        with pytest.raises(PTFCEAdapterError, match="required"):
            run_ptfce_one_sided(
                z_path, mask_path, tmp_path / "out", PTFCEConfig(), **kwargs
            )


def test_is_complete_requires_every_expected_hash(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=FakeRunner())
    with pytest.raises(TypeError):
        is_complete(out_dir, expected_input_hash=DEFAULT_INPUT_HASH)
    with pytest.raises(PTFCEAdapterError, match="required"):
        is_complete(
            out_dir,
            expected_input_hash=DEFAULT_INPUT_HASH,
            expected_model_hash="",
            expected_cohort_hash=DEFAULT_COHORT_HASH,
        )
    # a changed model or cohort identity never resumes
    assert not is_complete(
        out_dir,
        expected_input_hash=DEFAULT_INPUT_HASH,
        expected_model_hash="other",
        expected_cohort_hash=DEFAULT_COHORT_HASH,
    )
    assert not is_complete(
        out_dir,
        expected_input_hash=DEFAULT_INPUT_HASH,
        expected_model_hash=DEFAULT_MODEL_HASH,
        expected_cohort_hash="other",
    )


def test_output_dir_must_be_inside_the_allowed_root(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    allowed = tmp_path / "derivatives"
    allowed.mkdir()
    outside = tmp_path / "elsewhere" / "out"
    with pytest.raises(PTFCEAdapterError, match="outside the allowed derivatives root"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            outside,
            PTFCEConfig(),
            allowed_root=allowed,
            contrast="c1",
            input_z_hash=DEFAULT_INPUT_HASH,
            model_hash=DEFAULT_MODEL_HASH,
            cohort_hash=DEFAULT_COHORT_HASH,
            runner=FakeRunner(),
        )
    assert not outside.exists()


def test_output_dir_traversal_is_rejected(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    allowed = tmp_path / "derivatives"
    allowed.mkdir()
    escape = allowed / ".." / "escaped"
    with pytest.raises(PTFCEAdapterError, match="outside the allowed derivatives root"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            escape,
            PTFCEConfig(),
            allowed_root=allowed,
            contrast="c1",
            input_z_hash=DEFAULT_INPUT_HASH,
            model_hash=DEFAULT_MODEL_HASH,
            cohort_hash=DEFAULT_COHORT_HASH,
            runner=FakeRunner(),
        )
    assert not (tmp_path / "escaped").exists()


def test_allowed_root_is_required(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="explicit allowed derivatives root"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            tmp_path / "out",
            PTFCEConfig(),
            allowed_root="",
            contrast="c1",
            input_z_hash=DEFAULT_INPUT_HASH,
            model_hash=DEFAULT_MODEL_HASH,
            cohort_hash=DEFAULT_COHORT_HASH,
            runner=FakeRunner(),
        )


def test_default_r_script_resolves_from_the_module_not_the_cwd(tmp_path: Path) -> None:
    config = PTFCEConfig().resolved()
    assert Path(config.r_script).is_absolute()
    assert Path(config.r_script) == REPO_ROOT / "script" / "run_ptfce_map.R"
    # resolving must not depend on the working directory
    previous = Path.cwd()
    try:
        import os as _os

        _os.chdir(tmp_path)
        again = PTFCEConfig().resolved()
    finally:
        _os.chdir(previous)
    assert again.r_script == config.r_script


def test_resolved_config_makes_every_tool_path_absolute(tmp_path: Path) -> None:
    config = PTFCEConfig(
        r_library=str(tmp_path / "Rlibs"),
        r_script="script/run_ptfce_map.R",
        smoothest="smoothest",
        rscript="Rscript",
    ).resolved()
    assert Path(config.r_library).is_absolute()
    assert Path(config.r_script).is_absolute()
    # executables are resolved when they can be found and kept verbatim when
    # they cannot, so the command still fails loudly instead of pointing
    # somewhere unexpected
    assert Path(config.smoothest).is_absolute() or config.smoothest == "smoothest"
    assert Path(config.rscript).is_absolute() or config.rscript == "Rscript"


def test_metadata_records_the_resel_scope_and_mask_voxel_count(
    tmp_path: Path,
) -> None:
    z_path, mask_path, mask = make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    _run(z_path, mask_path, out_dir, PTFCEConfig(), contrast="c1", runner=FakeRunner())
    metadata = json.loads((out_dir / "metadata.json").read_text())
    assert metadata["mask_voxel_count"] == int(mask.sum())
    assert "this map only" in metadata["resel_scope"]
    assert "engine valid mask" in metadata["resel_scope"]
    # the recorded config is the resolved one
    assert Path(metadata["config"]["r_script"]).is_absolute()


# ---------------------------------------------------------------------------
# Static / privacy gates
# ---------------------------------------------------------------------------


def test_adapter_never_invokes_randomise() -> None:
    """Static gate: no executable command literal ever mentions randomise.

    The only allowed occurrences outside docstrings are the metadata flag and
    the guard that refuses such a command.
    """
    import ast

    path = REPO_ROOT / "neuconn_app" / "utils" / "group_ptfce_adapter.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        body = getattr(node, "body", [])
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            docstring_nodes.add(id(body[0].value))

    allowed = (
        "randomise_used",
        "refusing to run a randomise command",
    )
    found = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if "randomise" not in node.value or id(node) in docstring_nodes:
            continue
        found += 1
        # the bare needle of the guard itself is the only literal command token
        assert node.value == "randomise" or any(
            token in node.value for token in allowed
        ), node.value
    assert found >= 2
    # the guard exists and is applied to both external commands
    assert "_reject_randomise(smooth_command)" in path.read_text(encoding="utf-8")
    assert "_reject_randomise(r_command)" in path.read_text(encoding="utf-8")


def test_r_script_is_generic_and_pins_the_package() -> None:
    source = (REPO_ROOT / "script" / "run_ptfce_map.R").read_text(encoding="utf-8")
    assert 'PINNED_PTFCE <- "0.2.2.1"' in source
    assert "motor" not in source.lower()
    assert "derivatives/" not in source
    assert "randomise" not in source.lower()


def test_adapter_has_no_study_paths_or_identifiers() -> None:
    source = (
        REPO_ROOT / "neuconn_app" / "utils" / "group_ptfce_adapter.py"
    ).read_text(encoding="utf-8")
    for banned in ("/home/", "sub-0", "derivatives/", "hpclogin"):
        assert banned not in source


# ---------------------------------------------------------------------------
# Optional real-tool integration (never part of normal CI)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Contrast-name validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_name",
    ["../../escape", "../escape", "a/b", "/absolute", ".hidden", "..", "with space"],
)
def test_run_rejects_an_unsafe_contrast_name(tmp_path: Path, bad_name: str) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    runner = FakeRunner()
    with pytest.raises(PTFCEAdapterError, match="safe path component"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(),
            contrast=bad_name, runner=runner,
        )
    assert runner.commands == []
    assert not (tmp_path / "out").exists()


def test_run_rejects_an_unsafe_source_contrast(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    with pytest.raises(PTFCEAdapterError, match="safe path component"):
        _run(
            z_path, mask_path, tmp_path / "out", PTFCEConfig(),
            contrast="c1", source_contrast="../escape", runner=FakeRunner(),
        )


def test_run_accepts_a_safe_contrast_name(tmp_path: Path) -> None:
    z_path, mask_path, _ = make_inputs(tmp_path)
    record = _run(
        z_path, mask_path, tmp_path / "out", PTFCEConfig(),
        contrast="walking_vs_control", runner=FakeRunner(),
    )
    assert record["status"] == "ok"


# ---------------------------------------------------------------------------
# Optional real-tool integration (never part of normal CI)
# ---------------------------------------------------------------------------


SMOOTH_SHAPE = (20, 20, 20)


def make_smooth_inputs(tmp_path: Path):
    """A 20^3 sphere with a smooth Gaussian blob.

    A four-voxel mask gives FSL ``smoothest`` no usable smoothness estimate
    (DLH comes back unusable and pTFCE produces NaNs), so the opt-in real-tool
    test needs a smooth, reasonably sized synthetic volume.  Everything is
    synthetic: no study data, no real subject, no real path.
    """
    axes = np.meshgrid(
        *[np.arange(size) for size in SMOOTH_SHAPE], indexing="ij"
    )
    centre = np.asarray(SMOOTH_SHAPE) / 2.0
    dist = np.sqrt(sum((axis - c) ** 2 for axis, c in zip(axes, centre)))
    mask = dist <= 8.0
    blob = 4.0 * np.exp(-(dist**2) / (2.0 * 2.5**2))
    z = np.zeros(SMOOTH_SHAPE, dtype=np.float32)
    z[mask] = blob[mask].astype(np.float32)
    z_path = write_nifti(tmp_path / "smooth_z.nii.gz", z)
    mask_path = write_nifti(tmp_path / "smooth_mask.nii.gz", mask.astype(np.float32))
    return z_path, mask_path, mask


def _integration_config() -> PTFCEConfig:
    import shutil

    r_library = os.environ.get("LONGEVITY_PTFCE_R_LIBRARY")
    if r_library is None:
        candidate = REPO_ROOT / "tmp" / "Rlibs"
        r_library = str(candidate) if candidate.is_dir() else None
    smoothest = os.environ.get("LONGEVITY_PTFCE_SMOOTHEST")
    if smoothest is None:
        smoothest = shutil.which("smoothest") or str(
            Path.home() / "fsl" / "share" / "fsl" / "bin" / "smoothest"
        )
    return PTFCEConfig(
        r_script=str(REPO_ROOT / "script" / "run_ptfce_map.R"),
        r_library=r_library,
        smoothest=smoothest,
        omp_threads=1,
    )


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("LONGEVITY_PTFCE_R_INTEGRATION") != "1",
    reason="set LONGEVITY_PTFCE_R_INTEGRATION=1 to run the real R / FSL integration",
)
def test_real_smoothest_and_r_integration(tmp_path: Path) -> None:
    """Real FSL ``smoothest`` + real ``Rscript`` pTFCE on synthetic data.

    Opt-in only.  No package is installed and no study data is touched.
    """
    z_path, mask_path, mask = make_smooth_inputs(tmp_path)
    assert int(mask.sum()) > 1000
    out_dir = tmp_path / "out"
    record = _run(
        z_path,
        mask_path,
        out_dir,
        _integration_config(),
        allowed_root=tmp_path,
        contrast="integration",
        input_z_hash="integration",
        model_hash="integration-model",
        cohort_hash="integration-cohort",
    )
    assert record["status"] == "ok"
    assert is_complete(
        out_dir,
        expected_input_hash="integration",
        expected_model_hash="integration-model",
        expected_cohort_hash="integration-cohort",
    )

    metadata = json.loads((out_dir / "metadata.json").read_text())
    assert metadata["package_versions"]["pTFCE"] == PINNED_PTFCE_VERSION
    assert metadata["randomise_used"] is False
    assert metadata["smoothest"]["DLH"] > 0
    assert metadata["smoothest"]["VOLUME"] > 0
    assert metadata["smoothest"]["RESELS"] > 0
    assert metadata["resel_count"] > 0

    # no NaN survived inside the mask
    enhanced = np.asanyarray(nib.load(str(out_dir / "enhanced_z.nii.gz")).dataobj)
    assert np.all(np.isfinite(enhanced[mask]))


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("LONGEVITY_PTFCE_R_INTEGRATION") != "1",
    reason="set LONGEVITY_PTFCE_R_INTEGRATION=1 to run the real R / FSL integration",
)
def test_real_integration_negative_direction_is_a_sign_flipped_map(
    tmp_path: Path,
) -> None:
    z_path, mask_path, mask = make_smooth_inputs(tmp_path)
    out_dir = tmp_path / "out_negative"
    record = _run(
        z_path,
        mask_path,
        out_dir,
        _integration_config(),
        allowed_root=tmp_path,
        contrast="integration",
        direction="negative",
        source_contrast="integration",
        input_z_hash="integration",
        model_hash="integration-model",
        cohort_hash="integration-cohort",
    )
    assert record["status"] == "ok"
    original = np.asanyarray(nib.load(str(z_path)).dataobj)
    signed = np.asanyarray(nib.load(str(out_dir / "zstat_input.nii.gz")).dataobj)
    np.testing.assert_allclose(signed[mask], -original[mask], rtol=1e-5)
    metadata = json.loads((out_dir / "metadata.json").read_text())
    assert metadata["sign_flip"] == -1.0
    assert metadata["two_sided_map"] is False
