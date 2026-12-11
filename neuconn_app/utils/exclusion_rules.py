"""Admin-managed SeriesDescription exclusion rules for DICOM ingest."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import yaml

from .bids_mapping import Ruleset, apply_non_bids_exclusions
from .ingest_jobs import job_paths, list_jobs
from .paths import atomic_write_json, file_lock
from .protocol_checks import evaluate_job_protocol


def add_exclusion_rule(project: Any, pattern: str, reason: str, actor: str) -> Dict[str, Any]:
    """Append a validated exclusion rule with a backup and audit record."""

    pattern = str(pattern or "").strip()
    reason = str(reason or "").strip()
    if not pattern:
        raise ValueError("SeriesDescription regex is required.")
    if not reason:
        reason = "Excluded by an administrator-defined series rule"
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc

    path = Path(project.rules_path)
    with file_lock(path.with_suffix(".lock")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        rules = list(data.get("rules") or [])
        for rule in rules:
            existing = str((rule.get("match") or {}).get("series_description", ""))
            if existing == pattern:
                raise ValueError("This exclusion pattern already exists.")
        rule_id = "custom_" + re.sub(r"[^a-z0-9]+", "_", pattern.lower()).strip("_")[:48]
        if not rule_id or rule_id == "custom_":
            rule_id = "custom_series"
        rule = {
            "id": rule_id,
            "match": {"series_description": pattern},
            "action": "exclude",
            "reason": reason,
        }
        rules.append(rule)
        data["rules"] = rules
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_dir = Path(project.backup_dir) / timestamp
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / path.name
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "action": "add_exclusion_rule",
            "pattern": pattern,
            "reason": reason,
            "backup": str(backup),
        }
        audit = Path(project.audit_dir) / "exclusion_rules.jsonl"
        audit.parent.mkdir(parents=True, exist_ok=True)
        with open(audit, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    return record


def apply_pending_exclusions(project: Any, include_decisions: bool = False) -> Dict[str, int]:
    """Apply current exclusion rules to review-ready pending jobs."""

    ruleset = Ruleset.load(project.rules_path)
    jobs_changed = 0
    series_changed = 0
    for job in list_jobs(project, limit=100000):
        if job.get("status") != "review_ready":
            continue
        job_dir = Path(job["_job_dir"])
        paths = job_paths(job_dir)
        if not paths["series_json"].exists():
            continue
        payload = json.loads(paths["series_json"].read_text(encoding="utf-8"))
        changed = apply_non_bids_exclusions(
            payload.get("series") or [], ruleset, include_decisions=include_decisions
        )
        if not changed:
            continue
        jobs_changed += 1
        series_changed += changed
        atomic_write_json(paths["series_json"], payload, mode=0o600)
        atomic_write_json(
            paths["protocol_checks_json"],
            evaluate_job_protocol(payload, ruleset),
            mode=0o600,
        )
    return {"jobs": jobs_changed, "series": series_changed}
