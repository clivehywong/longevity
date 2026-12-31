"""B4 browser evidence: all five representative ingest areas on the real app.

Track B, stage B4. Uses the **real production** ``ingest_dashboard_server``
fixture from ``tests/e2e/test_ingest_e2e.py`` (isolated synthetic project,
controlled HOME/XDG/config/data/auth roots, dynamic port). Job state is created
explicitly where a control requires it, as existing tests do.

No test skips, is deleted or is weakened.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils import ui_help  # noqa: E402

from tests.e2e.test_ingest_e2e import (  # noqa: E402,F401
    ingest_dashboard_server,
)

pytestmark = pytest.mark.slow

UNCOMMIT_KEY = "destructive.uncommit_to_review"
COMMIT_KEY = "side_effect.commit_to_bids"
OVERRIDE_KEY = "gating.force_enable_session"
PARTICIPANT_KEY = "side_effect.update_participants_metadata"
RECOVERY_KEY = "side_effect.apply_bids_recovery"


def _sign_in(page, base_url: str, user: str = "ra1", password: str = "test-password-123"):
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill(user)
    page.locator('input[type="password"]').first.fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1_500)
    page.locator('[data-testid="stSidebar"]').get_by_text(
        "Data Ingest", exact=False
    ).click()


def _open_ingest_page(page, option: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=option).click()
    page.wait_for_timeout(1_500)


def _guidance(page, key: str):
    return page.get_by_text(ui_help.inline_guidance(key), exact=False)


def _assert_guidance_visible(page, key: str) -> None:
    locator = _guidance(page, key)
    assert locator.count() >= 1, f"inline guidance for {key} is not present"
    assert locator.first.is_visible(), f"inline guidance for {key} is not visible"


# ---------------------------------------------------------------------------
# 1. Uncommit (already proven in B2; retained)
# ---------------------------------------------------------------------------


def test_uncommit_control_reached_with_canonical_help_and_guidance(
    page, ingest_dashboard_server
) -> None:
    base_url = ingest_dashboard_server
    _sign_in(page, base_url)
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Identity mismatch"
    ).click()
    page.get_by_role("button", name="Uncommit", exact=True).click()
    page.get_by_text("Uncommit session", exact=True).wait_for(timeout=20_000)
    _assert_guidance_visible(page, UNCOMMIT_KEY)


def test_disabled_uncommit_button_shows_guidance_before_enablement(
    page, ingest_dashboard_server
) -> None:
    base_url = ingest_dashboard_server
    _sign_in(page, base_url)
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Identity mismatch"
    ).click()
    page.get_by_role("button", name="Uncommit", exact=True).click()
    page.get_by_text("Uncommit session", exact=True).wait_for(timeout=20_000)

    apply = page.get_by_role("button", name="Uncommit to pending review")
    apply.wait_for(timeout=20_000)
    expect(apply).to_be_disabled(timeout=10_000)
    _assert_guidance_visible(page, UNCOMMIT_KEY)

    confirm = page.get_by_role("textbox", name="Type UNCOMMIT to confirm")
    confirm.fill("UNCOMMIT")
    confirm.press("Tab")
    expect(apply).to_be_enabled(timeout=10_000)
    _assert_guidance_visible(page, UNCOMMIT_KEY)


# ---------------------------------------------------------------------------
# 2. Commit to BIDS — disabled guidance before enablement
# ---------------------------------------------------------------------------


def test_disabled_commit_button_shows_guidance_before_enablement(
    page, ingest_dashboard_server
) -> None:
    """Commit to BIDS is blocked for an RA; guidance must be visible while disabled."""
    base_url = ingest_dashboard_server
    _sign_in(page, base_url)
    _open_ingest_page(page, "Review & Commit")

    commit = page.get_by_role("button", name="Commit to BIDS")
    commit.wait_for(timeout=30_000)

    # The pending job has a failing DICOM data check, so commit is blocked.
    expect(commit).to_be_disabled(timeout=15_000)
    _assert_guidance_visible(page, COMMIT_KEY)


# ---------------------------------------------------------------------------
# 3. Identity override (admin)
# ---------------------------------------------------------------------------


def test_identity_override_guidance_visible_for_admin(
    page, ingest_dashboard_server
) -> None:
    """Force the T1 identity failure state so the admin override renders."""
    from utils.ingest_jobs import list_jobs
    from utils.projects import get_project

    project = get_project("longevity")
    pending = next(
        job for job in list_jobs(project, limit=100)
        if job.get("status") == "review_ready"
    )
    (Path(pending["_job_dir"]) / "t1_identity.json").write_text(
        json.dumps({"status": "fail", "pairs": []}), encoding="utf-8"
    )

    base_url = ingest_dashboard_server
    _sign_in(page, base_url, "admin", "admin-password-123")
    _open_ingest_page(page, "Review & Commit")

    page.get_by_text("Identity reviewer override", exact=False).first.wait_for(
        timeout=30_000
    )
    _assert_guidance_visible(page, OVERRIDE_KEY)


def test_identity_override_gated_by_identity_confirm_for_ra(
    page, ingest_dashboard_server
) -> None:
    """RA with identity_confirm sees override controls; plain RA does not."""
    from utils.auth import set_permissions
    from utils.ingest_jobs import list_jobs
    from utils.projects import auth_settings, get_project

    project = get_project("longevity")
    pending = next(
        job for job in list_jobs(project, limit=100)
        if job.get("status") == "review_ready"
    )
    (Path(pending["_job_dir"]) / "t1_identity.json").write_text(
        json.dumps({"status": "fail", "pairs": []}), encoding="utf-8"
    )

    auth = auth_settings()
    base_url = ingest_dashboard_server
    try:
        set_permissions(auth, "ra1", [])
        _sign_in(page, base_url, "ra1", "test-password-123")
        _open_ingest_page(page, "Review & Commit")
        expect(
            page.get_by_text("Identity reviewer override: import despite T1 identity failure")
        ).to_have_count(0)
        expect(page.get_by_role("button", name="Commit to BIDS")).to_be_disabled(timeout=15_000)

        set_permissions(auth, "ra1", ["identity_confirm"])
        _sign_in(page, base_url, "ra1", "test-password-123")
        _open_ingest_page(page, "Review & Commit")
        page.get_by_text(
            "Identity reviewer override: import despite T1 identity failure",
            exact=False,
        ).first.wait_for(timeout=30_000)
        _assert_guidance_visible(page, OVERRIDE_KEY)
    finally:
        set_permissions(auth, "ra1", [])


# ---------------------------------------------------------------------------
# 4. Participant update
# ---------------------------------------------------------------------------


def test_participant_update_control_reached_with_guidance(
    page, ingest_dashboard_server
) -> None:
    base_url = ingest_dashboard_server
    _sign_in(page, base_url)
    _open_ingest_page(page, "Participants")

    page.get_by_role("tab", name="CSV / TSV import").click()
    page.get_by_text("Import a participant CSV/TSV", exact=False).wait_for(
        timeout=30_000
    )
    page.locator('input[type="file"]').set_input_files(
        {
            "name": "participants.csv",
            "mimeType": "text/csv",
            "buffer": b"participant_id,group,Age,Gender\n901,Control,65,F\n",
        }
    )
    page.get_by_text("Import preview", exact=False).wait_for(timeout=30_000)
    _assert_guidance_visible(page, PARTICIPANT_KEY)


# ---------------------------------------------------------------------------
# 5. Recovery
# ---------------------------------------------------------------------------


def test_recovery_control_reached_with_guidance(
    page, ingest_dashboard_server
) -> None:
    """Recovery needs a BIDS-only session; create it exactly as existing tests do."""
    import nibabel as nib
    import numpy as np
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-908\nsub-902\n", encoding="utf-8"
    )
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    source = anat / "sub-902_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)), str(source)
    )
    source.with_name("sub-902_ses-01_run-01_T1w.json").write_text(
        json.dumps({"SeriesNumber": 6, "SeriesDescription": "t1_mprage"}),
        encoding="utf-8",
    )

    base_url = ingest_dashboard_server
    _sign_in(page, base_url, "admin", "admin-password-123")
    _open_ingest_page(page, "Review & Commit")

    page.get_by_text("📚 Committed BIDS history", exact=False).click()
    page.get_by_role("button", name="Preview recovery").first.click()
    # The recovery control (and its canonical guidance) renders after preview.
    page.get_by_role("button", name="Apply recovery").first.wait_for(timeout=30_000)
    _assert_guidance_visible(page, RECOVERY_KEY)
