"""Admin-managed series exclusion rules."""

from __future__ import annotations

import json

import pytest
import yaml

from utils.exclusion_rules import add_exclusion_rule, apply_pending_exclusions
from utils.ingest_jobs import create_job, update_job


def _rules(project):
    path = project.root / "rules.yaml"
    path.write_text(
        "version: 1\ndefault_task: rest\nexpected: {}\nprotocol: {}\nrules: []\n",
        encoding="utf-8",
    )
    from dataclasses import replace

    return replace(project, rules_path=path)


def _job_with_series(project):
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    entries = [
        {
            "series_number": 1,
            "description": "ep2d_diff_PA_TENSOR_B0",
            "mapping": {"action": "include", "label": "derived"},
        },
        {
            "series_number": 2,
            "description": "t1_mprage",
            "mapping": {"action": "review", "label": "T1w"},
        },
    ]
    (job / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}}, "series": entries}),
        encoding="utf-8",
    )
    return job


def test_add_rule_and_apply_to_pending_decisions(temp_project):
    project = _rules(temp_project)
    job = _job_with_series(project)
    record = add_exclusion_rule(
        project, r"(?i)TENSOR|derived_b0", "Derived tensor image", "admin1"
    )
    assert record["backup"]
    assert (project.root / ".neuconn/audit/exclusion_rules.jsonl").exists()

    result = apply_pending_exclusions(project, include_decisions=True)
    assert result == {"jobs": 1, "series": 1}
    payload = json.loads((job / "series.json").read_text())
    assert payload["series"][0]["mapping"]["action"] == "exclude"
    assert payload["series"][1]["mapping"]["action"] == "review"


def test_duplicate_pattern_is_rejected(temp_project):
    project = _rules(temp_project)
    add_exclusion_rule(project, r"(?i)TENSOR", "Derived image", "admin1")
    with pytest.raises(ValueError, match="already exists"):
        add_exclusion_rule(project, r"(?i)TENSOR", "Duplicate", "admin1")


def test_invalid_regex_is_rejected(temp_project):
    project = _rules(temp_project)
    with pytest.raises(ValueError, match="Invalid regular expression"):
        add_exclusion_rule(project, "[", "Bad regex", "admin1")
