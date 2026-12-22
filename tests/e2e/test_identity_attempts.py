"""Multi-attempt identity review navigation regression tests."""

from __future__ import annotations

import json

from playwright.sync_api import Page, expect
from tests.e2e.test_ingest_e2e import (  # noqa: F401
    identity_case_server,
    ingest_dashboard_server,
)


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


def test_delegated_reviewer_confirms_and_replaces_without_stale_case(
    page: Page, identity_case_server
):
    """A delegated reviewer can confirm; replacement retains only audit history."""

    from utils.auth import set_permissions
    from utils.identity_ledger import read_ledger
    from utils.projects import auth_settings, get_project

    set_permissions(auth_settings(), "ra1", ["identity_confirm"])
    base_url, job = identity_case_server
    page.goto(base_url, wait_until="domcontentloaded")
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
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_role("button", name="Open Identity Review", exact=True).click()
    page.get_by_text("Reviewer decision", exact=False).wait_for(timeout=20_000)
    expect(page.get_by_text("authorized identity reviewer must confirm", exact=False)).to_have_count(0)

    page.locator("label").filter(has_text="Keep / confirm same participant").click()
    note = page.get_by_role("textbox", name="Evidence and reason")
    note.fill("Reviewed imaging anatomy and acquisition metadata; evidence is consistent.")
    note.press("Tab")
    save = page.get_by_role("button", name="Save decision")
    expect(save).to_be_enabled(timeout=10_000)
    save.click()
    page.get_by_text("Decision saved", exact=False).wait_for(timeout=30_000)

    page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Case status"
    ).click()
    page.get_by_role("option", name="Resolved").click()
    page.get_by_text("Confirmed", exact=False).wait_for(timeout=20_000)
    page.get_by_role("button", name="Open case", exact=True).click()
    page.get_by_text("Resolved by ra1", exact=False).wait_for(timeout=20_000)
    page.get_by_role("button", name="Remove & upload again", exact=True).click()
    page.get_by_text("Remove and upload again", exact=True).wait_for(timeout=20_000)
    confirmation = page.get_by_role("textbox", name="Type UPLOAD to confirm")
    confirmation.fill("UPLOAD")
    confirmation.press("Tab")
    page.get_by_role("button", name="Remove and prepare new upload").click()
    page.get_by_text("Small upload / single session", exact=False).wait_for(timeout=20_000)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Verify Identity").click()
    page.get_by_text("No identity cases match", exact=False).wait_for(timeout=20_000)
    page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Case status"
    ).click()
    page.get_by_role("option", name="All", exact=True).click()
    expect(page.get_by_text(job.name, exact=False)).to_have_count(0)

    events = read_ledger(get_project("longevity"))
    assert any(
        event.get("job_id") == job.name and event.get("decision") == "confirmed_same"
        for event in events
    )
    set_permissions(auth_settings(), "ra1", [])
