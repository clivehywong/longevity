"""Targeted resume-safety tests for the pTFCE adapter (pre-fix ``fwe_p2z`` band).

Scope: ``PTFCE_ADAPTER_VERSION`` is deliberately **not** bumped for the
corrected ``fwe_p2z`` no-solution guard, so a directory written by the old
``p > 0.5`` guard for a target in ``(exp(-2) * 3, 0.5]`` still carries
``group-ptfce-adapter/2`` and used to be resumable by ``is_complete`` when the
input / model / cohort hashes matched.

These tests pin the **targeted** refusal:

* only a record whose *recorded* target lies in that band is refused;
* a record at or below the boundary, or above ``0.5``, still resumes;
* a record whose target cannot be determined unambiguously fails closed;
* the refusal is **read-only** (nothing deleted, nothing rewritten);
* the input / model / cohort hash gates are unchanged and still decide first;
* a valid current-version run still resumes.

Everything here is synthetic: no study data, no real subject, no real path, no
R and no FSL.  The expected boundary and the expected targets are computed
independently of the adapter with ``math`` only.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import group_ptfce_adapter as adapter  # noqa: E402
from neuconn_app.utils.group_ptfce_adapter import (  # noqa: E402
    PINNED_PTFCE_VERSION,
    PTFCE_ADAPTER_VERSION,
    PTFCEAdapterError,
    PTFCEConfig,
    REQUIRED_OUTPUTS,
    fwe_p2z,
    is_complete,
    resume_target_refusal,
    run_ptfce_one_sided,
)

INPUT_HASH = "input-hash"
MODEL_HASH = "model-hash"
COHORT_HASH = "cohort-hash"

#: Independent boundary: the largest value ``exp(-Z^2/2) * (Z^2-1)`` reaches on
#: its ``Z >= 2`` domain.  Computed here without touching the adapter.
INDEPENDENT_BOUNDARY = math.exp(-2.0) * 3.0

#: The resel count every synthetic record below uses.  ``RESELS`` is recorded
#: as ``1.0`` so that ``VOLUME / RESELS`` reproduces the recorded resel count
#: bit for bit and the ambiguity witness never fires on a valid record.
RESEL_COUNT = 2.0


def independent_target(resel_count: float, alpha: float) -> float:
    """``alpha / (resel * 0.11694)`` -- the target ``fwe_p2z`` has to reach."""
    return alpha / (resel_count * 0.11694)


def alpha_for_target(resel_count: float, target: float) -> float:
    """A FWER level whose computed target is *exactly* ``target`` in float64.

    The round trip ``alpha / (resel * 0.11694)`` is not always exact, so the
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


def write_record(
    out_dir: Path,
    *,
    alpha: float = 0.05,
    resel_count: float = RESEL_COUNT,
    adapter_version: str = PTFCE_ADAPTER_VERSION,
    pinned_ptfce_version: str = PINNED_PTFCE_VERSION,
    input_hash: str = INPUT_HASH,
    model_hash: str = MODEL_HASH,
    cohort_hash: str = COHORT_HASH,
    meta_overrides: dict[str, Any] | None = None,
    status_overrides: dict[str, Any] | None = None,
    drop_meta_keys: tuple[str, ...] = (),
    drop_status_keys: tuple[str, ...] = (),
    write_outputs: bool = True,
) -> Path:
    """Write a synthetic ``group-ptfce-adapter/2`` record.

    Only the fields the resume gates read are written; the NIfTI members of
    :data:`REQUIRED_OUTPUTS` are placeholder bytes because ``is_complete`` only
    checks that they exist.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    if write_outputs:
        for name in REQUIRED_OUTPUTS:
            if name in ("metadata.json", "status.json"):
                continue
            (out_dir / name).write_bytes(b"synthetic-" + name.encode("utf-8"))

    meta: dict[str, Any] = {
        "adapter_version": adapter_version,
        "pinned_ptfce_version": pinned_ptfce_version,
        "status": "ok",
        "alpha": alpha,
        "resel_count": resel_count,
        "smoothest": {"DLH": 0.05, "VOLUME": resel_count, "RESELS": 1.0},
        "config": {"alpha": alpha},
        "input_z_hash": input_hash,
        "model_hash": model_hash,
        "cohort_hash": cohort_hash,
    }
    meta.update(meta_overrides or {})
    for key in drop_meta_keys:
        meta.pop(key, None)

    status: dict[str, Any] = {
        "adapter_version": adapter_version,
        "pinned_ptfce_version": pinned_ptfce_version,
        "status": "ok",
        "input_z_hash": input_hash,
        "model_hash": model_hash,
        "cohort_hash": cohort_hash,
        "resel_count": resel_count,
    }
    status.update(status_overrides or {})
    for key in drop_status_keys:
        status.pop(key, None)

    (out_dir / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (out_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    return out_dir


def complete_kwargs(**overrides: str) -> dict[str, str]:
    kwargs = {
        "expected_input_hash": INPUT_HASH,
        "expected_model_hash": MODEL_HASH,
        "expected_cohort_hash": COHORT_HASH,
    }
    kwargs.update(overrides)
    return kwargs


def manifest(out_dir: Path) -> dict[str, str]:
    """``{name: sha256}`` for every file in the directory (read-only probe)."""
    result: dict[str, str] = {}
    for item in sorted(out_dir.iterdir()):
        result[item.name] = hashlib.sha256(item.read_bytes()).hexdigest()
    return result


# ---------------------------------------------------------------------------
# The band itself
# ---------------------------------------------------------------------------


def test_the_band_constants_are_the_documented_ones() -> None:
    """``(exp(-2) * 3, 0.5]``: strict lower bound, closed upper bound."""
    assert adapter.FWE_P2Z_MAX_TARGET == INDEPENDENT_BOUNDARY
    assert adapter.PRE_FIX_UNSAFE_TARGET_MAX == 0.5
    assert INDEPENDENT_BOUNDARY < 0.5
    # the adapter version is deliberately NOT bumped -- no global invalidation
    assert PTFCE_ADAPTER_VERSION == "group-ptfce-adapter/2"


@pytest.mark.parametrize(
    ("label", "target", "resumable"),
    [
        ("far below the boundary", 0.01, True),
        ("just below the boundary", 0.40, True),
        ("one ULP below the boundary", math.nextafter(INDEPENDENT_BOUNDARY, -math.inf), True),
        ("exactly at the boundary", INDEPENDENT_BOUNDARY, True),
        ("one ULP above the boundary", math.nextafter(INDEPENDENT_BOUNDARY, math.inf), False),
        ("the documented representative case", independent_target(1.2, 0.06), False),
        ("inside the band", 0.45, False),
        ("exactly 0.5 (closed upper bound)", 0.5, False),
        ("one ULP above 0.5 (outside the band)", math.nextafter(0.5, math.inf), True),
        ("far above 0.5 (outside the band)", 0.9, True),
    ],
)
def test_boundary_matrix(tmp_path: Path, label: str, target: float, resumable: bool) -> None:
    """Resumable iff the recorded target is outside ``(boundary, 0.5]``."""
    alpha = alpha_for_target(RESEL_COUNT, target)
    # the constructed level really does land on the intended float64 target
    assert independent_target(RESEL_COUNT, alpha) == target, label
    out_dir = write_record(tmp_path / "out", alpha=alpha)

    reason = resume_target_refusal(out_dir)
    if resumable:
        assert reason is None, (label, reason)
        assert is_complete(out_dir, **complete_kwargs()) is True
    else:
        assert reason is not None, label
        assert "pre-fix unsafe band" in reason
        with pytest.raises(PTFCEAdapterError, match="pre-fix unsafe band"):
            is_complete(out_dir, **complete_kwargs())


def test_the_default_alpha_path_is_not_exposed(tmp_path: Path) -> None:
    """``alpha = 0.05`` cannot land in the band above the resel floor.

    The minimum admissible resel count is ``MIN_RESEL_COUNT``; at the default
    alpha the target there is already below the boundary, so a default-alpha
    record can never be refused by this gate.
    """
    assert independent_target(adapter.MIN_RESEL_COUNT, 0.05) <= INDEPENDENT_BOUNDARY
    out_dir = write_record(
        tmp_path / "out", alpha=0.05, resel_count=adapter.MIN_RESEL_COUNT
    )
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is True


# ---------------------------------------------------------------------------
# Fail closed on undecidable records -- without misclassifying valid ones
# ---------------------------------------------------------------------------


def test_valid_record_with_every_witness_present_is_not_refused(tmp_path: Path) -> None:
    """A fully consistent record resumes (no over-refusal)."""
    out_dir = write_record(tmp_path / "out", alpha=0.05)
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is True


@pytest.mark.parametrize(
    ("label", "kwargs"),
    [
        ("alpha missing", {"drop_meta_keys": ("alpha",)}),
        ("alpha null", {"meta_overrides": {"alpha": None}}),
        ("alpha string", {"meta_overrides": {"alpha": "0.05"}}),
        ("alpha bool", {"meta_overrides": {"alpha": True}}),
        ("alpha NaN", {"meta_overrides": {"alpha": float("nan")}}),
        ("alpha inf", {"meta_overrides": {"alpha": float("inf")}}),
        ("alpha zero", {"meta_overrides": {"alpha": 0.0}}),
        ("alpha one", {"meta_overrides": {"alpha": 1.0}}),
        ("alpha above one", {"meta_overrides": {"alpha": 1.5}}),
        ("resel_count missing", {"drop_meta_keys": ("resel_count",)}),
        ("resel_count null", {"meta_overrides": {"resel_count": None}}),
        ("resel_count string", {"meta_overrides": {"resel_count": "2.0"}}),
        ("resel_count zero", {"meta_overrides": {"resel_count": 0.0}}),
        ("resel_count negative", {"meta_overrides": {"resel_count": -2.0}}),
        ("resel_count NaN", {"meta_overrides": {"resel_count": float("nan")}}),
        ("config alpha disagrees", {"meta_overrides": {"config": {"alpha": 0.06}}}),
        ("config alpha malformed", {"meta_overrides": {"config": {"alpha": "0.05"}}}),
        ("status resel_count disagrees", {"status_overrides": {"resel_count": 3.0}}),
        ("status resel_count malformed", {"status_overrides": {"resel_count": "2.0"}}),
        (
            "smoothest-derived resel_count disagrees",
            {"meta_overrides": {"smoothest": {"DLH": 0.05, "VOLUME": 4.0, "RESELS": 1.0}}},
        ),
        (
            "smoothest RESELS is zero",
            {"meta_overrides": {"smoothest": {"DLH": 0.05, "VOLUME": 2.0, "RESELS": 0.0}}},
        ),
        (
            "smoothest VOLUME is malformed",
            {"meta_overrides": {"smoothest": {"DLH": 0.05, "VOLUME": "2.0", "RESELS": 1.0}}},
        ),
        # A JSON integer too large for float64 makes ``float()`` raise
        # OverflowError; it must become a bounded PTFCEAdapterError instead.
        (
            "alpha is an integer too large for float64",
            {"meta_overrides": {"alpha": 10**400}},
        ),
        (
            "resel_count is an integer too large for float64",
            {"meta_overrides": {"resel_count": 10**400}},
        ),
        (
            "config alpha is an integer too large for float64",
            {"meta_overrides": {"config": {"alpha": 10**400}}},
        ),
        (
            "status resel_count is an integer too large for float64",
            {"status_overrides": {"resel_count": 10**400}},
        ),
        (
            "smoothest VOLUME is an integer too large for float64",
            {
                "meta_overrides": {
                    "smoothest": {"DLH": 0.05, "VOLUME": 10**400, "RESELS": 1.0}
                }
            },
        ),
    ],
)
def test_undecidable_records_fail_closed(tmp_path: Path, label: str, kwargs: dict[str, Any]) -> None:
    """Missing / malformed / ambiguous safety fields refuse the resume."""
    out_dir = write_record(tmp_path / "out", **kwargs)
    reason = resume_target_refusal(out_dir)
    assert reason is not None, label
    assert "cannot be determined" in reason
    with pytest.raises(PTFCEAdapterError, match="cannot be determined"):
        is_complete(out_dir, **complete_kwargs())


@pytest.mark.parametrize("field", ["alpha", "resel_count"])
def test_a_huge_json_number_never_leaks_an_overflow_error(
    tmp_path: Path, field: str
) -> None:
    """``10 ** 400`` is undecidable, not an escaped :class:`OverflowError`."""
    out_dir = write_record(tmp_path / "out", meta_overrides={field: 10**400})
    with pytest.raises(PTFCEAdapterError) as excinfo:
        is_complete(out_dir, **complete_kwargs())
    assert not isinstance(excinfo.value, OverflowError)
    message = str(excinfo.value)
    assert "cannot be determined" in message
    # the refusal message stays bounded even for a 401-digit recorded number
    assert len(message) < 2000, len(message)


@pytest.mark.parametrize(
    ("label", "kwargs"),
    [
        ("no config witness", {"drop_meta_keys": ("config",)}),
        ("no smoothest witness", {"drop_meta_keys": ("smoothest",)}),
        ("no status resel_count witness", {"drop_status_keys": ("resel_count",)}),
        (
            "no optional witness at all",
            {
                "drop_meta_keys": ("config", "smoothest"),
                "drop_status_keys": ("resel_count",),
            },
        ),
    ],
)
def test_absent_optional_witnesses_are_tolerated(
    tmp_path: Path, label: str, kwargs: dict[str, Any]
) -> None:
    """Optional witnesses are cross-checked only when present.

    An absent witness never makes a record undecidable: the primary
    ``alpha`` / ``resel_count`` fields are themselves consistent, so the record
    resumes exactly as before.
    """
    out_dir = write_record(tmp_path / "out", **kwargs)
    assert resume_target_refusal(out_dir) is None, label
    assert is_complete(out_dir, **complete_kwargs()) is True, label


def test_absent_witnesses_do_not_hide_a_band_target(tmp_path: Path) -> None:
    """The primary fields alone still decide the band."""
    out_dir = write_record(
        tmp_path / "out",
        alpha=alpha_for_target(RESEL_COUNT, 0.45),
        drop_meta_keys=("config", "smoothest"),
        drop_status_keys=("resel_count",),
    )
    reason = resume_target_refusal(out_dir)
    assert reason is not None
    assert "pre-fix unsafe band" in reason
    with pytest.raises(PTFCEAdapterError, match="pre-fix unsafe band"):
        is_complete(out_dir, **complete_kwargs())


@pytest.mark.parametrize("payload", ["[1, 2, 3]", '"a string"', "42", "null"])
def test_a_non_object_payload_is_never_resumed(tmp_path: Path, payload: str) -> None:
    """A non-object JSON payload is not a record: no resume, no exception.

    It behaves exactly like unparsable JSON -- ``is_complete`` returns ``False``
    and the directory takes the ordinary re-run path -- and nothing is written
    or removed by the check itself.
    """
    out_dir = write_record(tmp_path / "out")
    (out_dir / "metadata.json").write_text(payload, encoding="utf-8")
    before = manifest(out_dir)
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is False
    assert manifest(out_dir) == before


def test_unparsable_json_is_never_resumed(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out")
    (out_dir / "status.json").write_text("{not json", encoding="utf-8")
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is False


def test_a_missing_metadata_file_is_never_resumed(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out")
    (out_dir / "metadata.json").unlink()
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is False


def test_a_missing_output_file_is_never_resumed(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out")
    (out_dir / "enhanced_z_fwer_p.nii.gz").unlink()
    assert is_complete(out_dir, **complete_kwargs()) is False


def test_a_non_current_adapter_version_is_never_refused_by_this_gate(tmp_path: Path) -> None:
    """The gate is scoped to ``group-ptfce-adapter/2`` records only."""
    out_dir = write_record(
        tmp_path / "out",
        alpha=alpha_for_target(RESEL_COUNT, 0.45),
        adapter_version="group-ptfce-adapter/1",
    )
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is False


def test_a_status_not_ok_record_is_never_refused_by_this_gate(tmp_path: Path) -> None:
    out_dir = write_record(
        tmp_path / "out",
        alpha=alpha_for_target(RESEL_COUNT, 0.45),
        status_overrides={"status": "failed"},
    )
    assert resume_target_refusal(out_dir) is None
    assert is_complete(out_dir, **complete_kwargs()) is False


# ---------------------------------------------------------------------------
# The hash gates still decide first
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed",
    ["expected_input_hash", "expected_model_hash", "expected_cohort_hash"],
)
def test_hash_checks_still_gate_a_safe_record(tmp_path: Path, changed: str) -> None:
    out_dir = write_record(tmp_path / "out", alpha=0.05)
    assert is_complete(out_dir, **complete_kwargs()) is True
    assert is_complete(out_dir, **complete_kwargs(**{changed: "other"})) is False


@pytest.mark.parametrize(
    "changed",
    ["expected_input_hash", "expected_model_hash", "expected_cohort_hash"],
)
def test_hash_checks_still_decide_before_the_band_refusal(
    tmp_path: Path, changed: str
) -> None:
    """A changed identity is *not* a resume, so the refusal does not fire.

    The refusal is scoped to resume: an unsafe record whose input / model /
    cohort identity changed follows the pre-existing re-run path, where the
    corrected ``fwe_p2z`` guard applies to the recomputed run.
    """
    out_dir = write_record(tmp_path / "out", alpha=alpha_for_target(RESEL_COUNT, 0.45))
    assert is_complete(out_dir, **complete_kwargs(**{changed: "other"})) is False


def test_every_expected_hash_is_still_required(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out", alpha=0.05)
    with pytest.raises(TypeError):
        is_complete(out_dir, expected_input_hash=INPUT_HASH)  # type: ignore[call-arg]
    with pytest.raises(PTFCEAdapterError, match="required"):
        is_complete(out_dir, **complete_kwargs(expected_model_hash=""))


# ---------------------------------------------------------------------------
# The refusal is read-only
# ---------------------------------------------------------------------------


def test_the_refusal_does_not_delete_or_rewrite_anything(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out", alpha=alpha_for_target(RESEL_COUNT, 0.45))
    before = manifest(out_dir)
    with pytest.raises(PTFCEAdapterError):
        is_complete(out_dir, **complete_kwargs())
    assert manifest(out_dir) == before


def test_the_runner_refuses_before_launching_any_tool(tmp_path: Path) -> None:
    """``run_ptfce_one_sided`` refuses the resume and leaves the directory alone."""
    out_dir = write_record(tmp_path / "out", alpha=alpha_for_target(RESEL_COUNT, 0.45))
    before = manifest(out_dir)
    z_path, mask_path = _make_inputs(tmp_path)

    class ExplodingRunner:
        def __call__(self, *args: Any, **kwargs: Any) -> None:  # pragma: no cover
            raise AssertionError("no external tool may be launched on a refused resume")

    with pytest.raises(PTFCEAdapterError, match="pre-fix unsafe band"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            out_dir,
            PTFCEConfig(),
            allowed_root=tmp_path,
            contrast="c1",
            input_z_hash=INPUT_HASH,
            model_hash=MODEL_HASH,
            cohort_hash=COHORT_HASH,
            runner=ExplodingRunner(),
        )
    assert manifest(out_dir) == before


def test_the_refusal_reason_is_actionable(tmp_path: Path) -> None:
    out_dir = write_record(tmp_path / "out", alpha=alpha_for_target(RESEL_COUNT, 0.45))
    reason = resume_target_refusal(out_dir)
    assert reason is not None
    for needle in (
        "refusing to resume",
        "group-ptfce-adapter/2",
        "pre-fix unsafe band",
        "Nothing was deleted and no metadata was rewritten",
        "force=True",
    ):
        assert needle in reason, needle
    # the remedy leads with the only thing that makes the target solvable ...
    assert "smaller FWER level or a larger mask" in reason
    # ... and never implies that forcing a re-run succeeds
    assert "itself refused by the corrected fwe_p2z guard" in reason
    assert "does not by itself turn an unsolvable target" in reason


def test_a_forced_rerun_of_a_band_target_is_still_refused(tmp_path: Path) -> None:
    """``force=True`` skips the *resume* check, not the corrected solver guard.

    The remedy text must not imply that recomputing succeeds: with the FWER
    level and the mask unchanged, the recomputed target is still in the band
    and ``fwe_p2z`` refuses it, so the run fails instead of producing a
    threshold.
    """
    z_path, mask_path = _make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    band_alpha = alpha_for_target(RESEL_COUNT, 0.45)
    with pytest.raises(PTFCEAdapterError, match="no solution"):
        run_ptfce_one_sided(
            z_path,
            mask_path,
            out_dir,
            PTFCEConfig(alpha=band_alpha),
            allowed_root=tmp_path,
            contrast="c1",
            input_z_hash=INPUT_HASH,
            model_hash=MODEL_HASH,
            cohort_hash=COHORT_HASH,
            force=True,
            runner=FakeRunner(smoothest_output=_smoothest_for(RESEL_COUNT)),
        )


# ---------------------------------------------------------------------------
# A valid current-version run still resumes
# ---------------------------------------------------------------------------

SHAPE = (4, 4, 4)
SMOOTHEST_OUTPUT = "DLH 0.0415231\nVOLUME 292019\nRESELS 111.183\n"


def _make_inputs(tmp_path: Path) -> tuple[Path, Path]:
    mask = np.zeros(SHAPE, dtype=bool)
    mask[0, 0, 0] = mask[1, 1, 1] = mask[2, 2, 2] = mask[3, 3, 3] = True
    z = np.zeros(SHAPE, dtype=np.float32)
    z[mask] = np.array([1.0, 2.5, 3.5, 4.5], dtype=np.float32)
    z_path = tmp_path / "z.nii.gz"
    mask_path = tmp_path / "mask.nii.gz"
    nib.save(nib.Nifti1Image(z, np.eye(4)), str(z_path))
    nib.save(nib.Nifti1Image(mask.astype(np.float32), np.eye(4)), str(mask_path))
    return z_path, mask_path


def _smoothest_for(resel_count: float) -> str:
    """A ``smoothest`` stdout whose ``VOLUME / RESELS`` is exactly ``resel_count``."""
    return f"DLH 0.0415231\nVOLUME {resel_count!r}\nRESELS 1.0\n"


class FakeRunner:
    """Emulates ``smoothest`` + ``Rscript run_ptfce_map.R``; launches nothing."""

    def __init__(self, *, smoothest_output: str = SMOOTHEST_OUTPUT) -> None:
        self.commands: list[list[str]] = []
        self.smoothest_output = smoothest_output

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        command = [str(item) for item in command]
        self.commands.append(command)
        if "smoothest" in command[0]:
            return subprocess.CompletedProcess(command, 0, self.smoothest_output, "")
        out_dir = Path(command[4])
        out_dir.mkdir(parents=True, exist_ok=True)
        mask = np.asanyarray(nib.load(command[3]).dataobj) > 0.5
        values = np.zeros(SHAPE, dtype=np.float32)
        values[mask] = np.linspace(2.0, 6.0, int(mask.sum()))
        nib.save(nib.Nifti1Image(values, np.eye(4)), str(out_dir / "enhanced_z.nii.gz"))
        nib.save(
            nib.Nifti1Image(np.zeros(SHAPE, dtype=np.float32), np.eye(4)),
            str(out_dir / "enhanced_p.nii.gz"),
        )
        (out_dir / "summary.tsv").write_text(
            "\n".join(
                [
                    "key\tvalue",
                    "elapsed_seconds\t1.25",
                    f"ptfce_version\t{PINNED_PTFCE_VERSION}",
                    "r_version\tR version 4.4.1",
                    "oro_nifti_version\t0.11.4",
                    "mmand_version\t1.7.0",
                    "status\tok",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, "R log\n", "")


def test_a_valid_current_version_run_still_resumes(tmp_path: Path) -> None:
    z_path, mask_path = _make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    first = FakeRunner()
    record = run_ptfce_one_sided(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        allowed_root=tmp_path,
        contrast="c1",
        input_z_hash=INPUT_HASH,
        model_hash=MODEL_HASH,
        cohort_hash=COHORT_HASH,
        runner=first,
    )
    assert record["status"] == "ok"
    assert len(first.commands) == 2
    # the run the current code produced records a target far below the boundary
    metadata = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    assert independent_target(metadata["resel_count"], metadata["alpha"]) <= INDEPENDENT_BOUNDARY
    assert resume_target_refusal(out_dir) is None

    second = FakeRunner()
    again = run_ptfce_one_sided(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        allowed_root=tmp_path,
        contrast="c1",
        input_z_hash=INPUT_HASH,
        model_hash=MODEL_HASH,
        cohort_hash=COHORT_HASH,
        runner=second,
    )
    assert again["status"] == "exists"
    assert second.commands == []


def test_force_recomputes_instead_of_resuming(tmp_path: Path) -> None:
    """``force=True`` is the documented escape hatch: it recomputes."""
    z_path, mask_path = _make_inputs(tmp_path)
    out_dir = tmp_path / "out"
    run_ptfce_one_sided(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        allowed_root=tmp_path,
        contrast="c1",
        input_z_hash=INPUT_HASH,
        model_hash=MODEL_HASH,
        cohort_hash=COHORT_HASH,
        runner=FakeRunner(),
    )
    forced = FakeRunner()
    record = run_ptfce_one_sided(
        z_path,
        mask_path,
        out_dir,
        PTFCEConfig(),
        allowed_root=tmp_path,
        contrast="c1",
        input_z_hash=INPUT_HASH,
        model_hash=MODEL_HASH,
        cohort_hash=COHORT_HASH,
        force=True,
        runner=forced,
    )
    assert record["status"] == "ok"
    assert len(forced.commands) == 2


# ---------------------------------------------------------------------------
# The corrected boundary and the documented solver tolerance are preserved
# ---------------------------------------------------------------------------


def test_the_corrected_boundary_and_solver_tolerance_are_preserved() -> None:
    """The gate did not weaken or widen ``fwe_p2z``."""
    assert adapter.FWE_P2Z_Z_MIN == 2.0
    assert adapter.FWE_P2Z_Z_MAX == 100.0
    # equality is solvable, one ULP above is refused
    at_boundary = alpha_for_target(RESEL_COUNT, INDEPENDENT_BOUNDARY)
    one_above = alpha_for_target(
        RESEL_COUNT, math.nextafter(INDEPENDENT_BOUNDARY, math.inf)
    )
    threshold = fwe_p2z(RESEL_COUNT, at_boundary)
    assert 2.0 <= threshold <= 2.0 + 2e-3
    with pytest.raises(PTFCEAdapterError, match="no solution"):
        fwe_p2z(RESEL_COUNT, one_above)
    # the solver still stops within the documented 1e-3 tolerance
    resel = 292019 / 111.183
    expected = fwe_p2z(resel, 0.05)
    assert abs(expected - 4.86735534667969) < 1e-3
