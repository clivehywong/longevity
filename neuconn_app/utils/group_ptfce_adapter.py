"""Generic one-map pTFCE adapter (analytic / parametric GRF).

The adapter takes a **validated 3-D one-sided Z map** plus a same-grid 3-D
mask and runs exactly two external steps:

1. FSL ``smoothest`` on the Z map (smoothness parameters ``DLH`` / ``VOLUME``
   / ``RESELS``);
2. ``Rscript script/run_ptfce_map.R`` with those parameters.

It **never** runs ``randomise`` and never consumes randomise outputs.  The
correction is an analytic / parametric GRF FWER **within this single map**; it
is not an empirical / permutation correction and it is not jointly corrected
across maps, seeds or contrast directions.  Every metadata payload says so.

Direction handling
------------------
pTFCE is one-sided.  The opposite tail is produced by running the **same
pipeline on a sign-flipped copy** of the Z map, with ``sign_flip = -1`` and
``source_contrast`` recorded in the metadata.  No two-sided pTFCE map is ever
invented.

Failure / exclusion handling
----------------------------
Voxels excluded by the voxelwise engine must be **outside the pTFCE mask
itself**; the adapter validates that every in-mask value is finite and refuses
to substitute zeros.

Reusable numerical helpers (``fwe_z2p``, ``fwe_p2z``, ``parse_smoothest``) are
re-implemented here rather than imported from the motor-specific script, so the
generic path has no dependency on motor data or motor paths.

Containment, resume hashes and tool paths
-----------------------------------------
* ``run_ptfce_one_sided`` requires an explicit ``allowed_root``: the resolved
  output directory must be contained in it.  There is no default derivatives
  root.
* ``input_z_hash``, ``model_hash`` and ``cohort_hash`` are **required**
  keyword arguments (never optional).  Resume is only trusted when all three
  match the values recomputed by the caller for the *current* inputs, so a
  changed map, model or cohort can never reuse a stale correction.
* ``PTFCEConfig`` resolves every tool path to an absolute path.  The default
  R script is resolved from this module's location (the repository root), never
  from the current working directory.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .group_model_spec import validate_safe_name
from .group_voxel_research_gate import CALIBRATION_STATUS, calibration_stamp

__all__ = [
    "PTFCE_ADAPTER_VERSION",
    "PINNED_PTFCE_VERSION",
    "REQUIRED_OUTPUTS",
    "DEFAULT_R_SCRIPT",
    "MIN_RESEL_COUNT",
    "WARN_RESEL_COUNT",
    "FWE_P2Z_Z_MIN",
    "FWE_P2Z_Z_MAX",
    "FWE_P2Z_MAX_TARGET",
    "PTFCEAdapterError",
    "PTFCEConfig",
    "fwe_z2p",
    "fwe_p2z",
    "parse_smoothest",
    "check_resel_count",
    "run_ptfce_one_sided",
    "is_complete",
]

#: Version of the adapter contract.
#:
#: ``/1`` -> ``/2``: a small-mask resel count is now refused below
#: :data:`MIN_RESEL_COUNT` and warned below :data:`WARN_RESEL_COUNT`, the FWER
#: threshold can never be ``0``, and every output carries the research /
#: calibration stamp.
#:
#: The version is deliberately **not** bumped for the corrected
#: :func:`fwe_p2z` no-solution guard (the boundary is now the value the formula
#: actually reaches at ``Z = 2``, :data:`FWE_P2Z_MAX_TARGET`, instead of the
#: wrong ``0.5``): bumping it would invalidate every existing pTFCE directory
#: and change the resume contract.  The residual consequence is documented in
#: ``docs/developer/group-custom-voxel-stage4.md`` -- a directory written by the
#: old guard for a target in ``(FWE_P2Z_MAX_TARGET, 0.5]`` can still be resumed
#: by :func:`is_complete` because the recorded adapter version is unchanged.
PTFCE_ADAPTER_VERSION = "group-ptfce-adapter/2"

#: pTFCE R package version the R script is pinned to.
PINNED_PTFCE_VERSION = "0.2.2.1"

#: Hard floor on the smoothest-derived resel count.  Below this the analytic
#: GRF approximation behind ``fwe.z2p`` / ``fwe.p2z`` is not meaningful: with
#: fewer than ~1.2 resels the map is essentially a single independent
#: resolution element and the corrected threshold degenerates.  A run is
#: **refused** rather than clamped, because a clamped threshold silently turns
#: an invalid correction into a permissive one.
MIN_RESEL_COUNT = 1.2

#: Below this resel count the correction is still computed but reported with an
#: explicit small-resel warning.
WARN_RESEL_COUNT = 10.0

#: Lower bound of the :func:`fwe_p2z` bisection.  :func:`fwe_z2p` only evaluates
#: the closed-form excursion probability for ``Z >= 2``, so no threshold below
#: this value can ever be produced.
FWE_P2Z_Z_MIN = 2.0

#: Upper bound of the :func:`fwe_p2z` bisection.
FWE_P2Z_Z_MAX = 100.0

#: Largest FWER target the pTFCE formula can reach on its ``Z >= 2`` domain:
#: ``exp(-Z^2 / 2) * (Z^2 - 1)`` at ``Z = 2`` is ``exp(-2) * 3``
#: (``0.4060058497098381``).
#:
#: The expression is evaluated with **exactly** the same float64 operations, in
#: the same order, as the bisection body of :func:`fwe_p2z` at ``z = 2.0``, so
#: the no-solution guard and the solver agree bit for bit and a target that is
#: exactly at the boundary is solvable (it returns ``Z`` at the search floor).
FWE_P2Z_MAX_TARGET = float(
    np.exp(-0.5 * FWE_P2Z_Z_MIN * FWE_P2Z_Z_MIN)
    * (FWE_P2Z_Z_MIN * FWE_P2Z_Z_MIN - 1.0)
)

#: Repository root, resolved from this module's location (never from the cwd).
REPO_ROOT = Path(__file__).resolve().parents[2]

#: Default generic one-map R script, resolved from the repository root.
DEFAULT_R_SCRIPT = REPO_ROOT / "script" / "run_ptfce_map.R"

#: Files a completed pTFCE run directory must contain.
REQUIRED_OUTPUTS = (
    "zstat_input.nii.gz",
    "smoothest.txt",
    "smoothest.json",
    "rscript.log",
    "summary.tsv",
    "enhanced_z.nii.gz",
    "enhanced_p.nii.gz",
    "enhanced_z_fwer_p.nii.gz",
    "significant_mask.nii.gz",
    "metadata.json",
    "status.json",
)

_SMOOTHEST_PATTERN = re.compile(r"\s*(DLH|VOLUME|RESELS)\s+([0-9.eE+-]+)")


class PTFCEAdapterError(ValueError):
    """Raised for a validation or external-tool failure."""


def _resolve_executable(value: str) -> str:
    """Resolve an executable name to an absolute path when it can be found.

    A path-like value (absolute or containing a separator) is resolved
    directly.  A bare name is looked up on ``PATH``; when it is not found the
    configured name is kept verbatim so the command fails loudly with a clear
    "not found" error rather than silently pointing somewhere else.
    """
    text = str(value)
    if os.path.sep in text or (os.path.altsep and os.path.altsep in text):
        return str(Path(text).expanduser().resolve())
    found = shutil.which(text)
    return found if found else text


def _resolve_path(value: str) -> str:
    """Resolve a filesystem path to an absolute path.

    A **relative** path is resolved against the repository root (this module's
    location), never against the current working directory.  The app is
    routinely launched from ``neuconn_app/`` or from an arbitrary shell
    directory, and a cwd-relative ``script/run_ptfce_map.R`` would then point at
    a file that does not exist.  An absolute path is resolved as given.
    """
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return str(path.resolve())


@dataclass(frozen=True)
class PTFCEConfig:
    """Config-driven tool paths and options.  Nothing is hardcoded per study."""

    rscript: str = "Rscript"
    r_script: str = str(DEFAULT_R_SCRIPT)
    r_library: str | None = None
    smoothest: str = "smoothest"
    omp_threads: int = 1
    alpha: float = 0.05
    pinned_ptfce_version: str = PINNED_PTFCE_VERSION

    def resolved(self) -> "PTFCEConfig":
        """Return a copy with every tool path resolved to an absolute path.

        ``r_script`` and ``r_library`` are resolved against the repository
        root when they are relative, so the resolved configuration is identical
        no matter which directory the application was started from.
        """
        return replace(
            self,
            rscript=_resolve_executable(self.rscript),
            r_script=_resolve_path(self.r_script),
            r_library=(
                _resolve_path(self.r_library) if self.r_library else None
            ),
            smoothest=_resolve_executable(self.smoothest),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rscript": self.rscript,
            "r_script": self.r_script,
            "r_library": self.r_library,
            "smoothest": self.smoothest,
            "omp_threads": self.omp_threads,
            "alpha": self.alpha,
            "pinned_ptfce_version": self.pinned_ptfce_version,
        }


# ---------------------------------------------------------------------------
# Reusable numerical helpers
# ---------------------------------------------------------------------------


def fwe_z2p(resel_count: float, z: np.ndarray) -> np.ndarray:
    """pTFCE ``fwe.z2p``: Z -> FWER-corrected p.

    ``p = resel_count * 0.11694 * exp(-Z^2/2) * (Z^2 - 1)`` for ``Z >= 2``,
    otherwise ``p = 1``; the result is capped at 1 elementwise.
    """
    z = np.asarray(z, dtype=np.float64)
    p = np.ones_like(z)
    above = z >= 2.0
    if above.any():
        p[above] = (
            resel_count
            * 0.11694
            * np.exp(-0.5 * z[above] ** 2)
            * (z[above] ** 2 - 1.0)
        )
    return np.minimum(p, 1.0)


def fwe_p2z(resel_count: float, fwep: float = 0.05) -> float:
    """pTFCE ``fwe.p2z``: FWER-corrected Z threshold (bisection, matches R).

    The bisection solves ``exp(-Z^2/2) * (Z^2 - 1) = fwep / (resel * 0.11694)``
    for ``Z`` on ``[FWE_P2Z_Z_MIN, FWE_P2Z_Z_MAX]`` = ``[2, 100]``.  On that
    domain the left-hand side is strictly decreasing (its derivative is
    ``Z * exp(-Z^2/2) * (3 - Z^2)``, negative for ``Z >= 2``), so a solution
    exists **if and only if** the target is at most its value at ``Z = 2``,
    namely ``exp(-2) * 3`` = :data:`FWE_P2Z_MAX_TARGET` (about ``0.4060058``).

    A target strictly above that boundary has no solution at or above
    ``Z = 2`` and is **refused**: the threshold is never ``0`` (which would make
    every voxel significant) and never a clamped ``Z = 2`` pretending to be a
    solution.

    Floating-point handling
    -----------------------
    ``p`` is a single float64 division and :data:`FWE_P2Z_MAX_TARGET` is
    evaluated with the same operations, in the same order, as the bisection
    body at ``z = 2.0``.  The comparison is therefore an exact float64
    comparison and **no tolerance band is applied**:

    * ``p == FWE_P2Z_MAX_TARGET`` is accepted -- equality is solvable and
      returns ``Z`` within the bisection tolerance of ``2``;
    * ``p`` one ULP **below** the boundary is accepted;
    * ``p`` one ULP **above** the boundary is refused.  A tolerance band would
      re-admit targets the formula cannot reach and would silently turn an
      unsolvable correction into a permissive one.

    All other guards are unchanged: a non-finite / non-positive resel count, a
    FWER level outside ``(0, 1)`` and a degenerate (non-finite or non-positive)
    target still raise :class:`PTFCEAdapterError`.
    """
    if not np.isfinite(resel_count) or resel_count <= 0:
        raise PTFCEAdapterError(f"invalid resel count {resel_count!r}")
    if not 0.0 < fwep < 1.0:
        raise PTFCEAdapterError(f"invalid FWER level {fwep!r}")
    p = fwep / (resel_count * 0.11694)
    if not np.isfinite(p) or p <= 0.0:
        raise PTFCEAdapterError(
            f"degenerate FWER target {p!r} for resel count {resel_count!r}"
        )
    if p > FWE_P2Z_MAX_TARGET:
        # The largest value the formula can reach on its Z >= 2 domain is
        # exp(-2) * 3 (FWE_P2Z_MAX_TARGET).  A target above it has no solution
        # at or above Z = 2: the bisection would collapse onto its lower bound
        # and hand back a threshold of ~2 (or 0) that is not a solution at all.
        # Refuse rather than return a permissive threshold.
        raise PTFCEAdapterError(
            f"the FWER target {p!r} has no solution at or above Z = "
            f"{FWE_P2Z_Z_MIN} for resel count {resel_count!r}: the largest "
            f"value the formula can reach there is exp(-2) * 3 = "
            f"{FWE_P2Z_MAX_TARGET!r}. Refusing to return a clamped or zero "
            "threshold; use a larger resel count (a larger mask) or a smaller "
            "FWER level."
        )
    lo, hi = FWE_P2Z_Z_MIN, FWE_P2Z_Z_MAX
    z = 0.0
    while hi - lo > 0.001:
        z = (hi + lo) / 2.0
        pp = np.exp(-0.5 * z * z) * (z * z - 1.0)
        if pp < p:
            hi = z
        else:
            lo = z
    if not np.isfinite(z) or z <= 0.0:  # pragma: no cover - defensive
        raise PTFCEAdapterError(
            f"the FWER threshold solve degenerated to {z!r}; refusing to return "
            "a non-positive threshold"
        )
    return float(z)


def check_resel_count(resel_count: float) -> dict[str, Any]:
    """Validate the smoothest-derived resel count against the small-mask floors.

    Returns ``{"resel_count", "refused", "warn", "message"}``.  A resel count
    below :data:`MIN_RESEL_COUNT` is **refused** -- never clamped -- because
    the analytic GRF approximation is not meaningful there and a clamped
    threshold would silently become permissive.
    """
    if not np.isfinite(resel_count) or resel_count <= 0:
        raise PTFCEAdapterError(f"invalid resel count {resel_count!r}")
    value = float(resel_count)
    if value < MIN_RESEL_COUNT:
        raise PTFCEAdapterError(
            f"resel count {value:.4f} is below the minimum {MIN_RESEL_COUNT}; "
            "the analytic / parametric GRF approximation behind pTFCE is not "
            "meaningful for a map with this few resolution elements. The run is "
            "refused rather than clamped to a permissive threshold. Use a "
            "larger mask or an empirical / permutation correction."
        )
    warn = value < WARN_RESEL_COUNT
    return {
        "resel_count": value,
        "refused": False,
        "warn": warn,
        "min_resel_count": MIN_RESEL_COUNT,
        "warn_resel_count": WARN_RESEL_COUNT,
        "message": (
            f"resel count {value:.4f} is below {WARN_RESEL_COUNT}; the analytic "
            "GRF pTFCE approximation is at the edge of its validity for such a "
            "small mask and the corrected threshold should be read with caution"
            if warn
            else ""
        ),
    }


def parse_smoothest(output: str) -> dict[str, float]:
    """Parse FSL ``smoothest`` stdout into ``DLH`` / ``VOLUME`` / ``RESELS``."""
    params: dict[str, float] = {}
    for line in output.splitlines():
        match = _SMOOTHEST_PATTERN.match(line)
        if match:
            params[match.group(1)] = float(match.group(2))
    missing = {"DLH", "VOLUME", "RESELS"} - set(params)
    if missing:
        raise PTFCEAdapterError(
            f"could not parse {sorted(missing)} from the smoothest output: {output!r}"
        )
    for key, value in params.items():
        if not np.isfinite(value) or value <= 0:
            raise PTFCEAdapterError(
                f"smoothest parameter {key}={value!r} is not a finite positive number"
            )
    return params


# ---------------------------------------------------------------------------
# Resume / completeness
# ---------------------------------------------------------------------------


def is_complete(
    out_dir: str | os.PathLike[str],
    *,
    expected_input_hash: str,
    expected_model_hash: str,
    expected_cohort_hash: str,
) -> bool:
    """True only when the directory is complete and its inputs still match.

    All three expected hashes are **required**: a resume is only trusted when
    the caller recomputed the current input / model / cohort identity and it
    matches what the directory was produced from.
    """
    for name, value in (
        ("expected_input_hash", expected_input_hash),
        ("expected_model_hash", expected_model_hash),
        ("expected_cohort_hash", expected_cohort_hash),
    ):
        if not isinstance(value, str) or not value.strip():
            raise PTFCEAdapterError(
                f"{name} is required for a pTFCE resume check and must be a "
                "non-empty string"
            )
    path = Path(out_dir)
    status_path = path / "status.json"
    meta_path = path / "metadata.json"
    if not status_path.exists() or not meta_path.exists():
        return False
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if status.get("status") != "ok" or meta.get("status") != "ok":
        return False
    for payload in (status, meta):
        if payload.get("adapter_version") != PTFCE_ADAPTER_VERSION:
            return False
        if payload.get("pinned_ptfce_version") != PINNED_PTFCE_VERSION:
            return False
    if meta.get("input_z_hash") != expected_input_hash:
        return False
    if meta.get("model_hash") != expected_model_hash:
        return False
    if meta.get("cohort_hash") != expected_cohort_hash:
        return False
    if status.get("input_z_hash") != expected_input_hash:
        return False
    if status.get("model_hash") != expected_model_hash:
        return False
    if status.get("cohort_hash") != expected_cohort_hash:
        return False
    return all((path / name).exists() for name in REQUIRED_OUTPUTS)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=1, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _remove_known_artifacts(out_dir: Path) -> None:
    """Remove only this adapter's own artifacts (never unrelated files)."""
    for name in REQUIRED_OUTPUTS:
        target = out_dir / name
        if target.exists():
            target.unlink()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _require_contained(
    target: str | os.PathLike[str],
    allowed_root: str | os.PathLike[str],
    *,
    label: str,
) -> Path:
    """Resolve ``target`` and refuse anything outside ``allowed_root``."""
    if allowed_root is None or str(allowed_root).strip() == "":
        raise PTFCEAdapterError(
            f"{label}: an explicit allowed derivatives root is required"
        )
    target_path = Path(str(target)).expanduser()
    if target_path.is_symlink():
        raise PTFCEAdapterError(
            f"{label}: {target_path} is a symlink; refusing to write through it"
        )
    root_resolved = Path(str(allowed_root)).expanduser().resolve()
    target_resolved = target_path.resolve()
    if target_resolved == root_resolved:
        raise PTFCEAdapterError(
            f"{label}: {target_resolved} is the allowed root itself; a dedicated "
            "sub-directory is required"
        )
    if root_resolved not in target_resolved.parents:
        raise PTFCEAdapterError(
            f"{label}: {target_resolved} is outside the allowed derivatives root "
            f"{root_resolved}"
        )
    return target_resolved


def run_ptfce_one_sided(
    z_path: str | os.PathLike[str],
    mask_path: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
    config: PTFCEConfig,
    *,
    allowed_root: str | os.PathLike[str],
    contrast: str,
    input_z_hash: str,
    model_hash: str,
    cohort_hash: str,
    direction: str = "positive",
    source_contrast: str | None = None,
    extra_metadata: Mapping[str, Any] | None = None,
    force: bool = False,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Run smoothest + pTFCE on one validated one-sided Z map.

    ``direction`` is ``"positive"`` (the map is used as-is) or ``"negative"``
    (a sign-flipped copy is used; the flip is recorded in the metadata).

    ``allowed_root`` and the three identity hashes are **required**: the
    output directory must resolve inside the allowed derivatives root, and a
    resume is only trusted when the caller passes the hashes it recomputed for
    the current input map, model and cohort.
    """
    import nibabel as nib

    for name, value in (
        ("input_z_hash", input_z_hash),
        ("model_hash", model_hash),
        ("cohort_hash", cohort_hash),
    ):
        if not isinstance(value, str) or not value.strip():
            raise PTFCEAdapterError(
                f"{name} is required and must be a non-empty string"
            )

    # The contrast name is a path component of the caller's
    # ``ptfce_outputs/<contrast>-<direction>`` directory, so it is validated as
    # a safe single path component before anything is written.
    try:
        validate_safe_name(contrast, "contrast")
    except ValueError as exc:
        raise PTFCEAdapterError(str(exc)) from exc
    if source_contrast is not None:
        try:
            validate_safe_name(source_contrast, "source_contrast")
        except ValueError as exc:
            raise PTFCEAdapterError(str(exc)) from exc

    if direction not in ("positive", "negative"):
        raise PTFCEAdapterError(
            f"direction must be 'positive' or 'negative'; got {direction!r}"
        )
    sign = 1.0 if direction == "positive" else -1.0

    resolved_config = config.resolved()

    z_file = Path(z_path)
    mask_file = Path(mask_path)
    out_path = _require_contained(out_dir, allowed_root, label="pTFCE output directory")

    if not force and is_complete(
        out_path,
        expected_input_hash=input_z_hash,
        expected_model_hash=model_hash,
        expected_cohort_hash=cohort_hash,
    ):
        return {"contrast": contrast, "direction": direction, "status": "exists"}

    # -- validate the inputs before touching anything --------------------
    if not z_file.exists():
        raise PTFCEAdapterError(f"Z map not found: {z_file}")
    if not mask_file.exists():
        raise PTFCEAdapterError(f"mask not found: {mask_file}")

    z_image = nib.load(str(z_file))
    mask_image = nib.load(str(mask_file))
    z_data = np.asanyarray(z_image.dataobj, dtype=np.float64)
    mask_data = np.asanyarray(mask_image.dataobj, dtype=np.float64)
    if z_data.ndim != 3 or mask_data.ndim != 3:
        raise PTFCEAdapterError("the Z map and the mask must both be 3-D")
    if z_data.shape != mask_data.shape:
        raise PTFCEAdapterError(
            f"Z map shape {z_data.shape} != mask shape {mask_data.shape}"
        )
    if not np.allclose(z_image.affine, mask_image.affine, rtol=0.0, atol=1e-6):
        raise PTFCEAdapterError("Z map and mask affines do not match")
    if not np.all(np.isfinite(mask_data)):
        raise PTFCEAdapterError("the mask contains non-finite values")
    mask = mask_data > 0.5
    if not mask.any():
        raise PTFCEAdapterError("the pTFCE mask is empty")
    in_mask = z_data[mask]
    if not np.all(np.isfinite(in_mask)):
        raise PTFCEAdapterError(
            "the Z map has non-finite values inside the pTFCE mask; excluded / "
            "failed voxels must be outside the mask itself (no zero substitution)"
        )

    out_path.mkdir(parents=True, exist_ok=True)
    _remove_known_artifacts(out_path)

    # -- write the (possibly sign-flipped) one-sided input ----------------
    signed = np.zeros(z_data.shape, dtype=np.float32)
    signed[mask] = (sign * in_mask).astype(np.float32)
    signed_path = out_path / "zstat_input.nii.gz"
    _atomic_save_nifti(signed_path, signed, z_image.affine)

    run = runner or subprocess.run
    wall_start = time.perf_counter()

    # -- 1. FSL smoothest -------------------------------------------------
    smooth_command = [
        resolved_config.smoothest,
        "-z",
        str(signed_path),
        "-m",
        str(mask_file),
    ]
    _reject_randomise(smooth_command)
    smooth = run(smooth_command, capture_output=True, text=True, check=False)
    _atomic_write_text(out_path / "smoothest.txt", smooth.stdout or "")
    if smooth.returncode != 0:
        raise PTFCEAdapterError(
            f"smoothest failed (exit {smooth.returncode}): {(smooth.stderr or '')[-1500:]}"
        )
    params = parse_smoothest(smooth.stdout or "")
    _atomic_write_json(out_path / "smoothest.json", params)
    resel_count = params["VOLUME"] / params["RESELS"]
    resel_guard = check_resel_count(resel_count)

    # -- 2. R pTFCE -------------------------------------------------------
    env = dict(os.environ)
    env.pop("ALLOW_NAN", None)  # production always rejects NaN inside the mask
    env.update(
        {
            "OMP_NUM_THREADS": str(resolved_config.omp_threads),
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
        }
    )
    if resolved_config.r_library:
        env["R_LIBS_USER"] = str(resolved_config.r_library)
    r_command = [
        resolved_config.rscript,
        str(resolved_config.r_script),
        str(signed_path),
        str(mask_file),
        str(out_path),
        str(params["VOLUME"]),
        str(params["DLH"] * params["VOLUME"]),
        str(params["RESELS"]),
    ]
    _reject_randomise(r_command)
    r_start = time.perf_counter()
    result = run(r_command, capture_output=True, text=True, check=False, env=env)
    r_seconds = time.perf_counter() - r_start
    log = (result.stdout or "") + (result.stderr or "")
    _atomic_write_text(out_path / "rscript.log", log)
    if result.returncode != 0:
        raise PTFCEAdapterError(
            f"pTFCE failed (exit {result.returncode}): {log[-1500:]}"
        )

    summary_path = out_path / "summary.tsv"
    if not summary_path.exists():
        raise PTFCEAdapterError("the R step did not write summary.tsv")
    summary = _read_summary(summary_path)
    if str(summary.get("status")) != "ok":
        raise PTFCEAdapterError(f"pTFCE reported status {summary.get('status')!r}")
    if str(summary.get("ptfce_version")) != resolved_config.pinned_ptfce_version:
        raise PTFCEAdapterError(
            f"pTFCE version {summary.get('ptfce_version')!r} does not match the pin "
            f"{resolved_config.pinned_ptfce_version!r}"
        )

    # -- 3. FWER-corrected p and significance mask ------------------------
    enhanced_path = out_path / "enhanced_z.nii.gz"
    if not enhanced_path.exists():
        raise PTFCEAdapterError("the R step did not write enhanced_z.nii.gz")
    enhanced_image = nib.load(str(enhanced_path))
    enhanced_z = np.asanyarray(enhanced_image.dataobj, dtype=np.float64)
    if not np.all(np.isfinite(enhanced_z[mask])):
        raise PTFCEAdapterError("enhanced Z has non-finite values inside the mask")
    threshold = fwe_p2z(resel_count, resolved_config.alpha)
    fwer_p = fwe_z2p(resel_count, enhanced_z)
    significant = ((enhanced_z >= threshold) & mask).astype(np.uint8)

    fwer_path = out_path / "enhanced_z_fwer_p.nii.gz"
    _atomic_save_nifti(fwer_path, fwer_p.astype(np.float32), enhanced_image.affine)

    sig_path = out_path / "significant_mask.nii.gz"
    _atomic_save_nifti(sig_path, significant, enhanced_image.affine)

    wall_seconds = time.perf_counter() - wall_start

    metadata: dict[str, Any] = {
        "adapter_version": PTFCE_ADAPTER_VERSION,
        "status": "ok",
        "method": "pTFCE (analytic / parametric GRF)",
        "contrast": contrast,
        "source_contrast": source_contrast or contrast,
        "direction": direction,
        "sign_flip": sign,
        "one_sided": True,
        "two_sided_map": False,
        "alpha": resolved_config.alpha,
        "correction": "pTFCE within this map only",
        "correction_scope": (
            "analytic / parametric GRF FWER within this single map; NOT an "
            "empirical / permutation correction and NOT jointly corrected "
            "across maps, seeds or contrast directions"
        ),
        "permutations": "none (analytic GRF pTFCE)",
        "randomise_used": False,
        "input_z_hash": input_z_hash,
        "model_hash": model_hash,
        "cohort_hash": cohort_hash,
        "mask": str(mask_file),
        "z_input": str(z_file),
        "mask_voxel_count": int(np.count_nonzero(mask)),
        "smoothest": params,
        "resels": params["RESELS"],
        "resel_count": resel_count,
        "resel_guard": resel_guard,
        "resel_scope": (
            "FSL smoothest was run on this one-sided Z map with exactly this "
            "pTFCE mask (the run's brain mask AND the engine valid mask); "
            "DLH / VOLUME / RESELS therefore describe this map only and are "
            "not shared with any other map, seed or contrast direction"
        ),
        "grf_limitation": (
            "The analytic / parametric GRF approximation behind pTFCE is a "
            "higher-order approximation of the random-field excursion "
            "probability. It is known to be inaccurate for very small search "
            "volumes, for very low smoothness and near the mask boundary, and "
            "it is NOT an empirical / permutation correction. No unvalidated "
            "modification of the published formula is applied here: a resel "
            "count below the documented minimum is refused rather than clamped."
        ),
        "threshold_fwer_Z": threshold,
        "n_significant": int(np.count_nonzero(significant)),
        "min_fwer_p": float(np.min(fwer_p[mask])),
        "max_enhanced_z": float(np.max(enhanced_z[mask])),
        "pinned_ptfce_version": resolved_config.pinned_ptfce_version,
        "package_versions": {
            "pTFCE": str(summary.get("ptfce_version", "")),
            "R": str(summary.get("r_version", "")),
            "oro.nifti": str(summary.get("oro_nifti_version", "")),
            "mmand": str(summary.get("mmand_version", "")),
            "python": sys.version.split()[0],
            "numpy": np.__version__,
        },
        "config": resolved_config.to_dict(),
        "timing": {
            "r_seconds": float(r_seconds),
            "wall_seconds": float(wall_seconds),
            "r_elapsed_seconds": float(summary.get("elapsed_seconds", r_seconds)),
        },
    }
    if extra_metadata:
        metadata["extra"] = dict(extra_metadata)
    metadata["calibration"] = dict(
        calibration_stamp(
            str((extra_metadata or {}).get("estimator", "")),
            "ptfce",
            acknowledged=bool((extra_metadata or {}).get("research_acknowledged", False)),
        )
    )
    if resel_guard["warn"]:
        metadata["warnings"] = [resel_guard["message"]]

    _atomic_write_json(out_path / "metadata.json", metadata)
    _atomic_write_json(
        out_path / "status.json",
        {
            "adapter_version": PTFCE_ADAPTER_VERSION,
            "pinned_ptfce_version": resolved_config.pinned_ptfce_version,
            "status": "ok",
            "contrast": contrast,
            "direction": direction,
            "sign_flip": sign,
            "input_z_hash": input_z_hash,
            "model_hash": model_hash,
            "cohort_hash": cohort_hash,
            "resels": params["RESELS"],
            "resel_count": resel_count,
            "resel_warn": bool(resel_guard["warn"]),
            "threshold_fwer_Z": threshold,
            "n_significant": int(np.count_nonzero(significant)),
            "calibration_status": CALIBRATION_STATUS,
        },
    )
    return {
        "contrast": contrast,
        "direction": direction,
        "status": "ok",
        "n_significant": int(np.count_nonzero(significant)),
        "threshold_fwer_Z": threshold,
        "resel_count": resel_count,
        "resel_warn": bool(resel_guard["warn"]),
        "calibration_status": CALIBRATION_STATUS,
    }


def _atomic_save_nifti(path: Path, data: np.ndarray, affine: np.ndarray) -> None:
    import nibabel as nib

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp_nifti_path(path)
    nib.save(nib.Nifti1Image(data, affine), str(tmp))
    os.replace(tmp, path)


def _temp_nifti_path(path: Path) -> Path:
    """A sibling temp path that still ends in ``.nii.gz`` for nibabel."""
    name = path.name
    if name.endswith(".nii.gz"):
        return path.with_name(f".{name[: -len('.nii.gz')]}.part.nii.gz")
    return path.with_name(f".{path.stem}.part{path.suffix}")


def _reject_randomise(command: Sequence[str]) -> None:
    for argument in command:
        if "randomise" in str(argument).lower():
            raise PTFCEAdapterError(
                f"refusing to run a randomise command in the pTFCE path: {command!r}"
            )


def _read_summary(path: Path) -> dict[str, str]:
    summary: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 2 or parts[0] == "key":
            continue
        summary[parts[0]] = parts[1]
    return summary
