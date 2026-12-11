"""Multi-attempt identity review navigation regression tests."""

from __future__ import annotations

import json

from playwright.sync_api import Page, expect
from tests.e2e.test_ingest_e2e import ingest_dashboard_server  # noqa: F401


def test_identity_queue_keeps_older_open_attempt(page: Page, ingest_dashboard_server):
    """A resolved newer attempt does not hide an older open re-upload."""

    from utils.identity_cases import build_identity_cases, record_case_decision
    from utils.ingest_jobs import create_job, list_jobs, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    older = next(
        job for job in list_jobs(project, limit=100) if job.get("status") == "review_ready"
    )
    update_job(older["_job_dir"], created_at="2026-02-01T00:00:00")
    newer = create_job(project, "sub-900", "ses-01", "tester", "inbox")
    update_job(newer, status="review_ready", created_at="2026-03-01T00:00:00")
    (newer / "series.json").write_text(
        json.dumps({"series": [], "mapping_summary": {"missing": {}, "extra": {}}}),
        encoding="utf-8",
    )
    (newer / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (newer / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "reason": "Verify the stored identity key.",
                "best_score": 1.2,
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    newer_case = next(
        case
        for case in build_identity_cases(project, job_id=newer.name)
        if case["job_id"] == newer.name
    )
    record_case_decision(
        project,
        newer_case,
        "confirmed_same",
        "Reviewed the newer attempt against the study record",
        {"username": "admin", "role": "admin"},
    )

    page.goto(ingest_dashboard_server, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Verify Identity").click()
    page.get_by_text("Identity review", exact=False).wait_for(timeout=20_000)
    page.get_by_text(older["job_id"], exact=False).first.wait_for(timeout=20_000)
    expect(page.get_by_text(newer.name, exact=False)).to_have_count(0)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    attempt_select = page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Attempt"
    )
    attempt_select.click()
    older_option = page.get_by_role("option").filter(has_text=older["job_id"])
    older_option.wait_for(timeout=10_000)
    older_option.click()
    page.get_by_role("button", name="Open Identity Review", exact=True).click()
    page.get_by_text("Reviewer decision", exact=False).wait_for(timeout=20_000)
    page.get_by_text(older["job_id"], exact=False).first.wait_for(timeout=10_000)
