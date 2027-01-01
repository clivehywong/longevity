"""Headless Chromium E2E tests for in-app password & admin user management UI.

Proves against the real ``neuconn_app/app.py`` on isolated synthetic projects
(dynamic port, controlled HOME/XDG/auth roots, 1920x1080 headless Chromium):

* any signed-in user can change their own password from the sidebar
  "Change password" expander; their current tab stays signed in while any
  previous persistent cookie is rejected;
* an administrator can reset another user's password in Settings -> Users,
  immediately revoking the target user's persistent cookie;
* an administrator can create and edit users and cannot disable themselves;
* RA and analyst users see Change password but never see Settings.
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

pytestmark = pytest.mark.slow

LONGEVITY_LABEL = "Synthetic Longevity"
LONELINESS_LABEL = "Synthetic Loneliness"
ADMIN_PW = "admin-password-123"
RA_PW = "ra-password-1234"
RA_NEW_PW = "ra-new-password-56"
ANALYST_PW = "analyst-pass-1234"

_SERVER_STATE: dict = {}


def _write_project(root: Path, project_id: str, label: str) -> None:
    project_root = root / project_id
    (project_root / "bids").mkdir(parents=True, exist_ok=True)
    (project_root / "dicom").mkdir(parents=True, exist_ok=True)
    (project_root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-901\n", encoding="utf-8"
    )
    config = root / f"{project_id}_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        f'  name: "{label}"\n'
        "paths:\n"
        f'  bids_dir: "{project_root}/bids"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n',
        encoding="utf-8",
    )


@pytest.fixture(scope="module")
def user_ui_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("user_password_ui_app")
    _write_project(root, "longevity", LONGEVITY_LABEL)
    _write_project(root, "loneliness", LONELINESS_LABEL)

    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  longevity:\n"
        f'    label: "{LONGEVITY_LABEL}"\n'
        f'    root: "{root / "longevity"}"\n'
        f'    config: "{root / "longevity_config.yaml"}"\n'
        f'    bids_dir: "{root / "longevity" / "bids"}"\n'
        f'    dicom_dir: "{root / "longevity" / "dicom"}"\n'
        f'    ingest_dir: "{root / "longevity" / ".neuconn" / "ingest"}"\n'
        f'    archive_dir: "{root / "longevity" / ".neuconn" / "dicom_archive"}"\n'
        '    roles: ["admin"]\n'
        '    expected_sessions: ["ses-01", "ses-02"]\n'
        "  loneliness:\n"
        f'    label: "{LONELINESS_LABEL}"\n'
        f'    root: "{root / "loneliness"}"\n'
        f'    config: "{root / "loneliness_config.yaml"}"\n'
        f'    bids_dir: "{root / "loneliness" / "bids"}"\n'
        f'    dicom_dir: "{root / "loneliness" / "dicom"}"\n'
        f'    ingest_dir: "{root / "loneliness" / ".neuconn" / "ingest"}"\n'
        f'    archive_dir: "{root / "loneliness" / ".neuconn" / "dicom_archive"}"\n'
        '    roles: ["admin"]\n'
        '    expected_sessions: ["ses-01"]\n'
        "auth:\n"
        f'  users_file: "{root / "auth" / "users.yaml"}"\n'
        "  session_hours: 8\n"
        "  remember_days: 14\n"
        "  max_failed_attempts: 5\n"
        "  lockout_minutes: 15\n"
        "  min_password_length: 10\n",
        encoding="utf-8",
    )

    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    try:
        from utils.auth import create_user
        from utils.projects import auth_settings

        auth = auth_settings()
        _SERVER_STATE["auth"] = auth
        create_user(
            auth,
            "admin1",
            ADMIN_PW,
            role="admin",
            projects=["longevity", "loneliness"],
        )
        create_user(
            auth,
            "ra1",
            RA_PW,
            role="ra",
            projects=["longevity", "loneliness"],
        )
        create_user(
            auth,
            "analyst1",
            ANALYST_PW,
            role="analyst",
            projects=["longevity"],
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)

    with cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="user_password_ui_app",
        env_overrides={"NEUCONN_PROJECTS_CONFIG": str(registry)},
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(
    page,
    base_url: str,
    username: str,
    password: str,
    project_label: str = LONGEVITY_LABEL,
    *,
    remember: bool = False,
    expect_success: bool = True,
) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=project_label).click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(password)
    if remember:
        page.get_by_text("Keep me signed in", exact=True).click()
    page.get_by_role("button", name="Sign in", exact=True).click()
    if expect_success:
        page.get_by_role("button", name="Sign out", exact=True).wait_for(timeout=30_000)


def _session_cookies(page, base_url: str) -> list[dict]:
    return [
        cookie
        for cookie in page.context.cookies([base_url])
        if cookie["name"].startswith("neuconn_session_")
    ]


def _wait_cookie_change(page, base_url: str, previous_value: str, timeout_s: float = 15.0) -> list[dict]:
    import time

    deadline = time.time() + timeout_s
    cookies: list[dict] = []
    while time.time() < deadline:
        cookies = _session_cookies(page, base_url)
        if len(cookies) == 1 and cookies[0]["value"] != previous_value:
            return cookies
        page.wait_for_timeout(250)
    return cookies


def _wait_cookie_count(page, base_url: str, expected: int, timeout_s: float = 15.0) -> list[dict]:
    import time

    deadline = time.time() + timeout_s
    cookies: list[dict] = []
    while time.time() < deadline:
        cookies = _session_cookies(page, base_url)
        if len(cookies) == expected:
            return cookies
        page.wait_for_timeout(250)
    return cookies


def _open_settings_users(page) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Settings", exact=False).click()
    page.get_by_role("tab", name="Users").wait_for(timeout=30_000)
    page.get_by_role("tab", name="Users").click()
    page.get_by_text("User Accounts", exact=True).wait_for(timeout=30_000)


def _form_for_button(page, button_name: str):
    return page.locator('[data-testid="stForm"]').filter(
        has=page.get_by_role("button", name=button_name, exact=True)
    ).first


def test_user_changes_own_password_from_sidebar(page, browser, user_ui_server):
    from utils.auth import reset_password

    auth = _SERVER_STATE["auth"]
    other_ctx = browser.new_context(viewport=dict(cf.VIEWPORT))
    other_page = other_ctx.new_page()
    try:
        _sign_in(page, user_ui_server, "ra1", RA_PW, remember=True)
        old_cookies = _wait_cookie_count(page, user_ui_server, 1)
        assert len(old_cookies) == 1
        old_cookie = dict(old_cookies[0])

        sidebar = page.locator('[data-testid="stSidebar"]')
        sidebar.get_by_text("Change password", exact=True).click()
        sidebar.get_by_label("Current password", exact=True).fill("wrong-current-pw")
        sidebar.get_by_label("New password", exact=True).fill(RA_NEW_PW)
        sidebar.get_by_label("Repeat new password", exact=True).fill(RA_NEW_PW)
        sidebar.get_by_role("button", name="Change my password", exact=True).click()
        sidebar.get_by_text("Current password is incorrect.", exact=False).wait_for(
            timeout=15_000
        )

        sidebar.get_by_label("Current password", exact=True).fill(RA_PW)
        sidebar.get_by_label("New password", exact=True).fill(RA_NEW_PW)
        sidebar.get_by_label("Repeat new password", exact=True).fill(RA_NEW_PW)
        sidebar.get_by_role("button", name="Change my password", exact=True).click()
        sidebar.get_by_text("Password updated.", exact=False).wait_for(timeout=15_000)

        new_cookies = _wait_cookie_change(page, user_ui_server, old_cookie["value"])
        assert len(new_cookies) == 1

        # Current tab stays signed in across reload.
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="Sign out", exact=True).wait_for(timeout=30_000)

        # Replay of pre-change cookie in a separate context is rejected.
        other_ctx.add_cookies([old_cookie])
        other_page.goto(user_ui_server, wait_until="domcontentloaded")
        other_page.get_by_role("button", name="Sign in", exact=True).wait_for(
            timeout=30_000
        )

        # Sign out: old password fails, new password succeeds.
        page.get_by_role("button", name="Sign out", exact=True).click()
        page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
        _sign_in(page, user_ui_server, "ra1", RA_PW, expect_success=False)
        page.get_by_text("Invalid username or password.", exact=False).wait_for(
            timeout=15_000
        )
        _sign_in(page, user_ui_server, "ra1", RA_NEW_PW, expect_success=True)
    finally:
        other_ctx.close()
        reset_password(auth, "ra1", RA_PW)


def test_admin_resets_user_password_and_revokes_target_cookie(
    page, browser, user_ui_server
):
    from utils.auth import reset_password

    auth = _SERVER_STATE["auth"]
    ra_ctx = browser.new_context(viewport=dict(cf.VIEWPORT))
    ra_page = ra_ctx.new_page()
    try:
        _sign_in(ra_page, user_ui_server, "ra1", RA_PW, remember=True)
        assert len(_wait_cookie_count(ra_page, user_ui_server, 1)) == 1

        _sign_in(page, user_ui_server, "admin1", ADMIN_PW)
        _open_settings_users(page)

        reset_section = _form_for_button(page, "Reset user password")
        reset_section.locator('[data-testid="stSelectbox"]').first.click()
        page.get_by_role("option", name="ra1", exact=True).click()
        reset_section.get_by_label("New password", exact=True).fill(RA_NEW_PW)
        reset_section.get_by_label("Repeat new password", exact=True).fill(RA_NEW_PW)
        reset_section.get_by_role("button", name="Reset user password", exact=True).click()
        page.get_by_text("Password updated for ra1.", exact=False).wait_for(
            timeout=15_000
        )

        # Target's open remembered tab is immediately revoked on reload.
        ra_page.reload(wait_until="domcontentloaded")
        ra_page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
        assert _wait_cookie_count(ra_page, user_ui_server, 0) == []

        _sign_in(ra_page, user_ui_server, "ra1", RA_NEW_PW)
    finally:
        ra_ctx.close()
        reset_password(auth, "ra1", RA_PW)


def test_admin_creates_and_edits_user_and_guards_self_disable(page, user_ui_server):
    from utils.auth import load_users

    auth = _SERVER_STATE["auth"]
    _sign_in(page, user_ui_server, "admin1", ADMIN_PW)
    _open_settings_users(page)

    # Attempt self-disable on admin1: blocked cleanly.
    edit_section = _form_for_button(page, "Save user account")
    page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Select user to edit"
    ).first.click()
    page.get_by_role("option", name="admin1", exact=True).click()
    edit_section.get_by_text("Account disabled", exact=True).click()
    edit_section.get_by_role("button", name="Save user account", exact=True).click()
    page.get_by_text("You cannot disable your own account.", exact=False).wait_for(
        timeout=15_000
    )

    # Create analyst2.
    create_section = _form_for_button(page, "Create user account")
    create_section.get_by_label("New username", exact=True).fill("analyst2")
    create_section.get_by_label("New display name", exact=True).fill("Analyst Two")
    create_section.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="analyst", exact=True).click()
    create_section.locator('[data-testid="stMultiSelect"]').first.click()
    page.get_by_role("option", name="longevity", exact=True).click()
    create_section.get_by_label("Initial password", exact=True).fill(ANALYST_PW)
    create_section.get_by_label("Repeat initial password", exact=True).fill(ANALYST_PW)
    create_section.get_by_role("button", name="Create user account", exact=True).click()
    page.get_by_text("Created user account analyst2.", exact=False).wait_for(
        timeout=15_000
    )

    # Edit analyst2 twice consecutively — both saves must persist immediately.
    from playwright.sync_api import expect

    page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Select user to edit"
    ).first.click()
    page.get_by_role("option", name="analyst2", exact=True).click()
    edit_section = _form_for_button(page, "Save user account")
    expect(edit_section.get_by_label("Display name", exact=True)).to_have_value(
        "Analyst Two", timeout=15_000
    )
    edit_section.get_by_label("Display name", exact=True).fill("Analyst Edit One")
    edit_section.get_by_role("button", name="Save user account", exact=True).click()
    page.get_by_text("Updated account settings for analyst2.", exact=False).wait_for(
        timeout=15_000
    )
    expect(edit_section.get_by_label("Display name", exact=True)).to_have_value(
        "Analyst Edit One", timeout=15_000
    )
    assert load_users(auth)["analyst2"]["display_name"] == "Analyst Edit One"

    edit_section.get_by_label("Display name", exact=True).fill("Analyst Edit Two")
    edit_section.get_by_text("Lift login lockout", exact=True).click()
    edit_section.get_by_role("button", name="Save user account", exact=True).click()
    import time

    deadline = time.time() + 15.0
    while time.time() < deadline:
        if load_users(auth)["analyst2"]["display_name"] == "Analyst Edit Two":
            break
        page.wait_for_timeout(250)
    assert load_users(auth)["analyst2"]["display_name"] == "Analyst Edit Two"
    expect(edit_section.get_by_label("Display name", exact=True)).to_have_value(
        "Analyst Edit Two", timeout=15_000
    )

    # Sign out and verify analyst2 signs in with fMRI Analysis visible.
    page.get_by_role("button", name="Sign out", exact=True).click()
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    _sign_in(page, user_ui_server, "analyst2", ANALYST_PW)
    assert "fMRI Analysis" in page.locator('[data-testid="stSidebar"]').inner_text()


def test_non_admin_sees_change_password_but_no_settings(page, user_ui_server):
    for uname, pw in (("ra1", RA_PW), ("analyst1", ANALYST_PW)):
        _sign_in(page, user_ui_server, uname, pw)
        sidebar_text = page.locator('[data-testid="stSidebar"]').inner_text()
        assert "Change password" in sidebar_text
        assert "Settings" not in sidebar_text
        page.get_by_role("button", name="Sign out", exact=True).click()
        page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)


def test_sidebar_places_navigation_above_sign_out_and_change_password_last(
    page, user_ui_server
):
    from playwright.sync_api import expect

    _sign_in(page, user_ui_server, "analyst1", ANALYST_PW)
    page.locator('[data-testid="stStatusWidget"]').wait_for(
        state="hidden", timeout=15_000
    )
    sidebar = page.locator('[data-testid="stSidebar"]')

    def _y(locator) -> float:
        locator.wait_for(timeout=15_000)
        box = locator.bounding_box()
        assert box is not None, f"Missing bounding box for {locator}"
        return box["y"]

    category_box = sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category:"
    ).first
    ingest_box = sidebar.locator('[data-testid="stSelectbox"]').filter(
        has_text="Ingest:"
    ).first
    sign_out_btn = sidebar.get_by_role("button", name="Sign out", exact=True)
    change_pw_expander = sidebar.locator('[data-testid="stExpander"]').filter(
        has_text="Change password"
    ).first

    expect(sign_out_btn).to_have_count(1)
    expect(change_pw_expander).to_have_count(1)
    assert _y(category_box) < _y(ingest_box) < _y(sign_out_btn) < _y(change_pw_expander)

    # Switch to fMRI Analysis and confirm sub-navigation also stays above the footer.
    category_box.get_by_text("fMRI Analysis", exact=False).click()
    stage_box = sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Pipeline Stage:"
    ).first
    prep_box = sidebar.locator('[data-testid="stSelectbox"]').filter(
        has_text="Preprocessing:"
    ).first
    stage_box.wait_for(timeout=15_000)
    prep_box.wait_for(timeout=15_000)
    page.locator('[data-testid="stStatusWidget"]').wait_for(
        state="hidden", timeout=15_000
    )

    expect(sign_out_btn).to_have_count(1)
    expect(change_pw_expander).to_have_count(1)
    assert (
        _y(category_box)
        < _y(stage_box)
        < _y(prep_box)
        < _y(sign_out_btn)
        < _y(change_pw_expander)
    )

    sign_out_btn.click()
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
