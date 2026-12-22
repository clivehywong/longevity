#!/usr/bin/env python3
"""Synthetic Python/R cross-check of the corrected pTFCE ``fwe_p2z`` boundary.

What this driver is
-------------------
A small, permanent, **synthetic** comparison between

* the corrected Python helpers ``fwe_p2z`` / ``fwe_z2p`` in
  ``neuconn_app/utils/group_ptfce_adapter.py`` (the no-solution guard now uses
  the value the formula actually reaches at ``Z = 2``,
  ``FWE_P2Z_MAX_TARGET = exp(-2) * 3``, instead of the wrong ``0.5``), and
* the **pinned** R package ``pTFCE`` (``fwe.p2z`` / ``fwe.z2p``) in the durable
  library named by the project configuration.

It evaluates a fixed grid of scalar cases -- boundary / ULP cases around
``exp(-2) * 3``, representative solvable targets and targets **outside** the
solvable domain -- in both languages, records the raw numbers each side
produced, and classifies every case.

What this driver is **not**
---------------------------
* No image, no map, no mask, no subject data, no inference, no ``smoothest``
  and no ``randomise``.  Only the two exported scalar helpers are called.
* **No global Python/R parity claim.**  The comparison covers exactly the cases
  in the grid, and the disagreements it records are deliberate: the Python
  adapter refuses targets the pinned R helper accepts but cannot solve.
* No change to any execution behaviour.  The adapter is imported, never
  modified; nothing is written outside the requested output directory.

Which cases R accepts and Python intentionally refuses
------------------------------------------------------
The pinned ``fwe.p2z`` body is::

    p = FWEP/(resel_count * 0.11694)
    if (p > 0.5) return(0)
    else { l = 2; u = 100; z = 0
           while (u - l > 0.001) { z = (u + l)/2
                                   pp = exp(-0.5*z*z)*(z*z - 1)
                                   if (pp < p) u = z else l = z } }
    return(z)

``exp(-Z^2/2) * (Z^2 - 1)`` is strictly decreasing on ``Z >= 2`` and reaches
``exp(-2) * 3 = 0.4060058497098381`` at ``Z = 2``.  Therefore a target above
that value has **no** solution at or above ``Z = 2``, and R still answers:

* target in ``(exp(-2) * 3, 0.5]`` -- the bisection can never satisfy
  ``pp >= p``, so ``l`` never moves and the search collapses onto its floor:
  R returns a threshold of ~``2.0`` that is **not** a solution;
* target ``> 0.5`` -- R returns ``0``, a threshold that makes every voxel
  significant.

Both are permissive answers to an unsolvable request.  The Python guard refuses
exactly those targets (``PTFCEAdapterError``), which is the intentional
disagreement this cross-check records.  A tolerance band is deliberately *not*
applied: equality at the boundary is solvable and accepted, one ULP below is
accepted, one ULP above is refused.

Tolerance
---------
Root comparisons use a **1e-3** tolerance, never 1e-6: the pinned bisection
stops when its bracket is ``0.001`` wide, so its returned ``Z`` is only
guaranteed to lie **within that final <= 0.001-wide bracket (<= 1e-3)**.
Demanding 1e-6 would compare against an artefact of the solver's stopping rule,
not against the mathematics.

Usage
-----
    python script/ptfce_fwe_crosscheck.py --out-dir <dir>
    python script/ptfce_fwe_crosscheck.py --out-dir <dir> --python-only

``--python-only`` skips the R step and checks only the Python-side expectations
(used by the focused tests, which never need R).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402
import yaml  # noqa: E402

from neuconn_app.utils import group_ptfce_adapter as adapter  # noqa: E402

__all__ = [
    "SCHEMA",
    "ROOT_TOLERANCE",
    "COLLAPSE_RESIDUAL_MIN",
    "Z2P_REL_TOLERANCE",
    "Z2P_ABS_TOLERANCE",
    "Case",
    "build_cases",
    "excursion",
    "target_of",
    "independent_root",
    "fwep_for_target",
    "load_tool_config",
    "evaluate_python",
    "run_r",
    "compare",
    "main",
]

#: Environment variables removed before R starts.  They are prepended to
#: ``.libPaths()`` and could shadow the configured durable library, so the pin
#: would no longer be reproducible.  ``R_LIBS_USER`` is *kept* (and set to the
#: configured value).
CLEARED_R_ENV_VARS = ("R_LIBS", "R_LIBS_SITE")

#: Report schema identifier.
SCHEMA = "ptfce-fwe-crosscheck/1"

#: R cross-check script shipped next to this driver.
R_SCRIPT = REPO_ROOT / "script" / "ptfce_fwe_crosscheck.R"

#: Project configuration -- the single sanctioned place for concrete tool paths.
DEFAULT_CONFIG = REPO_ROOT / "neuconn_app" / "config" / "longevity_config.yaml"

#: Root comparison tolerance.  The pinned R bisection stops once its bracket is
#: ``0.001`` wide, so its returned ``Z`` is only guaranteed to lie within that
#: final <= 0.001-wide bracket (<= 1e-3); 1e-6 would compare against the
#: solver's stopping rule instead of the mathematics.
ROOT_TOLERANCE = 1.0e-3

#: Smallest residual that counts as a *nontrivial* miss in the collapsed band.
#: It sits far above the float64 spacing of the boundary target (~5.6e-17), so a
#: returned ``Z`` whose excursion value differs from the requested target by more
#: than this cannot be explained by rounding.  Combined with the
#: "within 1e-3 of ``FWE_P2Z_Z_MIN``" check it makes an arbitrary nonzero return
#: from a changed R body fail.
COLLAPSE_RESIDUAL_MIN = 1.0e-6

#: ``fwe_z2p`` / ``fwe.z2p`` are closed-form (no solver), so they are compared
#: far more tightly than the roots.
Z2P_REL_TOLERANCE = 1.0e-12
Z2P_ABS_TOLERANCE = 1.0e-15

#: Iterations of the independent reference bisection (double precision).
INDEPENDENT_ROOT_ITERATIONS = 200

#: The published pTFCE constant used by both implementations.
P_COEFFICIENT = 0.11694

#: Expected classification of a case.
AGREE = "agree"
PY_REFUSES_UNSOLVABLE = "python_refuses_unsolvable_target"
PY_REFUSES_INVALID_INPUT = "python_refuses_invalid_input"
R_ERROR_PYTHON_VALUE = "r_error_python_value"


# ---------------------------------------------------------------------------
# Independent reference maths (no adapter code, no numpy)
# ---------------------------------------------------------------------------


def excursion(z: float) -> float:
    """``exp(-Z^2 / 2) * (Z^2 - 1)`` evaluated with :func:`math.exp`."""
    return math.exp(-0.5 * z * z) * (z * z - 1.0)


def target_of(resel_count: float, fwep: float) -> float:
    """The FWER target both implementations solve for."""
    return fwep / (resel_count * P_COEFFICIENT)


def independent_root(
    target: float,
    *,
    lo: float = 2.0,
    hi: float = 100.0,
    iterations: int = INDEPENDENT_ROOT_ITERATIONS,
) -> float | None:
    """Reference root of ``excursion(z) = target`` on ``[lo, hi]``.

    Plain bisection on a strictly decreasing function, written independently of
    the adapter (different exp implementation, different loop, no shared code).
    Returns ``None`` when the target cannot be reached on the domain, which is
    exactly the condition the corrected Python guard refuses.
    """
    if not math.isfinite(target):
        return None
    lower_value = excursion(lo) - target
    if lower_value < 0.0:
        return None  # unreachable at or above Z = lo
    if lower_value == 0.0:
        return lo
    if excursion(hi) - target > 0.0:
        return None  # unreachable at or below Z = hi
    left, right = lo, hi
    for _ in range(iterations):
        middle = (left + right) / 2.0
        if excursion(middle) - target < 0.0:
            right = middle
        else:
            left = middle
    return (left + right) / 2.0


def fwep_for_target(resel_count: float, target: float) -> float:
    """A FWER level whose float64 target is *exactly* ``target``.

    The round trip ``fwep / (resel * 0.11694)`` is not always exact, so the
    nearest float64 neighbours are probed and the first level that lands exactly
    on ``target`` is returned.  Raises when no level in ``(0, 1)`` reproduces it.
    """
    scale = resel_count * P_COEFFICIENT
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


# ---------------------------------------------------------------------------
# Synthetic case grid
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """One synthetic scalar case evaluated in both languages."""

    case_id: str
    kind: str  # "p2z" | "z2p"
    resel_count: float
    value: float
    expected: str
    note: str

    def as_row(self) -> dict[str, str]:
        return {
            "case_id": self.case_id,
            "kind": self.kind,
            "resel_count": f"{self.resel_count:.17g}",
            "value": f"{self.value:.17g}",
            "expected": self.expected,
            "note": self.note,
        }


def _boundary_cases() -> list[Case]:
    """Boundary / ULP cases around ``exp(-2) * 3`` for several resel counts."""
    boundary = adapter.FWE_P2Z_MAX_TARGET
    above = math.nextafter(boundary, math.inf)
    below = math.nextafter(boundary, -math.inf)
    cases: list[Case] = []
    for resel_count in (1.2, 2.0, 5.0, 10.0):
        tag = f"resel{resel_count:g}"
        cases.append(
            Case(
                case_id=f"p2z-boundary-exact-{tag}",
                kind="p2z",
                resel_count=resel_count,
                value=fwep_for_target(resel_count, boundary),
                expected=AGREE,
                note="target exactly at exp(-2)*3: solvable, both sides accept",
            )
        )
        cases.append(
            Case(
                case_id=f"p2z-boundary-minus-1ulp-{tag}",
                kind="p2z",
                resel_count=resel_count,
                value=fwep_for_target(resel_count, below),
                expected=AGREE,
                note="one ULP below the boundary: solvable, both sides accept",
            )
        )
        cases.append(
            Case(
                case_id=f"p2z-boundary-plus-1ulp-{tag}",
                kind="p2z",
                resel_count=resel_count,
                value=fwep_for_target(resel_count, above),
                expected=PY_REFUSES_UNSOLVABLE,
                note=(
                    "one ULP above the boundary: unreachable at or above Z = 2; "
                    "Python refuses, R returns a collapsed threshold"
                ),
            )
        )
    return cases


def _solvable_cases() -> list[Case]:
    """Representative solvable targets (default and non-default FWER levels)."""
    pairs = [
        (1.2, 0.05),
        (2.0, 0.05),
        (5.0, 0.05),
        (10.0, 0.05),
        (50.0, 0.05),
        (100.0, 0.05),
        (1000.0, 0.05),
        (292019.0 / 111.183, 0.05),
        (1.2, 0.01),
        (10.0, 0.10),
        (100.0, 0.25),
        (10.0, 0.45),
    ]
    return [
        Case(
            case_id=f"p2z-solvable-resel{resel:g}-fwep{fwep:g}",
            kind="p2z",
            resel_count=resel,
            value=fwep,
            expected=AGREE,
            note="representative solvable target",
        )
        for resel, fwep in pairs
    ]


def _unsolvable_cases() -> list[Case]:
    """Targets outside the solvable domain: R answers, Python refuses."""
    cases = [
        Case(
            case_id="p2z-unsolvable-resel1.2-fwep0.06",
            kind="p2z",
            resel_count=1.2,
            value=0.06,
            expected=PY_REFUSES_UNSOLVABLE,
            note=(
                "the representative formerly-broken case: target in "
                "(exp(-2)*3, 0.5], R collapses onto its Z = 2 search floor"
            ),
        ),
        Case(
            case_id="p2z-unsolvable-resel2-fwep0.1",
            kind="p2z",
            resel_count=2.0,
            value=0.10,
            expected=PY_REFUSES_UNSOLVABLE,
            note="target in (exp(-2)*3, 0.5]: R collapses onto its search floor",
        ),
        Case(
            case_id="p2z-unsolvable-resel1.2-target0.5",
            kind="p2z",
            resel_count=1.2,
            value=fwep_for_target(1.2, 0.5),
            expected=PY_REFUSES_UNSOLVABLE,
            note=(
                "target exactly 0.5, the closed upper bound of the pre-fix band: "
                "R's `p > 0.5` guard does not fire, so R collapses onto its floor"
            ),
        ),
        Case(
            case_id="p2z-unsolvable-resel5-fwep0.3",
            kind="p2z",
            resel_count=5.0,
            value=0.30,
            expected=PY_REFUSES_UNSOLVABLE,
            note="target above 0.5: R returns the threshold 0 (everything significant)",
        ),
        Case(
            case_id="p2z-unsolvable-resel2-fwep0.2",
            kind="p2z",
            resel_count=2.0,
            value=0.20,
            expected=PY_REFUSES_UNSOLVABLE,
            note="target above 0.5: R returns the threshold 0",
        ),
        Case(
            case_id="p2z-unsolvable-resel1.2-fwep0.5",
            kind="p2z",
            resel_count=1.2,
            value=0.50,
            expected=PY_REFUSES_UNSOLVABLE,
            note="target far above 0.5: R returns the threshold 0",
        ),
        Case(
            case_id="p2z-unsolvable-resel10-fwep0.9",
            kind="p2z",
            resel_count=10.0,
            value=0.90,
            expected=PY_REFUSES_UNSOLVABLE,
            note="target above 0.5: R returns the threshold 0",
        ),
    ]
    return cases


def _invalid_input_cases() -> list[Case]:
    """Inputs the Python adapter refuses outright and R still answers."""
    return [
        Case(
            case_id="p2z-invalid-fwep0",
            kind="p2z",
            resel_count=10.0,
            value=0.0,
            expected=PY_REFUSES_INVALID_INPUT,
            note=(
                "degenerate (non-positive) target: Python refuses; R's bisection "
                "runs to its upper bound and returns ~100"
            ),
        ),
        Case(
            case_id="p2z-invalid-fwep1.5",
            kind="p2z",
            resel_count=10.0,
            value=1.5,
            expected=PY_REFUSES_INVALID_INPUT,
            note=(
                "FWER level outside (0, 1): Python refuses; R has no such guard "
                "and returns the threshold 0"
            ),
        ),
    ]


def _z2p_cases() -> list[Case]:
    """Closed-form Z -> FWER-corrected p cases (no solver involved)."""
    cases: list[Case] = []
    for resel in (1.2, 10.0, 292019.0 / 111.183):
        for z in (1.5, 1.9, 2.0, 2.5, 3.0, 4.0, 5.0, 8.0, 10.0, 20.0):
            cases.append(
                Case(
                    case_id=f"z2p-resel{resel:g}-z{z:g}",
                    kind="z2p",
                    resel_count=resel,
                    value=z,
                    expected=AGREE,
                    note="closed-form conversion",
                )
            )
    cases.append(
        Case(
            case_id="z2p-capped-resel1000-z2",
            kind="z2p",
            resel_count=1000.0,
            value=2.0,
            expected=AGREE,
            note="large resel count: the result is capped at 1 on both sides",
        )
    )
    cases.append(
        Case(
            case_id="z2p-nan-z",
            kind="z2p",
            resel_count=10.0,
            value=float("nan"),
            expected=R_ERROR_PYTHON_VALUE,
            note=(
                "non-finite Z: R raises (missing value where TRUE/FALSE needed); "
                "the Python helper maps a Z below 2 -- NaN included -- to p = 1. "
                "Recorded, not changed."
            ),
        )
    )
    return cases


def build_cases() -> list[Case]:
    """The full deterministic synthetic grid."""
    return (
        _boundary_cases()
        + _solvable_cases()
        + _unsolvable_cases()
        + _invalid_input_cases()
        + _z2p_cases()
    )


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def load_tool_config(config_path: Path = DEFAULT_CONFIG) -> dict[str, str]:
    """Read the configured pTFCE tool paths.

    Only the values from the configuration file are used; nothing is defaulted
    and no path is invented here.
    """
    payload = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    tools = payload.get("external_tools")
    if not isinstance(tools, dict):
        raise SystemExit(f"{config_path} has no external_tools section")
    resolved: dict[str, str] = {}
    for key in ("ptfce_rscript", "ptfce_r_library", "ptfce_smoothest"):
        value = str(tools.get(key, "") or "").strip()
        if not value:
            raise SystemExit(f"{config_path}: {key} is not configured")
        if "${" in value:
            raise SystemExit(f"{config_path}: {key} is an unexpanded template")
        if not Path(value).is_absolute():
            raise SystemExit(f"{config_path}: {key} must be an absolute path")
        resolved[key] = value
    return resolved


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def evaluate_python(case: Case) -> dict[str, Any]:
    """Evaluate one case with the adapter helpers (no external tool)."""
    record: dict[str, Any] = {
        "status": "ok",
        "result": None,
        "target": None,
        "message": "",
    }
    if case.kind == "p2z":
        record["target"] = target_of(case.resel_count, case.value)
        try:
            record["result"] = adapter.fwe_p2z(case.resel_count, case.value)
        except adapter.PTFCEAdapterError as exc:
            record["status"] = "refused"
            record["message"] = str(exc)
    elif case.kind == "z2p":
        record["result"] = float(
            adapter.fwe_z2p(case.resel_count, np.array([case.value], dtype=np.float64))[0]
        )
    else:  # pragma: no cover - guarded by build_cases
        raise SystemExit(f"unknown case kind {case.kind!r}")
    return record


def _write_cases(path: Path, cases: Sequence[Case]) -> None:
    header = ("case_id", "kind", "resel_count", "value", "expected", "note")
    lines = ["\t".join(header)]
    for case in cases:
        row = case.as_row()
        lines.append("\t".join(row[name] for name in header))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_r(
    *,
    rscript: str,
    r_library: str,
    cases_path: Path,
    out_path: Path,
    provenance_path: Path,
    sources_path: Path,
) -> dict[str, Any]:
    """Run the shipped R cross-check script and return the raw invocation record.

    The environment is scrubbed so the **configured durable library is the only
    user library R can see**: ``R_LIBS`` and ``R_LIBS_SITE`` are removed (they
    would be prepended to ``.libPaths()`` and could shadow the pin), while
    ``R_LIBS_USER`` is set to the configured value.  The R script records
    ``find.package("pTFCE")``, the loaded namespace path and the actual
    ``.libPaths()`` so the evidence proves which installation produced the
    numbers.
    """
    env = dict(os.environ)
    inherited_shadowing = {
        name: name in env for name in CLEARED_R_ENV_VARS
    }
    for shadowing in CLEARED_R_ENV_VARS:
        env.pop(shadowing, None)
    env["R_LIBS_USER"] = str(r_library)
    env["OMP_NUM_THREADS"] = "1"
    env["OPENBLAS_NUM_THREADS"] = "1"
    env["MKL_NUM_THREADS"] = "1"
    command = [
        str(rscript),
        str(R_SCRIPT),
        str(cases_path),
        str(out_path),
        str(provenance_path),
        str(sources_path),
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, check=False, env=env
    )
    return {
        "command": command,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "cleared_environment": list(CLEARED_R_ENV_VARS),
        "inherited_shadowing_present": inherited_shadowing,
        "r_libs_user": str(r_library),
        # Exactly what the child process was handed for the three library
        # variables.  R itself repopulates R_LIBS_SITE from its own Renviron
        # defaults at startup, so this driver-side record -- not R's own view --
        # is the evidence that no inherited value could shadow the pin.
        "child_environment_library_variables": {
            name: env.get(name, "<absent>")
            for name in ("R_LIBS", "R_LIBS_SITE", "R_LIBS_USER")
        },
    }


def _parse_r_out(path: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return rows
    header = lines[0].split("\t")
    for line in lines[1:]:
        if not line.strip():
            continue
        fields = line.split("\t")
        record = dict(zip(header, fields))
        case_id = record.get("case_id", "")
        rows[case_id] = {
            "status": record.get("r_status", ""),
            "result": _maybe_float(record.get("r_result")),
            "target": _maybe_float(record.get("r_target")),
            "message": record.get("r_message", ""),
        }
    return rows


def _maybe_float(text: str | None) -> float | None:
    if text is None:
        return None
    text = text.strip()
    if text in ("", "NA"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_provenance(path: Path) -> dict[str, str]:
    payload: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" not in line:
            continue
        name, _, value = line.partition("=")
        payload[name.strip()] = value.strip()
    return payload


def _close(left: float, right: float) -> bool:
    """Closed-form comparison (no solver involved)."""
    return abs(left - right) <= max(
        Z2P_ABS_TOLERANCE, Z2P_REL_TOLERANCE * max(abs(left), abs(right))
    )


def compare(
    cases: Sequence[Case],
    r_rows: dict[str, dict[str, Any]] | None,
    *,
    python_only: bool = False,
) -> list[dict[str, Any]]:
    """Classify every case from the recorded Python and R results."""
    records: list[dict[str, Any]] = []
    for case in cases:
        python = evaluate_python(case)
        r_row = None if python_only else (r_rows or {}).get(case.case_id)
        record: dict[str, Any] = {
            "case_id": case.case_id,
            "kind": case.kind,
            "resel_count": case.resel_count,
            "value": case.value,
            "value_repr": repr(case.value),
            "expected": case.expected,
            "note": case.note,
            "python": {
                "status": python["status"],
                "result": python["result"],
                "result_repr": repr(python["result"]),
                "target": python["target"],
                "target_repr": repr(python["target"]),
                "message": python["message"],
            },
            "r": r_row,
            "checks": {},
        }

        if python_only:
            record.update(_classify_python_only(case, python))
        elif case.kind == "p2z":
            record.update(_classify_p2z(case, python, r_row))
        else:
            record.update(_classify_z2p(case, python, r_row))

        record["ok"] = record["classification"] == case.expected and all(
            bool(value) for value in record["checks"].values()
        )
        records.append(record)
    return records


def _classify_python_only(case: Case, python: dict[str, Any]) -> dict[str, Any]:
    """Python-side expectation only (used by ``--python-only`` and the tests)."""
    checks: dict[str, bool] = {}
    detail: dict[str, Any] = {"checks": checks}
    python_ok = python["status"] == "ok"
    target = python["target"]
    if case.kind == "p2z" and target is not None:
        reference = independent_root(target)
        detail["independent_root"] = reference
        detail["target_solvable_on_domain"] = reference is not None
        detail["python_target"] = target
        detail["python_target_hex"] = float(target).hex()

    if case.expected == AGREE:
        checks["python_accepts"] = python_ok
        if case.kind == "p2z" and python_ok:
            reference = detail.get("independent_root")
            checks["python_root_matches_independent"] = (
                reference is not None
                and abs(python["result"] - reference) <= ROOT_TOLERANCE
            )
            detail["python_residual"] = (
                abs(excursion(python["result"]) - target) if target is not None else None
            )
    elif case.expected == PY_REFUSES_UNSOLVABLE:
        checks["python_refuses"] = not python_ok
        checks["target_is_unreachable_on_domain"] = (
            detail.get("target_solvable_on_domain") is False
        )
    elif case.expected == PY_REFUSES_INVALID_INPUT:
        checks["python_refuses"] = not python_ok
    else:  # R_ERROR_PYTHON_VALUE
        checks["python_accepts"] = python_ok

    detail["classification"] = (
        case.expected if all(checks.values()) else "unexpected_disagreement"
    )
    return detail


def _classify_p2z(
    case: Case, python: dict[str, Any], r_row: dict[str, Any] | None
) -> dict[str, Any]:
    target = python["target"]
    checks: dict[str, bool] = {}
    reference = independent_root(target) if target is not None else None
    detail: dict[str, Any] = {
        "python_target": target,
        "python_target_hex": float(target).hex() if target is not None else None,
        "independent_root": reference,
        "target_solvable_on_domain": reference is not None,
        "checks": checks,
    }

    if r_row is None:
        checks["r_result_present"] = False
        detail["classification"] = "r_missing"
        return detail

    r_target = r_row.get("target")
    r_result = r_row.get("result")
    r_ok = r_row.get("status") == "ok"
    checks["r_result_present"] = r_ok
    detail["r_target"] = r_target
    detail["r_target_bit_identical_to_python"] = (
        r_target is not None and target is not None and r_target == target
    )
    # Both sides must be solving for the *same* float64 target before any
    # disagreement can be interpreted.
    checks["r_target_bit_identical_to_python"] = bool(
        detail["r_target_bit_identical_to_python"]
    )
    if r_target is not None:
        r_reference = independent_root(r_target)
        detail["r_target_solvable_on_domain"] = r_reference is not None
        detail["r_independent_root"] = r_reference
    if r_result is not None:
        detail["r_result_residual"] = abs(excursion(r_result) - (r_target if r_target is not None else target))
        detail["r_zero_threshold"] = r_result == 0.0

    python_ok = python["status"] == "ok"

    if case.expected == AGREE:
        checks["python_accepts"] = python_ok
        checks["r_accepts"] = r_ok and r_result is not None
        if python_ok and r_ok and r_result is not None and reference is not None:
            checks["python_root_matches_independent"] = (
                abs(python["result"] - reference) <= ROOT_TOLERANCE
            )
            checks["r_root_matches_independent"] = (
                abs(r_result - reference) <= ROOT_TOLERANCE
            )
            checks["python_r_root_agreement"] = (
                abs(python["result"] - r_result) <= ROOT_TOLERANCE
            )
            detail["python_r_root_difference"] = abs(python["result"] - r_result)
            detail["python_offset_from_independent_root"] = abs(
                python["result"] - reference
            )
            detail["r_offset_from_independent_root"] = abs(r_result - reference)
            detail["python_residual"] = abs(excursion(python["result"]) - target)
        detail["classification"] = (
            AGREE if all(checks.values()) else "unexpected_disagreement"
        )
        return detail

    if case.expected in (PY_REFUSES_UNSOLVABLE, PY_REFUSES_INVALID_INPUT):
        checks["python_refuses"] = not python_ok
        checks["r_accepts"] = r_ok and r_result is not None
        if case.expected == PY_REFUSES_UNSOLVABLE:
            checks["target_is_unreachable_on_domain"] = reference is None
            band = (
                "zero_threshold"
                if (r_result == 0.0)
                else "collapsed_on_search_floor"
            )
            detail["r_band"] = band
            checks["r_result_is_not_a_domain_solution"] = (
                detail.get("r_target_solvable_on_domain") is False
            )
            if band == "collapsed_on_search_floor":
                # A collapsed search is only a *collapse* if the returned Z sits
                # on the search floor and demonstrably misses the target.  An
                # arbitrary nonzero return from a changed R body fails here.
                detail["r_result_offset_from_z_min"] = abs(
                    r_result - adapter.FWE_P2Z_Z_MIN
                )
                checks["r_result_within_root_tolerance_of_z_min"] = (
                    detail["r_result_offset_from_z_min"] <= ROOT_TOLERANCE
                )
                checks["r_result_residual_is_nontrivial"] = (
                    detail.get("r_result_residual") is not None
                    and detail["r_result_residual"] > COLLAPSE_RESIDUAL_MIN
                )
            else:
                checks["r_result_is_zero_threshold"] = r_result == 0.0
        detail["classification"] = (
            case.expected
            if all(checks.values())
            else "unexpected_disagreement"
        )
        return detail

    # R error expected (not used by any p2z case today).
    checks["r_errors"] = not r_ok
    detail["classification"] = (
        case.expected if all(checks.values()) else "unexpected_disagreement"
    )
    return detail


def _classify_z2p(
    case: Case, python: dict[str, Any], r_row: dict[str, Any] | None
) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    detail: dict[str, Any] = {"checks": checks}
    if r_row is None:
        checks["r_result_present"] = False
        detail["classification"] = "r_missing"
        return detail

    r_ok = r_row.get("status") == "ok"
    r_result = r_row.get("result")
    python_ok = python["status"] == "ok"

    if case.expected == AGREE:
        checks["python_accepts"] = python_ok
        checks["r_accepts"] = r_ok and r_result is not None
        if python_ok and r_ok and r_result is not None:
            checks["python_r_value_agreement"] = _close(python["result"], r_result)
            detail["python_r_absolute_difference"] = abs(python["result"] - r_result)
            detail["python_r_relative_difference"] = (
                abs(python["result"] - r_result) / max(abs(r_result), 1e-300)
                if r_result != 0.0
                else 0.0
            )
        detail["classification"] = (
            AGREE if all(checks.values()) else "unexpected_disagreement"
        )
        return detail

    # R error expected: Python still returns a value.
    checks["python_accepts"] = python_ok
    checks["r_errors"] = not r_ok
    detail["r_message"] = r_row.get("message", "")
    detail["classification"] = (
        case.expected if all(checks.values()) else "unexpected_disagreement"
    )
    return detail


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _python_environment() -> dict[str, Any]:
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "numpy_version": np.__version__,
        "adapter_version": adapter.PTFCE_ADAPTER_VERSION,
        "pinned_ptfce_version": adapter.PINNED_PTFCE_VERSION,
        "fwe_p2z_z_min": adapter.FWE_P2Z_Z_MIN,
        "fwe_p2z_z_max": adapter.FWE_P2Z_Z_MAX,
        "boundary": adapter.FWE_P2Z_MAX_TARGET,
        "boundary_repr": repr(adapter.FWE_P2Z_MAX_TARGET),
        "boundary_hex": float(adapter.FWE_P2Z_MAX_TARGET).hex(),
        "pre_fix_unsafe_target_max": adapter.PRE_FIX_UNSAFE_TARGET_MAX,
    }


def _summary(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    records = list(records)
    root_differences = [
        record["python_r_root_difference"]
        for record in records
        if "python_r_root_difference" in record
    ]
    z2p_differences = [
        record["python_r_absolute_difference"]
        for record in records
        if "python_r_absolute_difference" in record
    ]
    return {
        "n_cases": len(records),
        "n_ok": sum(1 for record in records if record["ok"]),
        "n_not_ok": sum(1 for record in records if not record["ok"]),
        "n_agree": sum(1 for record in records if record["classification"] == AGREE),
        "n_python_refuses_unsolvable_target": sum(
            1
            for record in records
            if record["classification"] == PY_REFUSES_UNSOLVABLE
        ),
        "n_python_refuses_invalid_input": sum(
            1
            for record in records
            if record["classification"] == PY_REFUSES_INVALID_INPUT
        ),
        "n_r_error_python_value": sum(
            1 for record in records if record["classification"] == R_ERROR_PYTHON_VALUE
        ),
        "n_unexpected_disagreement": sum(
            1
            for record in records
            if record["classification"] in ("unexpected_disagreement", "r_missing")
        ),
        "max_python_r_root_difference": max(root_differences) if root_differences else None,
        "max_python_r_z2p_absolute_difference": (
            max(z2p_differences) if z2p_differences else None
        ),
    }


def _section(text: str, start_marker: str, end_marker: str) -> str:
    """The slice of ``text`` between two markers (empty when absent)."""
    start = text.find(start_marker)
    if start < 0:
        return ""
    start += len(start_marker)
    end = text.find(end_marker, start)
    return text[start:] if end < 0 else text[start:end]


def _target_identity_holds(
    cases: Sequence[Case], r_rows: dict[str, dict[str, Any]] | None
) -> bool:
    """True when R's own target is bit-identical to Python's for every p2z case."""
    if r_rows is None:
        return False
    checked = 0
    for case in cases:
        if case.kind != "p2z":
            continue
        row = r_rows.get(case.case_id)
        if row is None or row.get("target") is None:
            return False
        if row["target"] != target_of(case.resel_count, case.value):
            return False
        checked += 1
    return checked > 0


def _disagreement_preconditions(
    *,
    sources_text: str,
    r_rows: dict[str, dict[str, Any]] | None,
    cases: Sequence[Case],
) -> dict[str, bool]:
    """Facts that must hold **before** any R/Python disagreement is interpreted.

    * the deparsed pinned ``fwe.p2z`` body really contains the ``p > 0.5`` guard
      and the ``while (u - l > 0.001)`` bisection -- otherwise the recorded
      "collapsed on the search floor" / "zero threshold" reading describes a
      different function;
    * R and Python computed a bit-identical target for every ``p2z`` case --
      otherwise the two sides are not solving the same request.
    """
    body = _section(
        sources_text, "---- pTFCE::fwe.p2z ----", "---- pTFCE::fwe.z2p ----"
    )
    return {
        "r_fwe_p2z_body_recorded": bool(body.strip()),
        "r_fwe_p2z_body_has_expected_guard": "if (p > 0.5)" in body,
        "r_fwe_p2z_body_has_expected_loop": "while (u - l > 0.001)" in body,
        "r_target_bit_identical_for_every_p2z_case": _target_identity_holds(
            cases, r_rows
        ),
    }


def _library_resolution(
    provenance: dict[str, str],
    configured_library: str,
    invocation: dict[str, Any] | None,
) -> dict[str, Any]:
    """Where R actually resolved the packages from, and what it was handed.

    ``r_libs`` / ``r_libs_site`` / ``r_libs_user`` are **R's own startup view**:
    R repopulates ``R_LIBS_SITE`` from its Renviron defaults, so those values are
    provenance, not proof that nothing was inherited.  The proof is
    ``child_environment_library_variables`` (what the driver actually passed) plus
    the resolved package paths.
    """
    try:
        configured_resolved = Path(configured_library).resolve()
    except OSError:  # pragma: no cover - defensive
        configured_resolved = Path(configured_library)

    def _under(text: str) -> bool:
        if not text or text in ("not found", "not loaded"):
            return False
        try:
            path = Path(text).resolve()
        except OSError:  # pragma: no cover - defensive
            return False
        return path == configured_resolved or configured_resolved in path.parents

    found = provenance.get("find_package_ptfce", "")
    namespace = provenance.get("ptfce_namespace_path", "")
    return {
        "configured_library": str(configured_library),
        "lib_paths": [
            entry for entry in provenance.get("lib_paths", "").split(";") if entry
        ],
        "find_package_ptfce": found,
        "find_package_oro_nifti": provenance.get("find_package_oro_nifti", ""),
        "find_package_mmand": provenance.get("find_package_mmand", ""),
        "ptfce_namespace_path": namespace,
        "r_startup_library_variables": {
            "R_LIBS": provenance.get("r_libs", ""),
            "R_LIBS_SITE": provenance.get("r_libs_site", ""),
            "R_LIBS_USER": provenance.get("r_libs_user", ""),
        },
        "child_environment_library_variables": (
            (invocation or {}).get("child_environment_library_variables", {})
        ),
        "ptfce_resolved_from_configured_library": _under(found),
        "ptfce_namespace_under_configured_library": _under(namespace),
    }


def _gates(report: dict[str, Any]) -> dict[str, bool]:
    """Whole-report gates, recorded next to the per-case checks."""
    provenance = report["r"].get("provenance") or {}
    gates: dict[str, bool] = {
        "all_cases_ok": report["summary"]["n_not_ok"] == 0,
    }
    if report["python_only"]:
        return gates
    r_boundary_text = provenance.get("boundary_z2")
    gates["r_boundary_recorded"] = bool(r_boundary_text)
    if r_boundary_text:
        gates["r_boundary_matches_python_boundary"] = (
            float(r_boundary_text) == report["python"]["boundary"]
        )
    gates["r_ptfce_version_recorded"] = bool(provenance.get("ptfce_version"))
    gates["r_ptfce_version_matches_pin"] = (
        provenance.get("ptfce_version") == report["python"]["pinned_ptfce_version"]
    )
    gates["r_version_recorded"] = bool(provenance.get("r_version_string"))

    library = report["r"].get("library_resolution") or {}
    gates["r_lib_paths_recorded"] = bool(library.get("lib_paths"))
    gates["r_find_package_ptfce_recorded"] = bool(
        library.get("find_package_ptfce")
        and library["find_package_ptfce"] != "not found"
    )
    gates["r_ptfce_resolved_from_configured_library"] = bool(
        library.get("ptfce_resolved_from_configured_library")
    )
    gates["r_ptfce_namespace_under_configured_library"] = bool(
        library.get("ptfce_namespace_under_configured_library")
    )
    child = library.get("child_environment_library_variables") or {}
    gates["r_libs_and_r_libs_site_cleared_before_r_start"] = (
        child.get("R_LIBS") == "<absent>" and child.get("R_LIBS_SITE") == "<absent>"
    )
    gates["r_libs_user_set_to_configured_library"] = (
        child.get("R_LIBS_USER") == library.get("configured_library")
    )

    preconditions = report.get("disagreement_preconditions") or {}
    gates["disagreement_preconditions_hold"] = bool(preconditions) and all(
        preconditions.values()
    )
    return gates


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# pTFCE fwe_p2z / fwe_z2p synthetic cross-check",
        "",
        "Synthetic scalar comparison only: no map, no subject data, no inference,",
        "no `smoothest`, no `randomise`. **No global Python/R parity claim.**",
        "",
        f"* schema: `{report['schema']}`",
        f"* generated: `{report['generated_utc']}`",
        f"* Python: `{report['python']['python_version']}` "
        f"(numpy `{report['python']['numpy_version']}`), adapter "
        f"`{report['python']['adapter_version']}`",
        f"* R: `{report['r']['provenance'].get('r_version_string', 'n/a')}`, "
        f"pTFCE `{report['r']['provenance'].get('ptfce_version', 'n/a')}`",
        f"* tolerances: root `{report['tolerances']['root']}`, "
        f"z2p rel `{report['tolerances']['z2p_relative']}` / abs "
        f"`{report['tolerances']['z2p_absolute']}`",
        "",
        "| case | expected | classification | python | R |",
        "|---|---|---|---|---|",
    ]
    for record in report["cases"]:
        python = record["python"]
        r_row = record.get("r") or {}
        lines.append(
            "| `{case}` | `{expected}` | `{classification}` | {py} | {r} |".format(
                case=record["case_id"],
                expected=record["expected"],
                classification=record["classification"],
                py=(
                    python["result_repr"]
                    if python["status"] == "ok"
                    else "refused"
                ),
                r=(
                    r_row.get("result")
                    if r_row.get("status") == "ok"
                    else f"error: {r_row.get('message', '')}"
                ),
            )
        )
    lines.extend(
        [
            "",
            "## Summary",
            "",
            "```json",
            json.dumps(report["summary"], indent=2, sort_keys=True),
            "```",
            "",
            "## Gates",
            "",
            "```json",
            json.dumps(report.get("gates", {}), indent=2, sort_keys=True),
            "```",
            "",
            "## Boundary cross-check",
            "",
            "```json",
            json.dumps(report.get("boundary_cross_check", {}), indent=2, sort_keys=True),
            "```",
            "",
            "## Library resolution (durable pin)",
            "",
            "```json",
            json.dumps(
                report["r"].get("library_resolution", {}), indent=2, sort_keys=True
            ),
            "```",
            "",
            "## Why R and Python disagree outside the solvable domain",
            "",
            "These readings are only valid because the recorded preconditions hold:",
            "",
            "```json",
            json.dumps(
                report.get("disagreement_preconditions", {}), indent=2, sort_keys=True
            ),
            "```",
            "",
            "`exp(-Z^2/2) * (Z^2 - 1)` is strictly decreasing on `Z >= 2` and",
            "reaches `exp(-2) * 3` there, so a target above that value has no",
            "solution at or above `Z = 2`.  The pinned `fwe.p2z` still answers:",
            "",
            "* target in `(exp(-2) * 3, 0.5]` -- its `p > 0.5` guard does not fire and",
            "  the bisection can never satisfy `pp >= p`, so the search collapses onto",
            "  its floor and R returns a Z within 1e-3 of `FWE_P2Z_Z_MIN` that is not",
            "  a solution (the recorded residual is nontrivial);",
            "* target `> 0.5` -- R returns the threshold `0`, which makes every voxel",
            "  significant.",
            "",
            "The Python adapter refuses exactly those targets.  Equality at the",
            "boundary is solvable and accepted; one ULP below is accepted; one ULP",
            "above is refused -- no tolerance band is applied.  A FWER level outside",
            "`(0, 1)` and a non-positive target are refused by Python and still",
            "answered by R.  These are the recorded, intentional disagreements; no",
            "global Python/R parity is claimed.",
            "",
            "Exact boundary vs one ULP above: at the boundary the returned Z sits",
            "inside the final <= 0.001-wide bracket (measured 7.48e-4 above `Z = 2`)",
            "and is conservative; one ULP above, the same returned value has no root",
            "at or above `Z = 2` and is therefore not a solution.",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--config", default=DEFAULT_CONFIG, type=Path)
    parser.add_argument(
        "--python-only",
        action="store_true",
        help="evaluate the Python side only (no R process is started)",
    )
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    tools = load_tool_config(Path(args.config))
    cases = build_cases()

    cases_path = out_dir / "cases.tsv"
    _write_cases(cases_path, cases)

    r_rows: dict[str, dict[str, Any]] | None = None
    invocation: dict[str, Any] | None = None
    provenance: dict[str, str] = {}
    sources_text = ""
    if not args.python_only:
        r_out = out_dir / "r_results.tsv"
        provenance_path = out_dir / "r_provenance.txt"
        sources_path = out_dir / "r_function_sources.txt"
        invocation = run_r(
            rscript=tools["ptfce_rscript"],
            r_library=tools["ptfce_r_library"],
            cases_path=cases_path,
            out_path=r_out,
            provenance_path=provenance_path,
            sources_path=sources_path,
        )
        if invocation["returncode"] != 0:
            raise SystemExit(
                "the R cross-check failed (exit "
                f"{invocation['returncode']}): {invocation['stderr'][-2000:]}"
            )
        r_rows = _parse_r_out(r_out)
        provenance = _parse_provenance(provenance_path)
        sources_text = sources_path.read_text(encoding="utf-8")

    # Evaluated *before* any disagreement is interpreted.
    preconditions: dict[str, bool] = (
        {}
        if args.python_only
        else _disagreement_preconditions(
            sources_text=sources_text, r_rows=r_rows, cases=cases
        )
    )

    records = compare(cases, r_rows, python_only=bool(args.python_only))
    if preconditions and not all(preconditions.values()):
        # The recorded reading of the R/Python disagreement describes a specific
        # pinned body solving a specific target.  Without those preconditions the
        # interpretation is void, so no disagreement is reported as intentional.
        for record in records:
            if record["expected"] == AGREE:
                continue
            record["checks"]["r_disagreement_preconditions_hold"] = False
            record["classification"] = "precondition_failed"
            record["ok"] = False

    boundary_cross_check: dict[str, Any] = {
        "python_boundary": adapter.FWE_P2Z_MAX_TARGET,
        "python_boundary_repr": repr(adapter.FWE_P2Z_MAX_TARGET),
        "python_boundary_hex": float(adapter.FWE_P2Z_MAX_TARGET).hex(),
        "r_boundary": None,
        "r_boundary_repr": None,
        "bit_identical": None,
    }
    if provenance.get("boundary_z2"):
        r_boundary = float(provenance["boundary_z2"])
        boundary_cross_check.update(
            {
                "r_boundary": r_boundary,
                "r_boundary_repr": repr(r_boundary),
                "bit_identical": r_boundary == adapter.FWE_P2Z_MAX_TARGET,
            }
        )

    report: dict[str, Any] = {
        "schema": SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": (
            "synthetic scalar cross-check of fwe_p2z / fwe_z2p against the pinned "
            "pTFCE package; no map, no subject data, no inference"
        ),
        "no_global_parity_claim": True,
        "python_only": bool(args.python_only),
        "tool_config": {
            "config_path": str(Path(args.config).resolve()),
            "ptfce_rscript": tools["ptfce_rscript"],
            "ptfce_r_library": tools["ptfce_r_library"],
            "ptfce_smoothest": tools["ptfce_smoothest"],
            "smoothest_used": False,
            "smoothest_note": (
                "no map is involved, so FSL smoothest is deliberately not run"
            ),
        },
        "python": _python_environment(),
        "r": {
            "invocation": invocation,
            "provenance": provenance,
            "function_sources_text": sources_text,
            "library_resolution": (
                {}
                if args.python_only
                else _library_resolution(
                    provenance, tools["ptfce_r_library"], invocation
                )
            ),
        },
        "disagreement_preconditions": preconditions,
        "boundary_cross_check": boundary_cross_check,
        "boundary_distinction": {
            "at_boundary": (
                "target == FWE_P2Z_MAX_TARGET is solvable; both sides return the "
                "bisection's last midpoint, which sits inside the final "
                "<= 0.001-wide bracket (measured 7.48e-4 above Z = 2) and is "
                "conservative because a higher threshold is stricter"
            ),
            "one_ulp_above": (
                "target == nextafter(FWE_P2Z_MAX_TARGET, +inf) has no root at or "
                "above Z = 2; R returns the same collapsed floor value, which is "
                "not a solution"
            ),
        },
        "tolerances": {
            "root": ROOT_TOLERANCE,
            "root_rationale": (
                "the pinned R bisection stops once its bracket is 0.001 wide, so "
                "its returned Z is only guaranteed to lie within that final "
                "<= 0.001-wide bracket (<= 1e-3); 1e-6 would compare against the "
                "solver stopping rule, not the mathematics"
            ),
            "collapse_residual_min": COLLAPSE_RESIDUAL_MIN,
            "z2p_relative": Z2P_REL_TOLERANCE,
            "z2p_absolute": Z2P_ABS_TOLERANCE,
        },
        "cases": records,
        "summary": _summary(records),
    }
    report["gates"] = _gates(report)

    (out_dir / "crosscheck_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    (out_dir / "crosscheck_report.md").write_text(_markdown(report), encoding="utf-8")

    print(json.dumps(report["summary"], indent=2, sort_keys=True))
    print(json.dumps(report["gates"], indent=2, sort_keys=True))
    failed = [name for name, value in report["gates"].items() if not value]
    if failed:
        print(f"FAILED GATES: {', '.join(sorted(failed))}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
