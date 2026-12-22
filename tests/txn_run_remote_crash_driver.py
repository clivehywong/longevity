"""Subprocess driver for the XCP-D pre-sbatch **hard-kill** fault matrix.

``tests/test_txn_run_remote_side_effects.py`` drives every refusal / failure
path in-process.  A ``SIGKILL`` cannot be done in-process -- it would kill the
test session -- so the kill case runs here, in a child process, against the
same synthetic fake connection.

Usage::

    python tests/txn_run_remote_crash_driver.py <spec.json>

The spec is JSON::

    {"root": "/abs/tmp/dir",
     "point": "<fault point name>",
     "mode": "kill" | "exit",
     "sbatch": "ok" | "refuse" | "unparsable" | "raise"}

Nothing here contacts a cluster: the connection is the in-memory
``FakeConnection`` from the focused test module.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
for extra in (REPO_ROOT, REPO_ROOT / "neuconn_app", REPO_ROOT / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from _pytest.monkeypatch import MonkeyPatch  # noqa: E402

from utils import pipeline_state as state_module  # noqa: E402
from utils import xcpd as xcpd_module  # noqa: E402
from utils.config import load_config_document  # noqa: E402

import test_txn_run_remote_side_effects as helpers  # noqa: E402
from test_xcpd_execution_gate import SPARSE_RAW, _approve  # noqa: E402

DRIVER_FAILED = 1


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: txn_run_remote_crash_driver.py <spec.json>", file=sys.stderr)
        return DRIVER_FAILED
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    root = Path(spec["root"]).resolve()
    (root / "bids").mkdir(parents=True, exist_ok=True)
    config_path = root / "project.yaml"
    config_path.write_text(SPARSE_RAW.format(root=root), encoding="utf-8")
    document = load_config_document(config_path)
    project = {
        "root": root,
        "config_path": config_path,
        "config": document.hydrated,
        "state_path": state_module.get_pipeline_state_path(document.hydrated),
    }
    _approve(project)

    state = helpers._state(sbatch=str(spec.get("sbatch", "ok")))
    patch = MonkeyPatch()
    try:
        artifacts, _recorded, _connections = helpers._wire(patch, root, state)
        outcome = {"run_dir": str(artifacts["run_dir"]), "error": None}
        try:
            run_info = xcpd_module.start_remote_xcpd_run(
                project["config"],
                "fc",
                participant_labels=["sub-01"],
                config_path=project["config_path"],
            )
            outcome["job_id"] = run_info["job_id"]
        except BaseException as exc:  # noqa: BLE001 - reported verbatim
            outcome["error"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps(outcome, sort_keys=True))
    finally:
        patch.undo()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - the driver itself failed
        traceback.print_exc()
        raise SystemExit(DRIVER_FAILED)
