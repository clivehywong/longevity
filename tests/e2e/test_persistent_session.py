"""Headless Chromium E2E tests for signed-session-cookie persistent login.

Proves against the real ``neuconn_app/app.py`` on isolated synthetic projects
(dynamic port, controlled HOME/XDG/auth roots, 1920x1080 headless Chromium):

* checking "Keep me signed in" stores an HMAC-signed cookie (never the password
  or stored password hash) that keeps the user signed in across reload and a
  brand-new tab;
* switching projects updates the remembered cookie without leaving stale state;
* clicking Sign out clears the cookie so reload and new tabs stay signed out;
* disabling an account or resetting its password immediately revokes the cookie;
* leaving "Keep me signed in" unchecked writes no persistent cookie.
"""

from __future__ import annotations

import base64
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
PASSWORD = "test-password-123"
NEW_PASSWORD = "reset-password-456"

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
def persistent_app_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("persistent_session_app")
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
            PASSWORD,
            role="admin",
            projects=["longevity", "loneliness"],
        )
        create_user(
            auth,
            "session1",
            PASSWORD,
            role="ra",
            projects=["longevity", "loneliness"],
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)

    with cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="persistent_session_app",
        env_overrides={"NEUCONN_PROJECTS_CONFIG": str(registry)},
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(
    page,
    base_url: str,
    username: str,
    password: str,
    project_label: str,
    *,
    remember: bool,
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
    page.get_by_role("button", name="Sign out", exact=True).wait_for(timeout=30_000)
    page.wait_for_timeout(1_500)


def _session_cookies(page, base_url: str) -> list[dict]:
    return [
        cookie
        for cookie in page.context.cookies([base_url])
        if cookie["name"].startswith("neuconn_session_")
    ]


def _wait_for_cookie_count(page, base_url: str, expected: int, timeout_s: float = 10.0) -> list[dict]:
    import time

    deadline = time.time() + timeout_s
    cookies: list[dict] = []
    while time.time() < deadline:
        cookies = _session_cookies(page, base_url)
        if len(cookies) == expected:
            return cookies
        page.wait_for_timeout(250)
    return cookies


def _wait_for_cookie_value_change(
    page,
    base_url: str,
    previous_value: str,
    timeout_s: float = 15.0,
) -> list[dict]:
    import time

    deadline = time.time() + timeout_s
    cookies: list[dict] = []
    while time.time() < deadline:
        cookies = _session_cookies(page, base_url)
        if len(cookies) == 1 and cookies[0]["value"] != previous_value:
            return cookies
        page.wait_for_timeout(250)
    return cookies


def test_keep_signed_in_survives_reload_and_new_tab_without_storing_password(
    page, persistent_app_server
):
    import time
    from utils.auth import load_users

    auth = _SERVER_STATE["auth"]
    pw_hash = load_users(auth)["admin1"]["password_hash"]
    before_login = time.time()

    _sign_in(
        page,
        persistent_app_server,
        "admin1",
        PASSWORD,
        LONGEVITY_LABEL,
        remember=True,
    )

    cookies = _wait_for_cookie_count(page, persistent_app_server, 1)
    assert len(cookies) == 1, cookies
    cookie = cookies[0]
    assert cookie["sameSite"] == "Lax"
    assert before_login < cookie["expires"] <= time.time() + 14 * 86400 + 60
    assert PASSWORD not in cookie["value"]
    assert pw_hash not in cookie["value"]
    encoded = cookie["value"].split(".", 1)[0]
    decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode(
        "utf-8"
    )
    assert PASSWORD not in decoded
    assert pw_hash not in decoded

    new_page = page.context.new_page()
    try:
        new_page.goto(persistent_app_server, wait_until="domcontentloaded")
        new_page.get_by_role("button", name="Sign out", exact=True).wait_for(
            timeout=30_000
        )
        assert new_page.get_by_role("button", name="Sign in", exact=True).count() == 0
        assert LONGEVITY_LABEL in new_page.locator('[data-testid="stSidebar"]').inner_text()
    finally:
        new_page.close()

    page.reload(wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign out", exact=True).wait_for(timeout=30_000)
    assert page.get_by_role("button", name="Sign in", exact=True).count() == 0


def test_project_switch_updates_remembered_cookie_project(page, persistent_app_server):
    _sign_in(
        page,
        persistent_app_server,
        "admin1",
        PASSWORD,
        LONGEVITY_LABEL,
        remember=True,
    )
    before = _wait_for_cookie_count(page, persistent_app_server, 1)
    assert len(before) == 1

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=LONELINESS_LABEL).click()

    after = _wait_for_cookie_value_change(
        page, persistent_app_server, before[0]["value"]
    )
    assert len(after) == 1
    assert after[0]["value"] != before[0]["value"]

    new_page = page.context.new_page()
    try:
        new_page.goto(persistent_app_server, wait_until="domcontentloaded")
        new_page.get_by_role("button", name="Sign out", exact=True).wait_for(
            timeout=30_000
        )
        sidebar_text = new_page.locator('[data-testid="stSidebar"]').inner_text()
        assert f"📁 {LONELINESS_LABEL}" in sidebar_text, sidebar_text
    finally:
        new_page.close()


def test_sign_out_clears_persistent_cookie(page, persistent_app_server):
    _sign_in(
        page,
        persistent_app_server,
        "admin1",
        PASSWORD,
        LONGEVITY_LABEL,
        remember=True,
    )
    assert len(_wait_for_cookie_count(page, persistent_app_server, 1)) == 1

    page.get_by_role("button", name="Sign out", exact=True).click()
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    assert _wait_for_cookie_count(page, persistent_app_server, 0) == []

    page.reload(wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)

    new_page = page.context.new_page()
    try:
        new_page.goto(persistent_app_server, wait_until="domcontentloaded")
        new_page.get_by_role("button", name="Sign in", exact=True).wait_for(
            timeout=30_000
        )
    finally:
        new_page.close()


def test_disabled_account_and_password_reset_revoke_persistent_cookie(
    page, persistent_app_server
):
    from utils.auth import reset_password, set_disabled

    auth = _SERVER_STATE["auth"]
    try:
        _sign_in(
            page,
            persistent_app_server,
            "session1",
            PASSWORD,
            LONGEVITY_LABEL,
            remember=True,
        )
        assert len(_wait_for_cookie_count(page, persistent_app_server, 1)) == 1

        set_disabled(auth, "session1", True)
        disabled_tab = page.context.new_page()
        try:
            disabled_tab.goto(persistent_app_server, wait_until="domcontentloaded")
            disabled_tab.get_by_role("button", name="Sign in", exact=True).wait_for(
                timeout=30_000
            )
            assert _wait_for_cookie_count(disabled_tab, persistent_app_server, 0) == []
        finally:
            disabled_tab.close()

        set_disabled(auth, "session1", False)
        _sign_in(
            page,
            persistent_app_server,
            "session1",
            PASSWORD,
            LONGEVITY_LABEL,
            remember=True,
        )
        assert len(_wait_for_cookie_count(page, persistent_app_server, 1)) == 1

        reset_password(auth, "session1", NEW_PASSWORD)
        # Open tab switching projects must be revoked, never re-mint a cookie.
        sidebar = page.locator('[data-testid="stSidebar"]')
        sidebar.locator('[data-testid="stSelectbox"]').first.click()
        page.get_by_role("option", name=LONELINESS_LABEL).click()
        page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
        assert _wait_for_cookie_count(page, persistent_app_server, 0) == []

        reset_tab = page.context.new_page()
        try:
            reset_tab.goto(persistent_app_server, wait_until="domcontentloaded")
            reset_tab.get_by_role("button", name="Sign in", exact=True).wait_for(
                timeout=30_000
            )
            assert _wait_for_cookie_count(reset_tab, persistent_app_server, 0) == []
        finally:
            reset_tab.close()
    finally:
        set_disabled(auth, "session1", False)
        reset_password(auth, "session1", PASSWORD)


def test_unchecked_sign_in_does_not_set_persistent_cookie(page, persistent_app_server):
    _sign_in(
        page,
        persistent_app_server,
        "admin1",
        PASSWORD,
        LONGEVITY_LABEL,
        remember=False,
    )
    assert _wait_for_cookie_count(page, persistent_app_server, 0, timeout_s=3.0) == []

    page.reload(wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
