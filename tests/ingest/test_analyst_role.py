"""Project-scoped analyst role: authorization, isolation, and role-bearing audit.

The analyst role is an RA-level ingest/QC role that additionally opens the
analysis categories a project exposes. It must never gain an
administrator-only privilege, and every role-bearing audit record must carry
the real account role (``analyst``), never a silent ``ra`` fallback.

Only synthetic accounts and synthetic subject labels are used here.
"""

from __future__ import annotations

import json
from dataclasses import replace

import nibabel as nib
import numpy as np
import pytest

from tests.ingest.test_identity_cases import _mixed_job, _project as _identity_project
from tests.ingest.test_identity_safety import _warning_job
from utils.auth import (
    ANALYSIS_ROLES,
    VALID_ROLES,
    authenticate,
    can_access_project,
    can_analyze,
    create_user,
    is_admin,
    is_analyst,
    set_permissions,
    user_role,
)
from utils.bids_commit import commit_job
from utils.identity_cases import build_identity_cases, record_case_decision
from utils.identity_ledger import read_ledger
from utils.ingest_jobs import create_job, update_job
from utils.ingest_summary import build_ingest_summary
from utils.projects import auth_settings
from utils.protocol_exceptions import (
    ProtocolExceptionError,
    accept_protocol_missing,
)
from utils.uncommit import UncommitError, apply_uncommit, plan_uncommit


ANALYST = {"username": "analyst1", "role": "analyst"}
RA = {"username": "ra1", "role": "ra"}
ADMIN = {"username": "admin1", "role": "admin"}


# ---------------------------------------------------------------------------
# Role helpers
# ---------------------------------------------------------------------------


def test_valid_roles_are_exactly_admin_ra_and_analyst():
    assert VALID_ROLES == ("admin", "ra", "analyst")
    assert ANALYSIS_ROLES == ("admin", "analyst")


def test_analyst_account_is_created_and_authenticates(temp_project):
    auth = auth_settings()
    created = create_user(
        auth, "analyst1", "analyst-password-1", role="analyst", projects=["longevity"]
    )
    assert created["role"] == "analyst"
    assert created["projects"] == ["longevity"]

    user, error = authenticate(auth, "analyst1", "analyst-password-1")
    assert error == ""
    assert user is not None
    assert user["role"] == "analyst"

    bad, _ = authenticate(auth, "analyst1", "not-the-password")
    assert bad is None


@pytest.mark.parametrize("role", ["viewer", "Analyst", "ANALYST", "", "superuser"])
def test_invalid_roles_are_rejected(temp_project, role):
    auth = auth_settings()
    with pytest.raises(ValueError, match="Role must be"):
        create_user(auth, "bad1", "analyst-password-1", role=role, projects=["longevity"])


def test_analyst_is_not_an_administrator_but_may_analyze():
    assert is_admin(ANALYST) is False
    assert is_analyst(ANALYST) is True
    assert can_analyze(ANALYST) is True


def test_ra_and_admin_authorizations_are_unchanged():
    assert is_admin(RA) is False
    assert can_analyze(RA) is False
    assert is_admin(ADMIN) is True
    assert can_analyze(ADMIN) is True
    assert is_admin(None) is False
    assert can_analyze(None) is False


def test_unknown_role_is_never_analyzed_and_is_not_silently_relabelled():
    for user in ({"username": "x", "role": "viewer"}, {"username": "x"}, None):
        assert user_role(user) == ""
        assert can_analyze(user) is False
        assert is_admin(user) is False


def test_analyst_projects_stay_isolated():
    longevity_only = {"username": "analyst1", "role": "analyst", "projects": ["longevity"]}
    both = {
        "username": "analyst2",
        "role": "analyst",
        "projects": ["longevity", "loneliness"],
    }

    assert can_access_project(longevity_only, "longevity") is True
    assert can_access_project(longevity_only, "loneliness") is False
    assert can_access_project(both, "longevity") is True
    assert can_access_project(both, "loneliness") is True
    # A project assignment is the only way in for a non-admin role.
    assert can_access_project({"role": "analyst", "projects": []}, "longevity") is False
    # Admins keep their existing all-projects behaviour.
    assert can_access_project(ADMIN, "loneliness") is True


# ---------------------------------------------------------------------------
# Role-bearing, RA-permitted actions
# ---------------------------------------------------------------------------


def _protocol_project(temp_project, expected="T1w: 2"):
    rules = temp_project.root / "rules.yaml"
    rules.write_text(
        "version: 1\n"
        "default_task: rest\n"
        f"expected:\n  {expected}\n"
        "protocol:\n  sequences: {}\n"
        "rules: []\n",
        encoding="utf-8",
    )
    return replace(temp_project, rules_path=rules)


def _write_t1(project, run="01"):
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    path = anat / f"sub-902_ses-01_run-{run}_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)),
        str(path),
    )
    return path


def _missing_issue(project):
    summary = build_ingest_summary(project)
    return next(
        issue
        for issue in summary["issues"]
        if issue["code"] == "protocol_series_missing"
        and issue["subject"] == "sub-902"
        and issue["session"] == "ses-01"
        and issue["sequence"] == "T1w"
    )


def test_analyst_may_accept_a_documented_protocol_deviation(temp_project):
    project = _protocol_project(temp_project)
    path = _write_t1(project)
    before = path.read_bytes()
    issue = _missing_issue(project)

    result = accept_protocol_missing(
        project, issue, "Only one T1w was acquired", "analyst1", "analyst"
    )
    assert result["role"] == "analyst"
    assert path.read_bytes() == before

    audit = (
        (project.audit_dir / "protocol_exceptions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    assert json.loads(audit[-1])["role"] == "analyst"


def test_protocol_acceptance_still_rejects_an_unknown_role(temp_project):
    project = _protocol_project(temp_project)
    _write_t1(project)
    issue = _missing_issue(project)
    with pytest.raises(ProtocolExceptionError, match="analyst or admin role"):
        accept_protocol_missing(project, issue, "Reason", "user1", "viewer")


def _committed_job(project):
    job = create_job(project, "sub-902", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    nifti = job / "nifti" / "series.nii.gz"
    nifti.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), str(nifti))
    sidecar = job / "nifti" / "series.json"
    sidecar.write_text("{}", encoding="utf-8")
    payload = {
        "series": [
            {
                "series_uid": "series-1",
                "identity_hash": "main-identity",
                "primary_output": {"nifti": str(nifti), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "suffix": "T1w",
                    "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                },
            }
        ]
    }
    (job / "series.json").write_text(json.dumps(payload), encoding="utf-8")
    commit_job(project, job, "sub-902", "ses-01", "admin1", is_admin=True)
    update_job(job, status="committed")
    return job


def _uncommit_audit(project):
    path = project.audit_dir / "uncommit.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _account(username: str, role: str = "ra", projects=("longevity",), permissions=()):
    auth = auth_settings()
    create_user(
        auth,
        username,
        "analyst-password-1",
        role=role,
        projects=list(projects),
    )
    if permissions:
        set_permissions(auth, username, list(permissions))
    return auth


def test_analyst_uncommit_is_audited_as_analyst(temp_project):
    _account("analyst1", role="analyst")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)
    assert plan["can_apply"]

    result = apply_uncommit(temp_project, plan, "analyst1")
    assert result["role"] == "analyst"
    audit = _uncommit_audit(temp_project)
    assert [row["action"] for row in audit] == ["uncommit_intent", "uncommit"]
    assert audit[-1]["role"] == "analyst"
    assert audit[-1]["actor"] == "analyst1"


def test_uncommit_never_falls_back_to_a_legacy_role_attribution(temp_project):
    """An unauthenticated or role-less actor is denied, never audited as ``ra``."""

    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    with pytest.raises(UncommitError, match="current, active account"):
        apply_uncommit(temp_project, plan, "ra1", is_admin=False)
    assert _uncommit_audit(temp_project) == []
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()


def test_uncommit_rejects_an_analyst_claiming_administrator(temp_project):
    _account("analyst1", role="analyst")
    job = _committed_job(temp_project)
    plan = plan_uncommit(temp_project, job.name)

    with pytest.raises(UncommitError, match="administrator flag"):
        apply_uncommit(temp_project, plan, "analyst1", is_admin=True)
    assert _uncommit_audit(temp_project) == []
    assert (temp_project.bids_dir / "sub-902" / "ses-01").is_dir()


def test_identity_decision_is_audited_with_the_real_role(temp_project):
    project = _identity_project(temp_project)
    job = _mixed_job(project)
    case = next(
        case
        for case in build_identity_cases(project)
        if case["job_id"] == job.name
        and "identity_mixed_patients" in case["issue_codes"]
    )

    record_case_decision(
        project,
        case,
        "escalate",
        "Escalated for coordinator confirmation after review",
        ANALYST,
    )
    events = read_ledger(project)
    assert events[-1]["role"] == "analyst"
    assert events[-1]["actor"] == "analyst1"


def test_identity_decision_fails_closed_without_a_valid_role(temp_project):
    project = _identity_project(temp_project)
    job = _mixed_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)

    for user in ({"username": "x", "role": "viewer"}, {"username": "x"}):
        with pytest.raises(ValueError, match="valid role"):
            record_case_decision(project, case, "escalate", "A documented note", user)
    assert read_ledger(project) == []


def test_analyst_without_the_capability_cannot_confirm_a_strong_identity_conflict(
    temp_project,
):
    """The role alone must not open the strong-conflict gate."""

    project = _identity_project(temp_project)
    job = _warning_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert case["strong_conflict"] is True

    with pytest.raises(ValueError, match="administrator"):
        record_case_decision(
            project, case, "confirmed_same", "Overlay appears consistent", ANALYST
        )
    assert read_ledger(project) == []


def test_analyst_with_identity_confirm_may_resolve_a_strong_identity_conflict(
    temp_project,
):
    """Positive mutation coverage: the explicit capability is what grants it."""

    project = _identity_project(temp_project)
    job = _warning_job(project)
    case = next(case for case in build_identity_cases(project) if case["job_id"] == job.name)
    assert case["strong_conflict"] is True

    user = {
        "username": "analyst1",
        "role": "analyst",
        "permissions": ["identity_confirm"],
    }
    record_case_decision(
        project, case, "confirmed_same", "Overlay appears consistent", user
    )
    events = read_ledger(project)
    assert events[-1]["decision"] == "confirmed_same"
    assert events[-1]["actor"] == "analyst1"
    assert events[-1]["role"] == "analyst"
