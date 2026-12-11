#!/usr/bin/env python3
"""Incrementally backfill a project's disposable SQLite metadata index.

Examples:
    python script/build_metadata_index.py --project longevity
    python script/build_metadata_index.py --project all

This writes only .neuconn/metadata_index.sqlite and scan metadata. It never
changes BIDS, source DICOMs, job.json, or identity-ledger contents.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.metadata_index import scan_project_metadata  # noqa: E402
from utils.projects import load_projects  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="all", help="Project ID or 'all'")
    parser.add_argument(
        "--dicom-only",
        action="store_true",
        help="Skip BIDS/job/identity file inventories and index only DICOM sources",
    )
    args = parser.parse_args()
    projects = load_projects()
    if args.project != "all" and args.project not in projects:
        parser.error(f"Unknown project {args.project!r}; expected one of {sorted(projects)}")
    selected = projects if args.project == "all" else {args.project: projects[args.project]}
    errors = 0
    for project_id, project in selected.items():
        try:
            result = scan_project_metadata(
                project, include_static=not args.dicom_only
            )
        except Exception as exc:
            errors += 1
            print(
                json.dumps(
                    {
                        "project": project_id,
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    sort_keys=True,
                )
            )
            continue
        errors += int(result.get("errors", 0))
        print(json.dumps({"project": project_id, **result}, sort_keys=True))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
