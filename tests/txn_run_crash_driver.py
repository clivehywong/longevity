"""Crash-injection driver for the TXN-RUN lifecycle fault matrix.

This file is deliberately **not** collected by pytest (its name does not match
``test_*.py``).  It is executed as a subprocess by
``tests/test_txn_run_lifecycle.py`` so that a fault at one boundary is a real
process death -- ``SIGKILL`` or ``os._exit`` -- and therefore no in-process
handler, ``finally`` block or buffer flush can run.  That is what a crash
actually looks like to the run directory on disk.

Usage::

    python tests/txn_run_crash_driver.py <spec.json>

The spec is JSON::

    {"root": "/abs/tmp/dir",
     "inference": "none" | "fdr" | "ptfce",
     "arm": "<fault point name>",
     "mode": "kill" | "exit" | "raise"}

``arm`` / ``mode`` are written into ``NEUCONN_TXN_RUN_FAULT`` by the caller;
this driver only echoes them so a mismatch is visible in the transcript.

Exit codes: ``0`` the run completed, ``70`` the injected ``os._exit`` fired,
``1`` the driver itself failed.  A ``kill`` fault terminates the process with
``SIGKILL`` and therefore has no exit code of its own.  One JSON line
describing the outcome is printed on stdout when the process survives.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils.group_voxel_pipeline import execute_plan  # noqa: E402

DRIVER_FAILED = 1


def _helpers():
    """Import the synthetic-plan helpers from the focused pipeline tests."""
    if str(REPO_ROOT / "tests") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "tests"))
    import test_group_voxel_pipeline as helpers

    return helpers


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: txn_run_crash_driver.py <spec.json>", file=sys.stderr)
        return DRIVER_FAILED
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    root = Path(spec["root"]).resolve()
    root.mkdir(parents=True, exist_ok=True)

    helpers = _helpers()
    inference = str(spec.get("inference", "fdr"))
    plan_spec = helpers.delta_spec(inference=inference)
    kwargs: dict = {}
    if inference == "ptfce":
        from neuconn_app.utils.group_ptfce_adapter import PTFCEConfig

        kwargs["ptfce_config"] = PTFCEConfig()
        kwargs["ptfce_directions"] = ("positive",)

    plan = helpers.build_plan(root, plan_spec, **kwargs)
    runner = helpers.FakeRunner() if inference == "ptfce" else None

    if spec.get("prefill"):
        # Produce a confirmed-complete run first, so the second invocation
        # exercises the replacement sweep of an existing run directory.
        execute_plan(plan, runner=runner)
        plan = helpers.build_plan(root, plan_spec, overwrite=True, **kwargs)

    outcome: dict = {
        "armed": os.environ.get("NEUCONN_TXN_RUN_FAULT"),
        "requested_point": spec.get("arm"),
        "requested_mode": spec.get("mode"),
        "run_dir": str(plan.output_dir),
        "completed": False,
        "error": None,
    }
    try:
        summary = execute_plan(plan, runner=runner)
        outcome["completed"] = True
        outcome["lifecycle"] = summary.get("lifecycle")
    except BaseException as exc:  # noqa: BLE001 - reported verbatim
        outcome["error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(outcome, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - the driver itself failed
        traceback.print_exc()
        raise SystemExit(DRIVER_FAILED)
