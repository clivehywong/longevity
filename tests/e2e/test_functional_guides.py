"""Browser evidence for the two standalone functional-imaging guides.

Runs the **real** ``neuconn_app/app.py`` against an isolated synthetic project
(controlled HOME/XDG/config/data/auth roots, dynamic port, never a fixed app
port, no real data, no jobs, no real accounts). Headless Chromium at the fixed
1920x1080 viewport, enforced by ``tests/e2e/conftest.py``.

Both guides are **static files** served by Streamlit at
``/app/static/<artifact>.xml``. The two new Streamlit pages are only
authenticated launchers that link to them, so the reader gets a full-height
standalone document in a separate browser tab instead of a fixed-height iframe.
Because ``neuconn_app/static/`` is served without authentication, each artifact
is additionally checked in a fresh anonymous browser context.

Nothing here bypasses or approves a gate: the launchers must stay readable
while the QC gate is unapproved, and the gate-locked pages must stay locked.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from tests.e2e import conftest as cf  # noqa: E402

pytestmark = pytest.mark.slow

PROJECT_ID = "longevity"
PROJECT_LABEL = "Synthetic Functional Guides"
PASSWORD = "test-password-123"

ANALYST = "analyst1"
ADMIN = "admin1"
RA = "ra1"

FMRI_CATEGORY = "\U0001f9e0 fMRI Analysis"
PREPROCESSING_STAGE = "\U0001f527 Preprocessing"
SUBJECT_STAGE = "\U0001f464 Subject-Level"
GROUP_STAGE = "\U0001f465 Group-Level"

LAUNCHER_LINK = "Open guide in new tab"

#: (pipeline stage, sidebar option, artifact, theme storage key, document title)
GUIDES = (
    (
        PREPROCESSING_STAGE,
        "\U0001f4d6 Preprocessing Guide",
        "functional_preprocessing_guide.xml",
        "neuconn.functionalPreprocessingGuide.theme",
        "Functional preprocessing guide",
    ),
    (
        SUBJECT_STAGE,
        "\U0001f4d6 Functional Analysis Guide",
        "functional_analysis_guide.xml",
        "neuconn.functionalAnalysisGuide.theme",
        "Functional analysis guide",
    ),
)

#: A real study subject id must never appear in a published static document.
REAL_SUBJECT_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")

EVIDENCE_DIR = cf.SCREENSHOT_DIR


# ---------------------------------------------------------------------------
# Isolated synthetic production app
# ---------------------------------------------------------------------------


def _write_project(root: Path) -> Path:
    project_root = root / PROJECT_ID
    (project_root / "bids").mkdir(parents=True, exist_ok=True)
    (project_root / "dicom").mkdir(parents=True, exist_ok=True)
    (project_root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-901\n", encoding="utf-8"
    )
    config = root / f"{PROJECT_ID}_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        f'  name: "{PROJECT_LABEL}"\n'
        "paths:\n"
        f'  bids_dir: "{project_root}/bids"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n',
        encoding="utf-8",
    )
    return config


@pytest.fixture(scope="module")
def guides_app_server(tmp_path_factory):
    """The real app on an isolated synthetic project with all three roles."""

    root = tmp_path_factory.mktemp("functional_guides_app")
    config = _write_project(root)

    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        f"  {PROJECT_ID}:\n"
        f'    label: "{PROJECT_LABEL}"\n'
        f'    root: "{root / PROJECT_ID}"\n'
        f'    config: "{config}"\n'
        f'    bids_dir: "{root / PROJECT_ID / "bids"}"\n'
        f'    dicom_dir: "{root / PROJECT_ID / "dicom"}"\n'
        f'    ingest_dir: "{root / PROJECT_ID / ".neuconn" / "ingest"}"\n'
        f'    archive_dir: "{root / PROJECT_ID / ".neuconn" / "dicom_archive"}"\n'
        '    roles: ["admin"]\n'
        '    expected_sessions: ["ses-01", "ses-02"]\n'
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
        create_user(
            auth, ANALYST, PASSWORD, role="analyst", projects=[PROJECT_ID]
        )
        create_user(auth, ADMIN, PASSWORD, role="admin", projects=[PROJECT_ID])
        create_user(auth, RA, PASSWORD, role="ra", projects=[PROJECT_ID])
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)

    with cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        root,
        log_name="functional_guides_app",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": PROJECT_ID,
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _evidence(page, name: str) -> Path:
    """Write a review screenshot. A capture error must fail the test loudly."""

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    target = EVIDENCE_DIR / f"functional-guide-evidence-{name}.png"
    page.screenshot(path=str(target), full_page=False)
    if not target.is_file():
        raise RuntimeError(f"evidence screenshot was not written: {target}")
    if target.stat().st_size <= 0:
        raise RuntimeError(f"evidence screenshot is empty: {target}")
    return target


def _guard_external(context, base_url: str) -> list[str]:
    """Collect every request that does not stay on the synthetic server."""

    external: list[str] = []

    def _on_request(request) -> None:
        url = request.url
        if url.startswith(base_url) or url.startswith(("data:", "blob:", "about:")):
            return
        external.append(url)

    context.on("request", _on_request)
    return external


def _sign_in(page, base_url: str, username: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=PROJECT_LABEL).click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.locator('[data-testid="stSidebar"]').wait_for(timeout=30_000)
    page.wait_for_timeout(1_500)


def _sidebar(page):
    return page.locator('[data-testid="stSidebar"]')


def _open_fmri(page, stage: str, option: str) -> None:
    """Navigate to one fMRI Analysis page through the real sidebar."""

    sidebar = _sidebar(page)
    sidebar.get_by_text(FMRI_CATEGORY, exact=True).click()
    page.wait_for_timeout(800)
    sidebar.get_by_text(stage, exact=True).click()
    page.wait_for_timeout(800)
    sidebar.locator('[data-testid="stSelectbox"]').last.click()
    page.get_by_role("option", name=option, exact=True).click()
    page.wait_for_timeout(1_500)


def _open_launcher(page, base_url: str, username: str, stage: str, option: str):
    """Sign in and land on an authenticated guide launcher."""

    _sign_in(page, base_url, username)
    _open_fmri(page, stage, option)
    link = page.get_by_role("link", name=LAUNCHER_LINK)
    link.wait_for(timeout=30_000)
    return link


def _open_guide_tab(page):
    """Click the launcher control and return the standalone guide tab."""

    with page.expect_popup(timeout=30_000) as popup_info:
        page.get_by_role("link", name=LAUNCHER_LINK).click()
    guide = popup_info.value
    guide.wait_for_load_state("domcontentloaded")
    guide.locator("#task-index").wait_for(timeout=30_000)
    return guide


def _assert_standalone_document(page, artifact: str, title: str) -> None:
    """No iframe, full natural height, no outer Streamlit scrolling frame."""

    assert page.url.endswith(f"/app/static/{artifact}"), page.url
    assert page.evaluate("() => window.top === window.self"), "the guide is framed"
    assert page.evaluate("() => document.querySelectorAll('iframe').length") == 0
    metrics = page.evaluate(
        "() => ({"
        " scrollHeight: document.documentElement.scrollHeight,"
        " bodyScrollHeight: document.body.scrollHeight,"
        " innerHeight: window.innerHeight,"
        " frames: window.frames.length,"
        " inlineHeight: document.body.style.height"
        "})"
    )
    assert metrics["frames"] == 0, metrics
    assert metrics["inlineHeight"] == "", metrics
    assert metrics["scrollHeight"] > metrics["innerHeight"], metrics
    assert metrics["bodyScrollHeight"] > metrics["innerHeight"], metrics

    for anchor in ("task-index", "task-workflows", "detailed-reference"):
        assert page.evaluate("id => document.getElementById(id) !== null", anchor)

    headings = page.evaluate(
        "() => Array.from(document.querySelectorAll('h1')).map(h => h.textContent)"
    )
    assert headings == [title], headings


def _assert_images_and_overflow(page) -> None:
    stats = page.evaluate(
        "() => ({"
        " total: document.images.length,"
        " broken: Array.from(document.images)"
        "   .filter(i => !(i.complete && i.naturalWidth > 0)).length,"
        " scrollWidth: document.documentElement.scrollWidth,"
        " clientWidth: document.documentElement.clientWidth"
        "})"
    )
    assert stats["total"] > 0, "the guide embeds no screenshots"
    assert stats["broken"] == 0, f"{stats['broken']} embedded images failed to load"
    assert stats["scrollWidth"] <= stats["clientWidth"] + 1, stats


def _assert_synthetic_only(page) -> None:
    body = page.evaluate("() => document.body.innerText")
    assert REAL_SUBJECT_RE.search(body) is None, "a real subject id is rendered"
    for needle in ("token=", "upload_token", "bearer ", "api_key"):
        assert needle not in body.lower(), needle


def _assert_no_app_chrome(page) -> None:
    assert page.get_by_role("button", name="Sign in").count() == 0
    assert page.locator('[data-testid="stSidebar"]').count() == 0
    assert "Select Category:" not in page.locator("body").inner_text()


# ---------------------------------------------------------------------------
# Authenticated launchers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("username", (ANALYST, ADMIN))
@pytest.mark.parametrize("stage,option,artifact,theme_key,title", GUIDES)
def test_authorized_roles_open_the_launcher_and_the_guide_tab(
    page, guides_app_server, username, stage, option, artifact, theme_key, title
):
    del theme_key
    base_url = guides_app_server
    external = _guard_external(page.context, base_url)

    link = _open_launcher(page, base_url, username, stage, option)
    href = link.get_attribute("href")
    assert href is not None, "the launcher control has no href"
    assert href.startswith(base_url), href
    assert href.endswith(f"/app/static/{artifact}"), href

    body = page.locator("body").inner_text()
    assert "Administrator access required" not in body
    assert "Analysis access requires" not in body
    _evidence(page, f"launcher-{username}-{artifact.replace('.xml', '')}")

    guide = _open_guide_tab(page)
    _assert_standalone_document(guide, artifact, title)
    _assert_synthetic_only(guide)
    _assert_images_and_overflow(guide)
    assert guide.evaluate("() => window.scrollY") == 0
    _evidence(guide, f"standalone-light-{artifact.replace('.xml', '')}")

    # The launcher tab is untouched and stays inside the app.
    assert page.url.startswith(base_url), page.url
    assert page.get_by_role("link", name=LAUNCHER_LINK).count() == 1
    assert external == [], external


def test_ra_cannot_reach_either_guide(page, guides_app_server):
    """An RA keeps Data Ingest + Data QC only; no launcher is rendered."""

    _sign_in(page, guides_app_server, RA)

    radio = _sidebar(page).locator('[data-testid="stRadio"]').first
    radio.wait_for(timeout=30_000)
    categories = [line.strip() for line in radio.inner_text().splitlines() if line.strip()]

    assert any("Data Ingest" in line for line in categories), categories
    assert any("Data QC" in line for line in categories), categories
    for forbidden in ("fMRI Analysis", "dMRI Analysis", "Comparison", "Settings"):
        assert not any(forbidden in line for line in categories), categories

    body = page.locator("body").inner_text()
    assert "Analysis access requires" not in body
    assert LAUNCHER_LINK not in body
    assert page.get_by_role("link", name=LAUNCHER_LINK).count() == 0


def test_guides_do_not_change_or_bypass_any_gate(page, guides_app_server):
    """The launchers are readable while unapproved; every gate stays as it was."""

    _sign_in(page, guides_app_server, ANALYST)

    sidebar = _sidebar(page)
    sidebar.get_by_text(FMRI_CATEGORY, exact=True).click()
    page.wait_for_timeout(1_000)
    # The gate summary is unchanged and still reports the unapproved gate.
    assert "🟠 XCP-D QC approval" in sidebar.inner_text()

    sidebar.get_by_text(SUBJECT_STAGE, exact=True).click()
    page.wait_for_timeout(1_000)
    warning = "Subject-level analysis is locked until the Post-XCP-D QC gate is approved."
    assert warning in page.locator("body").inner_text()

    sidebar.locator('[data-testid="stSelectbox"]').last.click()
    page.get_by_role("option", name="📖 Functional Analysis Guide", exact=True).click()
    page.wait_for_timeout(1_500)
    page.get_by_role("link", name=LAUNCHER_LINK).wait_for(timeout=30_000)
    # Reading the guide does not approve the gate: the warning is still shown.
    assert warning in page.locator("body").inner_text()
    assert "🟠 XCP-D QC approval" in sidebar.inner_text()

    # There is deliberately no second, Group-Level route to the guide.
    sidebar.get_by_text(GROUP_STAGE, exact=True).click()
    page.wait_for_timeout(1_000)
    group_select = sidebar.locator('[data-testid="stSelectbox"]').last
    group_select.click()
    options = page.get_by_role("option")
    labels = [options.nth(index).inner_text() for index in range(options.count())]
    assert not any("Guide" in label for label in labels), labels

    page.get_by_role("option", name="Voxelwise", exact=True).click()
    page.wait_for_timeout(1_200)
    body = page.locator("body").inner_text()
    assert "Group-level analysis is locked until the Post-XCP-D QC gate is approved." in body
    assert page.get_by_role("link", name=LAUNCHER_LINK).count() == 0


def test_launcher_adds_no_history_entry_and_navigation_is_unchanged(
    page, guides_app_server
):
    """The read-only launcher must not change the app's Back semantics.

    The fMRI sidebar navigation deliberately carries no deep-link query
    parameter, so browser Back behaves exactly as it did before this stage.
    What this stage must not do is push a history entry of its own, and existing
    navigation (including the unchanged default page) must keep working.
    """

    base_url = guides_app_server
    _sign_in(page, base_url, ANALYST)

    sidebar = _sidebar(page)
    sidebar.get_by_text(FMRI_CATEGORY, exact=True).click()
    page.wait_for_timeout(1_000)
    sidebar.get_by_text(PREPROCESSING_STAGE, exact=True).click()
    page.wait_for_timeout(1_000)

    # The default preprocessing page is unchanged.
    select = sidebar.locator('[data-testid="stSelectbox"]').last
    assert "fMRI Dashboard" in select.inner_text()

    before = page.evaluate("() => window.history.length")

    _open_fmri(page, PREPROCESSING_STAGE, "📖 Preprocessing Guide")
    link = page.get_by_role("link", name=LAUNCHER_LINK)
    link.wait_for(timeout=30_000)
    assert link.get_attribute("target") == "_blank"
    assert page.evaluate("() => window.history.length") == before

    guide = _open_guide_tab(page)
    _assert_standalone_document(
        guide, "functional_preprocessing_guide.xml", "Functional preprocessing guide"
    )
    # The launcher tab is untouched by opening the guide.
    assert page.url.startswith(base_url), page.url
    assert page.evaluate("() => window.history.length") == before
    assert page.get_by_role("link", name=LAUNCHER_LINK).count() == 1

    # Existing navigation still works and still lands on the default page.
    _open_fmri(page, PREPROCESSING_STAGE, "📊 fMRI Dashboard")
    assert page.get_by_role("link", name=LAUNCHER_LINK).count() == 0
    assert page.evaluate("() => window.history.length") == before
    assert page.url.startswith(base_url), page.url


# ---------------------------------------------------------------------------
# Unauthenticated static artifacts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stage,option,artifact,theme_key,title", GUIDES)
def test_anonymous_static_guide_is_synthetic_only_and_self_contained(
    browser, guides_app_server, stage, option, artifact, theme_key, title
):
    """The static route needs no session and must render no app chrome."""

    del stage, option, theme_key
    base_url = guides_app_server
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    external = _guard_external(context, base_url)
    try:
        guide = context.new_page()
        guide.goto(
            base_url + f"/app/static/{artifact}", wait_until="domcontentloaded"
        )
        guide.locator("#task-index").wait_for(timeout=30_000)

        _assert_no_app_chrome(guide)
        _assert_standalone_document(guide, artifact, title)
        _assert_synthetic_only(guide)
        _assert_images_and_overflow(guide)
        assert "Synthetic demo data" in guide.locator("body").inner_text()
        assert external == [], external
    finally:
        context.close()


@pytest.mark.parametrize("stage,option,artifact,theme_key,title", GUIDES)
def test_floating_index_stays_visible_and_dark_preference_persists(
    browser, guides_app_server, stage, option, artifact, theme_key, title
):
    """Deep scroll keeps the sticky task index; the theme choice survives reload."""

    del stage, option, title
    base_url = guides_app_server
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    external = _guard_external(context, base_url)
    try:
        guide = context.new_page()
        guide.goto(
            base_url + f"/app/static/{artifact}", wait_until="domcontentloaded"
        )
        guide.locator("#task-index").wait_for(timeout=30_000)

        guide.evaluate(
            "id => document.getElementById(id).scrollIntoView({block: 'start'})",
            "detailed-reference",
        )
        guide.wait_for_timeout(500)
        assert guide.evaluate("() => window.scrollY") > 500

        nav = guide.locator("nav.task-index-nav")
        assert nav.is_visible(), "the floating task index is not visible after scrolling"
        box = nav.bounding_box()
        assert box is not None
        assert box["y"] >= 0, box
        assert box["width"] <= 320, box
        content = guide.locator("div.guide-content").bounding_box()
        assert content is not None
        assert box["x"] + box["width"] <= content["x"] + 1, (box, content)

        guide.locator('[data-theme-option="dark"]').click()
        guide.wait_for_timeout(300)
        assert guide.locator("html").get_attribute("data-theme") == "dark"
        assert guide.locator('[data-theme-option="dark"]').get_attribute(
            "aria-pressed"
        ) == "true"
        assert guide.evaluate("() => getComputedStyle(document.body).backgroundColor") == (
            "rgb(13, 17, 23)"
        )
        _evidence(guide, f"standalone-dark-{artifact.replace('.xml', '')}")

        guide.reload(wait_until="domcontentloaded")
        guide.locator("#task-index").wait_for(timeout=30_000)
        assert guide.locator("html").get_attribute("data-theme") == "dark"
        assert guide.evaluate(
            f"() => localStorage.getItem('{theme_key}')"
        ) == "dark"
        assert guide.evaluate("() => getComputedStyle(document.body).backgroundColor") == (
            "rgb(13, 17, 23)"
        )

        guide.locator('[data-theme-option="system"]').click()
        guide.wait_for_timeout(300)
        assert guide.locator('[data-theme-option="system"]').get_attribute(
            "aria-pressed"
        ) == "true"
        assert guide.evaluate(
            f"() => localStorage.getItem('{theme_key}')"
        ) == "system"
        assert external == [], external
    finally:
        context.close()
