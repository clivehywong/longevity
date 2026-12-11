#!/usr/bin/env python3
"""Dry-run or apply a committed BIDS subject-ID migration.

Examples:
    python script/migrate_subject.py --project loneliness \
        --from-sub sub-012 --to-sub sub-013
    python script/migrate_subject.py --project loneliness \
        --from-sub sub-012 --to-sub sub-013 --apply
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.projects import get_project  # noqa: E402
from utils.subject_admin import (  # noqa: E402
    ReassignError,
    apply_subject_migration,
    plan_subject_migration,
)
from utils.auth import audit_event  # noqa: E402
from utils.projects import auth_settings  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Project ID from projects.yaml")
    parser.add_argument("--from-sub", required=True, help="Existing subject, e.g. sub-012")
    parser.add_argument("--to-sub", required=True, help="New subject, e.g. sub-013")
    parser.add_argument("--apply", action="store_true", help="Apply the migration")
    parser.add_argument("--json", action="store_true", help="Print the full plan as JSON")
    args = parser.parse_args()

    project = get_project(args.project)
    try:
        plan = plan_subject_migration(project, args.from_sub, args.to_sub)
    except ReassignError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(f"From: {plan['from_sub']}")
        print(f"To:   {plan['to_sub']}")
        print(f"Files: {len(plan['files'])}")
        print(f"Participants row present: {plan['participants'].get('present')}")
        print(f"QC keys: {len(plan['qc']['keys'])}")
        print(f"Identity registry: {bool(plan['identity']['from'])}")
        if plan["derivatives"]:
            print("WARNING: derivative files still reference the old subject:")
            for path in plan["derivatives"][:20]:
                print(f"  {path}")
            print(f"  ... {len(plan['derivatives'])} file(s) total")
            print("Apply is blocked until derivatives are moved/re-run.")
        else:
            print("Derivatives: no conflicting paths found")

    if not args.apply:
        print("\nDry run only. Re-run with --apply to execute.")
        return 0

    actor = getpass.getuser()
    try:
        manifest = apply_subject_migration(project, args.from_sub, args.to_sub, actor)
    except ReassignError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        return 1

    try:
        audit_event(
            auth_settings(),
            "subject_migrated",
            username=actor,
            project=project.id,
            **manifest,
        )
    except Exception:
        pass
    print("Migration applied.")
    print(f"Backup: {manifest['backup']}")
    print(f"Manifest: {Path(project.ingest_dir) / 'migrations' / (manifest['timestamp'] + '.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
