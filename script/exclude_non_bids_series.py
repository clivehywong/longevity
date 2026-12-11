#!/usr/bin/env python3
"""Exclude known scouts/reports/DWI scalar maps in existing pending jobs.

Dry run:
    python script/exclude_non_bids_series.py --project longevity

Apply to pending review-ready jobs:
    python script/exclude_non_bids_series.py --project longevity --apply

Only unresolved series are changed. Explicit RA decisions and BIDS files are
never modified.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.bids_mapping import Ruleset, apply_non_bids_exclusions  # noqa: E402
from utils.ingest_jobs import job_paths, list_jobs  # noqa: E402
from utils.paths import atomic_write_json, read_json  # noqa: E402
from utils.projects import get_project  # noqa: E402
from utils.protocol_checks import evaluate_job_protocol  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    project = get_project(args.project)
    ruleset = Ruleset.load(project.rules_path)
    total_jobs = 0
    total_series = 0
    for job in list_jobs(project, limit=100000):
        if job.get("status") != "review_ready":
            continue
        job_dir = Path(job["_job_dir"])
        paths = job_paths(job_dir)
        payload = read_json(paths["series_json"])
        if not isinstance(payload, dict) or not payload.get("series"):
            continue
        changed = apply_non_bids_exclusions(payload["series"], ruleset)
        if not changed:
            continue
        total_jobs += 1
        total_series += changed
        print(f"{job.get('subject')}/{job.get('session')}: {changed} series")
        if args.apply:
            atomic_write_json(paths["series_json"], payload, mode=0o600)
            protocol = evaluate_job_protocol(payload, ruleset)
            atomic_write_json(paths["protocol_checks_json"], protocol, mode=0o600)
    print(
        f"{'Applied' if args.apply else 'Dry run'}: {total_series} series in "
        f"{total_jobs} pending jobs"
    )
    if not args.apply:
        print("No files were changed. Add --apply to update pending job mappings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
