"""Analyst role navigation on the real app, against an isolated synthetic project.

Proves, against the **real** ``neuconn_app/app.py`` running on isolated
synthetic projects (controlled HOME/XDG/config/data/auth roots, dynamic port,
no real data, never the fixed app ports):

* an analyst sees the analysis categories of a project that exposes them, and
  can open fMRI Analysis without an administrator prompt;
* an analyst never sees Settings or Pipeline Builder;
* an RA still sees Data Ingest + Data QC only;
* an administrator's navigation is unchanged;
* a project that does not expose analysis hides it from every role;
* sign-in is refused for an account with an invalid stored role and for a
  disabled account;
* disabling an account mid-session drops the session on the next rerun;
* signing out returns to the sign-in form.

Only synthetic accounts and synthetic subject labels are used. Failure
screenshots are written by ``tests/e2e/conftest.py``; a capture error fails the
test loudly and is never worked around.

Not covered here: the authorized identity-reviewer stored-key rewrite. That
needs a review-ready ingest attempt with a stored-key mismatch, an identity
registry and a T1 artifact set, which this lane does not build; the equivalent
fresh-account recheck is covered by the unit-lane AppTest in
``tests/ingest/test_identity_key_recheck.py``.
"""

from __future__ import annotations

import os
import sys
import time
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

ANALYSIS_LABELS = ("fMRI Analysis", "dMRI Analysis", "Comparison")
ADMIN_ONLY_LABELS = ("Settings", "Pipeline Builder")

#: Filled by ``analyst_app_server`` so the extra-account tests can write to the
#: same isolated users file the running app reads.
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
def analyst_app_server(tmp_path_factory):
    """Start the real app against two isolated synthetic projects."""

    root = tmp_path_factory.mktemp("analyst_role_app")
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
        _SERVER_STATE["registry"] = registry
        create_user(
            auth,
            "analyst1",
            PASSWORD,
            role="analyst",
            projects=["longevity", "loneliness"],
        )
        create_user(
            auth, "ra1", PASSWORD, role="ra", projects=["longevity", "loneliness"]
        )
        create_user(
            auth, "admin1", PASSWORD, role="admin", projects=["longevity", "loneliness"]
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)

    with cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="analyst_role_app",
        env_overrides={"NEUCONN_PROJECTS_CONFIG": str(registry)},
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str, username: str, project_label: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=project_label).click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(2_500)


def _categories(page) -> list[str]:
    """The rendered labels of the sidebar's top-level category radio."""

    sidebar = page.locator('[data-testid="stSidebar"]')
    radio = sidebar.locator('[data-testid="stRadio"]').first
    radio.wait_for(timeout=30_000)
    return [line.strip() for line in radio.inner_text().splitlines() if line.strip()]


def _has(categories: list[str], needle: str) -> bool:
    return any(needle in line for line in categories)


def _body(page) -> str:
    return page.locator("body").inner_text()


def test_analyst_sees_analysis_categories_and_no_admin_areas(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "analyst1", LONGEVITY_LABEL)
    categories = _categories(page)

    assert _has(categories, "Data Ingest"), categories
    assert _has(categories, "Data QC"), categories
    for label in ANALYSIS_LABELS:
        assert _has(categories, label), categories
    for label in ADMIN_ONLY_LABELS:
        assert not _has(categories, label), categories
    # Defence in depth: the administrator-only area is not rendered anywhere.
    assert "Pipeline Builder" not in _body(page)


def test_analyst_opens_fmri_analysis_without_an_admin_prompt(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "analyst1", LONGEVITY_LABEL)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("fMRI Analysis", exact=False).click()
    page.wait_for_timeout(2_500)

    body = _body(page)
    assert "Administrator access required" not in body
    assert "Analysis access requires" not in body
    # The analysis stage navigation is what an authorized analyst must reach.
    assert "Pipeline Stage" in sidebar.inner_text()


def test_analyst_cannot_reach_settings(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "analyst1", LONGEVITY_LABEL)
    body = _body(page)
    assert "Settings" not in _categories(page)
    assert "Administrator access required" not in body


def test_ra_still_cannot_see_analysis(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "ra1", LONGEVITY_LABEL)
    categories = _categories(page)

    assert _has(categories, "Data Ingest"), categories
    assert _has(categories, "Data QC"), categories
    for label in ANALYSIS_LABELS + ADMIN_ONLY_LABELS:
        assert not _has(categories, label), categories
    body = _body(page)
    assert "Pipeline Builder" not in body
    assert "Analysis access requires" not in body


def test_admin_navigation_is_unchanged(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "admin1", LONGEVITY_LABEL)
    categories = _categories(page)

    for label in ANALYSIS_LABELS + ADMIN_ONLY_LABELS:
        assert _has(categories, label), categories


def test_analysis_is_hidden_in_a_project_that_does_not_expose_it(
    page, analyst_app_server
):
    for username in ("analyst1", "admin1"):
        _sign_in(page, analyst_app_server, username, LONELINESS_LABEL)
        categories = _categories(page)
        assert _has(categories, "Data Ingest"), categories
        assert _has(categories, "Data QC"), categories
        for label in ANALYSIS_LABELS:
            assert not _has(categories, label), (username, categories)


# ---------------------------------------------------------------------------
# Session lifecycle: sign-in denial, mid-session disable, sign-out
# ---------------------------------------------------------------------------


def _sign_in_form_visible(page) -> bool:
    return page.get_by_role("button", name="Sign in", exact=True).count() > 0


def _sign_out_button(page):
    """The real Sign out control.

    The canonical sign-in help text contains the words "Sign out" ("Recovery:
    Sign out to end the session; a failed sign-in changes nothing."), so a body
    substring can never prove the button is absent. Only the rendered control
    counts.
    """

    return page.get_by_role("button", name="Sign out", exact=True)


def _signed_out(page) -> bool:
    return _sign_out_button(page).count() == 0


def _extra_accounts() -> dict:
    """Create the synthetic accounts the lifecycle cases need (idempotent).

    ``create_user`` refuses an invalid role, so the invalid-role account is
    produced by rewriting the isolated users file — the same way an
    administrator's mistake would leave it on disk.
    """

    from utils.auth import create_user, load_users, save_users, set_disabled

    auth = _SERVER_STATE["auth"]
    for username, projects in (
        ("session1", ["longevity", "loneliness"]),
        ("invalid1", ["longevity"]),
        ("disabled1", ["longevity"]),
    ):
        try:
            create_user(auth, username, PASSWORD, role="ra", projects=projects)
        except ValueError:
            pass  # already created by an earlier case in this module
    users = load_users(auth)
    users["invalid1"]["role"] = "viewer"
    save_users(auth, users)
    set_disabled(auth, "disabled1", True)
    return auth


def test_sign_in_is_denied_for_an_invalid_role_and_a_disabled_account(
    page, analyst_app_server
):
    _extra_accounts()

    for username, expected in (
        ("invalid1", "no valid role"),
        ("disabled1", "disabled"),
    ):
        _sign_in(page, analyst_app_server, username, LONGEVITY_LABEL)
        assert _sign_in_form_visible(page), username
        body = _body(page)
        assert expected in body, (username, body[:400])
        # No authenticated chrome is rendered for a denied sign-in: the real
        # Sign out control is absent (the sign-in help text mentions the words
        # "Sign out", so only the button proves the session state).
        assert _signed_out(page), username


def test_mid_session_disable_drops_the_session(page, analyst_app_server):
    from utils.auth import set_disabled

    auth = _extra_accounts()
    _sign_in(page, analyst_app_server, "session1", LONGEVITY_LABEL)
    assert _has(_categories(page), "Data Ingest")

    set_disabled(auth, "session1", True)

    # Any rerun inside the same session must re-resolve the account.
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data QC", exact=False).first.click()
    page.wait_for_timeout(3_000)

    assert _sign_in_form_visible(page)
    assert _signed_out(page)


def test_sign_out_returns_to_the_sign_in_form(page, analyst_app_server):
    _sign_in(page, analyst_app_server, "ra1", LONGEVITY_LABEL)
    assert _has(_categories(page), "Data Ingest")
    # The control exists before the click, so its absence afterwards is a real
    # state change rather than a selector that never matched.
    assert _sign_out_button(page).count() == 1

    _sign_out_button(page).click()
    page.wait_for_timeout(3_000)

    assert _sign_in_form_visible(page)
    assert _signed_out(page)


def _select_sidebar_selectbox(page, label: str, option: str) -> None:
    """Select an option from a labeled Streamlit sidebar selectbox."""

    sidebar = page.locator('[data-testid="stSidebar"]')
    container = sidebar.locator('[data-testid="stSelectbox"]').filter(has_text=label).first
    container.wait_for(timeout=15_000)
    container.click()
    page.get_by_role("option", name=option, exact=True).click()
    page.wait_for_timeout(1_500)


def _wait_for_category_state(page, needle: str, present: bool, timeout_ms: int = 15_000) -> None:
    """Wait until the top-level sidebar category radio reflects a project switch."""

    deadline = time.time() + timeout_ms / 1000.0
    last: list[str] = []
    while time.time() < deadline:
        last = _categories(page)
        if _has(last, needle) is present:
            return
        page.wait_for_timeout(250)
    raise AssertionError(
        f"Expected category {needle!r} present={present}, got {last}"
    )


def _wait_for_url_substring(page, needle: str, timeout_ms: int = 15_000) -> None:
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        if needle in page.url:
            return
        page.wait_for_timeout(200)
    raise AssertionError(f"Expected {needle!r} in URL, got {page.url!r}")


def _assert_no_exception(page) -> None:
    page.locator('[data-testid="stStatusWidget"]').wait_for(
        state="hidden", timeout=15_000
    )
    assert page.locator('[data-testid="stException"]').count() == 0, _body(page)[:800]
    assert "KeyError" not in _body(page), _body(page)[:800]


def test_project_switch_roundtrip_on_ingest_dashboard_has_no_keyerror(
    page, analyst_app_server
):
    """Switching projects while on Data Ingest must not raise KeyError."""

    _sign_in(page, analyst_app_server, "analyst1", LONGEVITY_LABEL)
    _wait_for_category_state(page, "fMRI Analysis", present=True)
    _assert_no_exception(page)

    # Trigger dashboard_section on_change callback so the query param is set.
    section_radio = page.locator('[data-testid="stRadio"]').filter(
        has_text="Dashboard section"
    ).first
    section_radio.wait_for(timeout=15_000)
    section_radio.get_by_text("Recent jobs", exact=True).click()
    _wait_for_url_substring(page, "dashboard_section=Recent")
    _assert_no_exception(page)

    # Roundtrip Longevity -> Loneliness -> Longevity on Data Ingest Dashboard.
    _select_sidebar_selectbox(page, "Project", LONELINESS_LABEL)
    _wait_for_category_state(page, "fMRI Analysis", present=False)
    assert _has(_categories(page), "Data Ingest")
    _assert_no_exception(page)

    _select_sidebar_selectbox(page, "Project", LONGEVITY_LABEL)
    _wait_for_category_state(page, "fMRI Analysis", present=True)
    _assert_no_exception(page)

    # Exercise ingest_page on_change callback, then roundtrip projects again.
    _select_sidebar_selectbox(page, "Ingest:", "Participants")
    _wait_for_url_substring(page, "ingest_page=Participants")
    _assert_no_exception(page)

    _select_sidebar_selectbox(page, "Project", LONELINESS_LABEL)
    _wait_for_category_state(page, "fMRI Analysis", present=False)
    _assert_no_exception(page)

    _select_sidebar_selectbox(page, "Project", LONGEVITY_LABEL)
    _wait_for_category_state(page, "fMRI Analysis", present=True)
    _assert_no_exception(page)
