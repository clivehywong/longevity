"""Throttled, detached project metadata refreshes for Dashboard reads."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from .ingest_jobs import REPO_ROOT
from .projects import Project


REFRESH_INTERVAL_SECONDS = 300.0
_STATE_LOCK = threading.Lock()
_REFRESH_STATE: Dict[str, Tuple[float, Optional[subprocess.Popen]]] = {}


def metadata_refresh_in_progress(project: Project) -> bool:
    """Return whether this server started a refresh that is still running."""

    with _STATE_LOCK:
        state = _REFRESH_STATE.get(project.id)
        return bool(state and state[1] and state[1].poll() is None)


def record_metadata_refresh(project: Project) -> None:
    """Throttle duplicate scheduling immediately after a synchronous rescan."""

    with _STATE_LOCK:
        _REFRESH_STATE[project.id] = (time.monotonic(), None)


def schedule_metadata_refresh(project: Project) -> bool:
    """Start at most one throttled project scan; never wait for its completion."""

    from .metadata_index import metadata_index_revision

    try:
        if metadata_index_revision(project) is None:
            return False
    except Exception:
        return False
    now = time.monotonic()
    with _STATE_LOCK:
        state = _REFRESH_STATE.get(project.id)
        if state:
            started, process = state
            if process and process.poll() is None:
                return False
            if now - started < REFRESH_INTERVAL_SECONDS:
                return False
        log_path = Path(project.root) / ".neuconn" / "logs" / "metadata_index_refresh.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as log_handle:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "neuconn_app.metadata_index_worker",
                        "--project",
                        project.id,
                    ],
                    cwd=str(REPO_ROOT),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=os.environ.copy(),
                )
        except Exception:
            return False
        _REFRESH_STATE[project.id] = (now, process)
        return True


def clear_refresh_state() -> None:
    """Clear scheduler bookkeeping in isolated tests; never terminates workers."""

    with _STATE_LOCK:
        _REFRESH_STATE.clear()
