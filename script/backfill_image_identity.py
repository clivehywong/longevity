#!/usr/bin/env python3
"""Backfill within-session and cross-session identity metrics for committed BIDS.

Dry run:
    python script/backfill_image_identity.py --project longevity

Compute resumably:
    python script/backfill_image_identity.py --project longevity --apply --max-workers 2

No BIDS files or commit states are modified. Existing QC results are skipped unless
--force is supplied.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import combinations
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.cross_session_identity import evaluate_cross_session_t1  # noqa: E402
from utils.paths import atomic_write_json  # noqa: E402
from utils.projects import get_project  # noqa: E402
from utils.within_session_identity import (  # noqa: E402
    evaluate_within_session_similarity,
    series_from_bids_session,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--max-workers", type=int, default=2)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--scope", choices=("all", "within", "cross"), default="all")
    parser.add_argument("--fsl-dir", default="")
    args = parser.parse_args()
    project = get_project(args.project)
    from utils.config import load_config

    config = load_config(str(project.config_path))
    external = config.get("external_tools", {}) or {}
    fsl_dir = args.fsl_dir or str(external.get("fsl_dir", ""))
    identity_cfg = (config.get("ingest", {}) or {}).get("t1_identity", {}) or {}
    registration_engine = str(identity_cfg.get("registration_engine", "flirt"))
    elastix_python = str(external.get("elastix_python", ""))
    output_root = Path(project.root) / "derivatives" / "qc" / "identity"
    bids = Path(project.bids_dir)

    within_tasks = []
    cross_tasks = []
    estimated_flirt = 0
    for subject_dir in sorted(bids.glob("sub-*")):
        if not subject_dir.is_dir():
            continue
        if args.scope in ("all", "cross"):
            output = output_root / subject_dir.name / "cross_session_t1.json"
            if args.force or not output.exists():
                session_files = {
                    session.name: sorted(session.glob("anat/*_T1w.nii.gz"))[:2]
                    for session in subject_dir.glob("ses-*")
                    if list(session.glob("anat/*_T1w.nii.gz"))
                }
                if len(session_files) >= 2:
                    for first, second in combinations(session_files.values(), 2):
                        estimated_flirt += len(first) * len(second)
                    cross_tasks.append((subject_dir.name, output))
        if args.scope in ("all", "within"):
            for session_dir in sorted(subject_dir.glob("ses-*")):
                if not session_dir.is_dir():
                    continue
                output = output_root / subject_dir.name / session_dir.name / "within_session_identity.json"
                if args.force or not output.exists():
                    within_tasks.append((subject_dir.name, session_dir.name, output))
                    series = series_from_bids_session(bids, subject_dir.name, session_dir.name)
                    from utils.within_session_identity import build_within_session_plan

                    estimated_flirt += min(12, len(build_within_session_plan(series)))

    if args.limit:
        within_tasks = within_tasks[: args.limit]
        cross_tasks = cross_tasks[: args.limit]
    print(f"Project: {args.project}")
    print(f"Within-session tasks: {len(within_tasks)}")
    print(f"Cross-session subjects: {len(cross_tasks)}")
    print(f"Estimated FLIRT comparisons before resume skips: {estimated_flirt}")
    if not args.apply:
        print("Dry run only. Add --apply to compute QC artifacts.")
        return 0

    def within_task(task):
        subject, session, output = task
        started = time.time()
        series = series_from_bids_session(bids, subject, session)
        result = evaluate_within_session_similarity(
            series,
            output.parent / "work",
            fsl_dir=fsl_dir,
            registration_engine=registration_engine,
            elastix_python=elastix_python,
            downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
        )
        atomic_write_json(output, result, mode=0o600)
        return f"within {subject}/{session}: {result['status']} ({time.time()-started:.1f}s)"

    def cross_task(task):
        subject, output = task
        started = time.time()
        result = evaluate_cross_session_t1(
            bids,
            subject,
            output.parent / "cross_session_work",
            fsl_dir=fsl_dir,
            registration_engine=registration_engine,
            elastix_python=elastix_python,
            downsample_mm=float(identity_cfg.get("downsample_mm", 2.0)),
        )
        atomic_write_json(output, result, mode=0o600)
        return f"cross {subject}: {result['status']} ({time.time()-started:.1f}s)"

    failures = []
    with ThreadPoolExecutor(max_workers=max(1, args.max_workers)) as pool:
        futures = {}
        for task in within_tasks:
            futures[pool.submit(within_task, task)] = task
        for task in cross_tasks:
            futures[pool.submit(cross_task, task)] = task
        for future in as_completed(futures):
            try:
                print(future.result(), flush=True)
            except Exception as exc:
                failures.append(str(futures[future]))
                print(f"ERROR {futures[future]}: {exc}", flush=True)
    print(f"Completed with {len(failures)} failed task(s).")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
