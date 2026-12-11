"""Detached metadata-index updates for staged jobs or one whole project."""

from __future__ import annotations

import sys
from pathlib import Path

from .utils.metadata_index import scan_project_metadata
from .utils.paths import file_lock
from .utils.projects import load_projects, project_for_path


def _scan_project(project_id: str) -> int:
    project = load_projects().get(project_id)
    if project is None:
        print(f"Unknown project: {project_id}", file=sys.stderr)
        return 2
    lock_path = Path(project.ingest_dir) / "locks" / "metadata_index_refresh.lock"
    try:
        with file_lock(lock_path, timeout_seconds=0):
            result = scan_project_metadata(project)
    except TimeoutError:
        print("Another project metadata refresh is already running.")
        return 0
    print(result)
    return 1 if result.get("errors") else 0


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--project":
        return _scan_project(sys.argv[2])
    if len(sys.argv) != 2:
        print(
            "Usage: python -m neuconn_app.metadata_index_worker "
            "<job_dir> | --project <project_id>",
            file=sys.stderr,
        )
        return 2
    job_dir = Path(sys.argv[1]).resolve()
    project = project_for_path(load_projects().values(), job_dir)
    if project is None:
        print("No project contains this job directory", file=sys.stderr)
        return 1
    result = scan_project_metadata(
        project,
        [job_dir / "dicoms"],
        layout="series_dirs",
        include_static=False,
    )
    print(result)
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
