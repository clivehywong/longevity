"""Retired native routes must never render against the real app.

Track A, native-route-privacy decision.

Proves, against the **real** ``neuconn_app/app.py`` running on an isolated
synthetic project (controlled HOME/XDG/config/data/auth roots, dynamic port,
no real data, never ports 8500/8501):

* all 8 retired slugs never render their former native content, both
  signed-out and signed-in;
* an unauthenticated visitor sees only the normal app login/fallback;
* the authenticated custom app still renders.

The retired module files were DELETED after the privacy retirement; they are not
retained for redesign. ``neuconn_app/pages`` and ``neuconn_app/legacy_pages``
must both be absent.

Uses the shared ``tests/e2e/conftest.py`` helpers, so server lifecycle, log
capture and process-group cleanup are the lane's own. Failure screenshots go to
the already-gated result directory and a capture error is a distinct, immediate
failure.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from tests.e2e import conftest as cf  # noqa: E402
from tests.ui_inventory import a1_native_probe as probe  # noqa: E402

#: All 8 retired slugs and a marker that must never appear for each.
FORBIDDEN_MARKERS = {
    "General_QC": "General Quality Control",
    "fMRI": "fMRI Analysis Pipeline",
    "Connectivity": "fMRI Connectivity Analysis",
    "dMRI": "dMRI Analysis Pipeline",
    "Comparison": "Analysis Comparison Tool",
    "matrix_demo": "Correlation Matrix Visualization Demo",
    "Pipeline_Builder": "Pipeline Builder",
    "Group_Statistics": "Group-Level Statistics Explorer",
}

pytestmark = pytest.mark.slow


def test_pages_and_legacy_pages_directories_do_not_exist() -> None:
    """Both the auto-discovery dir and the retired-file dir must be gone."""
    assert not (REPO_ROOT / "neuconn_app" / "pages").exists()
    assert not (REPO_ROOT / "neuconn_app" / "legacy_pages").exists()


@pytest.fixture(scope="module")
def real_app_server(tmp_path_factory):
    """Start the real app against an isolated synthetic project."""
    root = tmp_path_factory.mktemp("retired_native_real_app")

    project_root = root / "project"
    (project_root / "bids").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (project_root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-001\n", encoding="utf-8"
    )

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "Retired Native E2E"\n'
        "paths:\n"
        f'  bids_dir: "{project_root}/bids"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n',
        encoding="utf-8",
    )
    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  synthetic:\n"
        '    label: "Retired Native E2E"\n'
        f'    root: "{project_root}"\n'
        f'    config: "{config}"\n'
        f'    bids_dir: "{project_root}/bids"\n'
        f'    dicom_dir: "{project_root}/dicom"\n'
        f'    ingest_dir: "{project_root}/.neuconn/ingest"\n'
        f'    archive_dir: "{project_root}/.neuconn/dicom_archive"\n'
        '    roles: ["admin"]\n'
        '    expected_sessions: ["ses-01"]\n'
        "auth:\n"
        f'  users_file: "{project_root}/.neuconn/auth/users.yaml"\n'
        "  session_hours: 8\n"
        "  max_failed_attempts: 5\n"
        "  lockout_minutes: 15\n"
        "  min_password_length: 10\n",
        encoding="utf-8",
    )

    # Create a synthetic RA user against the isolated auth root.
    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    os.environ["NEUCONN_ACTIVE_PROJECT"] = "synthetic"
    try:
        from utils.auth import create_user
        from utils.projects import auth_settings

        auth = auth_settings()
        create_user(auth, "ra1", "test-password-123", role="ra", projects=["synthetic"])
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)
        os.environ.pop("NEUCONN_ACTIVE_PROJECT", None)

    with cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="retired_native_real_app",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "synthetic",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def test_unauthenticated_visitor_sees_only_login(browser, real_app_server) -> None:
    session = probe.BrowserSession.from_browser(browser)
    try:
        context = session.ensure()
        page = context.new_page()
        try:
            page.goto(real_app_server, wait_until="domcontentloaded")
            page.wait_for_timeout(3_000)
            body = page.locator("body").inner_text()
        finally:
            page.close()
    finally:
        session.close()

    assert "Sign in" in body, "unauthenticated visitor should see the login form"
    for marker in FORBIDDEN_MARKERS.values():
        assert marker not in body, f"native demo content leaked on the login page: {marker}"


def test_ingest_deep_link_survives_a_full_reload(browser, real_app_server) -> None:
    """A full reload requires re-authentication, after which the deep link holds.

    This is NOT a claim that a reload preserves the session: a reload always
    starts a new Streamlit session. The ``st.navigation`` shell only makes
    browser **Back** client-side (demonstrated by
    ``test_browser_back_stays_within_ingest``). What is asserted here is that
    after re-authenticating, the ``ingest_page`` deep link is still honoured.
    """
    session = probe.BrowserSession.from_browser(browser)
    try:
        context = session.ensure()
        page = context.new_page()
        try:
            page.goto(real_app_server, wait_until="domcontentloaded")
            page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
            page.locator('[data-testid="stSelectbox"]').first.click()
            page.get_by_role("option", name="Retired Native E2E").click()
            page.locator('input[type="text"]').first.fill("ra1")
            page.locator('input[type="password"]').first.fill("test-password-123")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_timeout(2_000)

            sidebar = page.locator('[data-testid="stSidebar"]')
            sidebar.get_by_text("Data Ingest", exact=False).click()
            page.wait_for_timeout(500)
            sidebar.locator('[data-testid="stSelectbox"]').first.click()
            page.get_by_role("option", name="Upload DICOM").click()
            page.get_by_text("Small upload / single session", exact=False).wait_for(
                timeout=30_000
            )

            deep_link = page.url
            assert "ingest_page=" in deep_link, deep_link

            # A full reload starts a NEW Streamlit session, so re-authentication
            # is required. The deep link must still be honoured afterwards.
            page.goto(deep_link, wait_until="domcontentloaded")
            page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
            page.locator('[data-testid="stSelectbox"]').first.click()
            page.get_by_role("option", name="Retired Native E2E").click()
            page.locator('input[type="text"]').first.fill("ra1")
            page.locator('input[type="password"]').first.fill("test-password-123")
            page.get_by_role("button", name="Sign in").click()

            page.get_by_text("Small upload / single session", exact=False).wait_for(
                timeout=30_000
            )
        finally:
            page.close()
    finally:
        session.close()


def test_signed_in_visitor_sees_no_retired_content_and_the_app_renders(
    browser, real_app_server
) -> None:
    """While authenticated, no retired content appears and the app still works.

    This proves retirement did not break the authenticated custom app, and that
    a signed-in user cannot reach retired native content by URL.
    """
    session = probe.BrowserSession.from_browser(browser)
    try:
        context = session.ensure()
        page = context.new_page()
        try:
            page.goto(real_app_server, wait_until="domcontentloaded")
            page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
            page.locator('[data-testid="stSelectbox"]').first.click()
            page.get_by_role("option", name="Retired Native E2E").click()
            page.locator('input[type="text"]').first.fill("ra1")
            page.locator('input[type="password"]').first.fill("test-password-123")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_timeout(2_500)

            # The authenticated custom app must still render.
            assert page.locator('[data-testid="stSidebar"]').count() >= 1
            body = page.locator("body").inner_text()
            assert "NeuConn" in body, "authenticated custom app did not render"

            # No retired content anywhere on the authenticated page.
            for slug, marker in sorted(FORBIDDEN_MARKERS.items()):
                assert marker not in body, (
                    f"retired content for /{slug} leaked into the authenticated app"
                )

            # And no retired content is reachable by direct URL while signed in.
            for slug in sorted(FORBIDDEN_MARKERS):
                page.goto(f"{real_app_server}/{slug}", wait_until="domcontentloaded")
                page.wait_for_timeout(2_000)
                slug_body = page.locator("body").inner_text()
                assert FORBIDDEN_MARKERS[slug] not in slug_body, (
                    f"signed-in user reached retired route /{slug}"
                )
        finally:
            page.close()
    finally:
        session.close()


def test_retired_slugs_never_render_native_content(browser, real_app_server) -> None:
    session = probe.BrowserSession.from_browser(browser)
    observed: dict[str, str] = {}
    try:
        for slug, marker in sorted(FORBIDDEN_MARKERS.items()):
            context = session.ensure()
            page = context.new_page()
            try:
                page.goto(f"{real_app_server}/{slug}", wait_until="domcontentloaded")
                page.wait_for_timeout(2_500)
                observed[slug] = page.locator("body").inner_text()
            finally:
                page.close()
    finally:
        session.close()

    for slug, body in sorted(observed.items()):
        assert FORBIDDEN_MARKERS[slug] not in body, (
            f"retired route /{slug} rendered its former native content"
        )
        # An unauthenticated visitor must only ever see the app login/fallback.
        assert "Sign in" in body or "Page not found" in body, (
            f"retired route /{slug} rendered unexpected content"
        )
