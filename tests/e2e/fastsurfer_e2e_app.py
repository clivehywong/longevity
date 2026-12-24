"""Test-only launcher for the real app with a recording connection factory.

The production ``neuconn_app/app.py`` is executed unchanged through
``runpy.run_path``; only ``utils.fastsurfer_ui_helpers.open_hpc_connection`` is
replaced, so **no test hook exists in production code**.

The replacement never opens a socket.  It records every connection it hands out
and every command the page issued on it, so an end-to-end test can prove that
rendering and navigating the FastSurfer pages opened **zero** connections and
issued no ``sbatch`` / ``rm -rf`` / ``rsync``.
"""

from __future__ import annotations

import contextlib
import json
import os
import runpy
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "neuconn_app" / "app.py"

for _extra in (str(REPO_ROOT / "neuconn_app"), str(REPO_ROOT)):
    if _extra not in sys.path:
        sys.path.insert(0, _extra)

from utils import fastsurfer_ui_helpers as _ui  # noqa: E402

CONN_LOG = os.environ.get("FS_E2E_CONN_LOG", "")
CMD_LOG = os.environ.get("FS_E2E_CMD_LOG", "")


class _RecordingConnection:
    """A transport-free stand-in that answers read-only commands safely."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.files: dict[str, str] = {}
        self.dirs: list[str] = []

    def execute(self, command: str, timeout: int = 60):
        self.calls.append(command)
        text = command.strip()
        for prefix in ("sinfo", "squeue", "sacct", "sacctmgr"):
            if text.startswith(prefix):
                return ("", "", 0)
        if text.startswith("test "):
            return ("", "", 1)
        return ("", "", 0)

    def read_file(self, remote_path: str) -> str:
        self.calls.append(f"read_file {remote_path}")
        raise FileNotFoundError(remote_path)

    def write_file(self, content: str, remote_path: str) -> None:
        self.calls.append(f"write_file {remote_path}")
        self.files[remote_path] = content

    def mkdir_p(self, remote_path: str) -> None:
        self.calls.append(f"mkdir_p {remote_path}")
        self.dirs.append(remote_path)


def _append(path: str, payload: dict) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")


@contextlib.contextmanager
def _recording_open(config):
    connection = _RecordingConnection()
    _append(CONN_LOG, {"opened": True})
    try:
        yield connection
    finally:
        for command in connection.calls:
            _append(CMD_LOG, {"command": command})


_ui.open_hpc_connection = _recording_open

runpy.run_path(str(APP), run_name="__main__")
