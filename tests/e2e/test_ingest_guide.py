"""Browser evidence for the standalone DICOM ingest guide.

Uses the **real production** ``ingest_dashboard_server`` fixture from
``tests/e2e/test_ingest_e2e.py`` (isolated synthetic project, controlled
HOME/XDG/config/data/auth roots, dynamic port). Headless Chromium at the fixed
1920x1080 viewport, enforced by ``tests/e2e/conftest.py``.

The guide is a **static file** served by Streamlit at
``/app/static/ingest_guide.xml``. The Streamlit page
``Data Ingest -> Ingest Guide`` is only an authenticated launcher that links to
it, so the RA reads the guide as a full-height standalone document in a
separate browser tab. No required check is skipped here.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from tests.e2e import conftest as e2e_conftest  # noqa: E402
from tests.e2e.test_ingest_e2e import (  # noqa: E402,F401
    ingest_dashboard_server,
)

pytestmark = pytest.mark.slow

# --- generated anchors (see docs/developer/dicom-ingest-architecture.md) -----
TASK_INDEX_ID = "task-index"
TASK_SECTION_ID = "task-workflows"
DETAIL_ID = "detailed-reference"
TASK_SECTION_HEADING_ID = "task-workflows-heading"
DETAIL_SECTION_HEADING_ID = "detailed-reference-heading"
TASK_NAV_HEADING_ID = "task-index-nav-heading"

SES02_ID = "task-2-add-ses-02-for-an-existing-participant"
PENDING_WRONG_ID = "task-6-correct-a-pending-upload-assigned-to-the-wrong-subject-or-session"
BULK_ID = "task-12-upload-many-sessions-or-import-an-already-staged-inbox-tree"
QUICK_ISSUE_ID = "ref-quick-issue-index"
REF_ABOUT_SHOTS_ID = "ref-about-the-screenshots"
REF_PRIVACY_ID = "ref-privacy"
REF_NORMAL_PATH_ID = "ref-normal-ingest-path"

STATIC_PATH = "/app/static/ingest_guide.xml"

EVIDENCE_DIR = e2e_conftest.SCREENSHOT_DIR

#: A real study subject id must never appear in the published static document.
REAL_SUBJECT_RE = re.compile(r"\bsub-0(?:3[3-9]|[4-7][0-9]|8[0-2])\b")


def _evidence(page, name: str) -> Path:
    """Write a review screenshot. A capture error must fail the test loudly."""

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    target = EVIDENCE_DIR / f"guide-evidence-{name}.png"
    page.screenshot(path=str(target), full_page=False)
    if not target.is_file():
        raise RuntimeError(f"evidence screenshot was not written: {target}")
    if target.stat().st_size <= 0:
        raise RuntimeError(f"evidence screenshot is empty: {target}")
    return target


def _sign_in(page, url: str) -> None:
    """Authenticate against the synthetic server at *url* (no navigation)."""

    page.goto(url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1_500)


def _open_ingest_page(page, option: str) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=option).click()
    page.wait_for_timeout(1_500)


def _open_launcher(page, base_url: str) -> None:
    """Sign in and land on the authenticated Ingest Guide launcher."""

    _sign_in(page, base_url)
    _open_ingest_page(page, "Ingest Guide")
    page.get_by_role("link", name="Open guide in new tab").wait_for(timeout=30_000)


def _open_guide_tab(page):
    """Click the launcher control and return the standalone guide tab."""

    with page.expect_popup(timeout=30_000) as popup_info:
        page.get_by_role("link", name="Open guide in new tab").click()
    guide = popup_info.value
    guide.wait_for_load_state("domcontentloaded")
    guide.locator(f"#{TASK_INDEX_ID}").wait_for(timeout=30_000)
    return guide


def _top_of(page, element_id: str) -> float:
    return page.evaluate(
        "id => { const el = document.getElementById(id);"
        " return el ? el.getBoundingClientRect().top : NaN; }",
        element_id,
    )


def _jump_to(page, link_href: str, target_id: str) -> None:
    page.locator(f'a[href="#{link_href}"]').first.click()
    page.wait_for_timeout(400)
    top = _top_of(page, target_id)
    assert top == top, f"{target_id} is not in the document"
    assert -5 <= top <= 120, f"{target_id} is not at the top after navigation ({top})"


def _back_to_index(page) -> None:
    page.locator('p.backlink a[href="#task-index"]').first.click()
    page.wait_for_timeout(400)
    top = _top_of(page, TASK_INDEX_ID)
    assert -5 <= top <= 120, f"back-link did not return to the task index ({top})"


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


def _assert_standalone_document(page) -> None:
    """No iframe, full natural height, no outer Streamlit scrolling frame."""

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
    # The document is taller than the viewport and scrolls naturally; nothing
    # clips it to a fixed component height.
    assert metrics["scrollHeight"] > metrics["innerHeight"], metrics
    assert metrics["bodyScrollHeight"] > metrics["innerHeight"], metrics


def _assert_heading_structure(page) -> None:
    structure = page.evaluate(
        "() => ({"
        " levels: Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6'))"
        "   .map(h => Number(h.tagName.slice(1))),"
        " h1: Array.from(document.querySelectorAll('h1')).map(h => h.textContent),"
        " sectionHeadings: ['task-index', 'task-workflows', 'detailed-reference']"
        "   .map(id => { const s = document.getElementById(id);"
        "     const h = s && s.querySelector('h2');"
        "     return [id, h ? h.textContent : null]; }),"
        " ids: Array.from(document.querySelectorAll('[id]')).map(e => e.id),"
        " navTargets: Array.from(document.querySelectorAll('nav.guide-nav a'))"
        "   .map(a => a.getAttribute('href'))"
        "})"
    )
    assert structure["levels"].count(1) == 1, structure["levels"]
    assert structure["h1"] == ["DICOM ingest guide"], structure["h1"]
    assert structure["sectionHeadings"] == [
        ["task-index", "What do you need to do?"],
        ["task-workflows", "Task workflows"],
        ["detailed-reference", "Detailed reference"],
    ], structure["sectionHeadings"]
    ids = structure["ids"]
    assert len(set(ids)) == len(ids), "duplicate ids in the rendered guide"
    assert "#task-index" in structure["navTargets"], structure["navTargets"]
    assert f"#{QUICK_ISSUE_ID}" in structure["navTargets"], structure["navTargets"]


def _assert_synthetic_only(page) -> None:
    body = page.evaluate("() => document.body.innerText")
    assert REAL_SUBJECT_RE.search(body) is None, "a real subject id is rendered"
    for needle in ("token=", "upload_token", "bearer ", "api_key"):
        assert needle not in body.lower(), needle


# ---------------------------------------------------------------------------
# Launcher deep link
# ---------------------------------------------------------------------------


def test_ingest_guide_direct_deep_link_opens_the_launcher(page, ingest_dashboard_server):
    """``?ingest_page=Ingest%20Guide`` must open the launcher after sign-in."""

    base_url = ingest_dashboard_server
    _sign_in(page, f"{base_url}/?ingest_page=Ingest%20Guide")

    # No sidebar interaction: the deep link alone must select the page.
    link = page.get_by_role("link", name="Open guide in new tab")
    link.wait_for(timeout=30_000)
    href = link.get_attribute("href")
    assert href is not None and href.endswith(STATIC_PATH), href
    assert href.startswith(base_url), href
    assert "ingest_page=Ingest" in page.url, page.url
    _evidence(page, "launcher-deep-link")


# ---------------------------------------------------------------------------
# Standalone guide
# ---------------------------------------------------------------------------


def test_standalone_guide_opens_in_a_new_tab_and_navigates(page, ingest_dashboard_server):
    base_url = ingest_dashboard_server
    _open_launcher(page, base_url)
    guide = _open_guide_tab(page)

    assert guide.url.startswith(base_url), guide.url
    assert guide.url.endswith(STATIC_PATH), guide.url

    _assert_standalone_document(guide)
    _assert_heading_structure(guide)
    _assert_synthetic_only(guide)
    _assert_images_and_overflow(guide)

    # --- landing view -----------------------------------------------------
    assert guide.evaluate("() => window.scrollY") == 0
    index_top = _top_of(guide, TASK_INDEX_ID)
    workflows_top = _top_of(guide, TASK_SECTION_ID)
    detail_top = _top_of(guide, DETAIL_ID)
    assert 0 <= index_top < workflows_top < detail_top
    assert guide.locator("#task-index table tbody tr").count() == 12
    assert guide.locator("nav.task-index-nav ol li").count() == 12
    _evidence(guide, "standalone-light-landing")

    # --- required navigations (task namespace) ----------------------------
    _jump_to(guide, SES02_ID, SES02_ID)
    _evidence(guide, "standalone-task-workflow-ses02")
    _back_to_index(guide)

    _jump_to(guide, PENDING_WRONG_ID, PENDING_WRONG_ID)
    _back_to_index(guide)

    _jump_to(guide, BULK_ID, BULK_ID)
    _back_to_index(guide)

    # --- cross-document link lands in the reference namespace -------------
    assert guide.locator(f'a[href="#{REF_PRIVACY_ID}"]').count() > 0
    assert guide.evaluate("id => document.getElementById(id) !== null", REF_PRIVACY_ID)
    _jump_to(guide, REF_ABOUT_SHOTS_ID, REF_ABOUT_SHOTS_ID)
    _back_to_index(guide)

    # --- detailed reference and its own same-document links ---------------
    guide.locator('nav.guide-nav a[href="#detailed-reference"]').click()
    guide.wait_for_timeout(400)
    assert -5 <= _top_of(guide, DETAIL_ID) <= 120
    assert -5 <= _top_of(guide, DETAIL_SECTION_HEADING_ID) <= 200
    _evidence(guide, "standalone-detailed-reference")

    guide.locator(f'nav.guide-nav a[href="#{QUICK_ISSUE_ID}"]').click()
    guide.wait_for_timeout(400)
    assert -5 <= _top_of(guide, QUICK_ISSUE_ID) <= 120

    _jump_to(guide, REF_NORMAL_PATH_ID, REF_NORMAL_PATH_ID)
    _back_to_index(guide)

    # --- the launcher tab is untouched ------------------------------------
    assert page.url.startswith(base_url), page.url
    assert page.get_by_role("link", name="Open guide in new tab").count() == 1


def test_floating_task_index_stays_visible_while_scrolling(
    page, ingest_dashboard_server
):
    base_url = ingest_dashboard_server
    _open_launcher(page, base_url)
    guide = _open_guide_tab(page)

    # Deep into the document, far past the in-flow task index.
    guide.evaluate(
        "id => document.getElementById(id).scrollIntoView({block: 'start'})",
        BULK_ID,
    )
    guide.wait_for_timeout(500)
    assert guide.evaluate("() => window.scrollY") > 2000

    nav = guide.locator("nav.task-index-nav")
    assert nav.is_visible(), "the floating task index is not visible after scrolling"
    box = nav.bounding_box()
    assert box is not None
    assert box["y"] >= 0, box
    assert box["y"] + box["height"] > 0, box
    assert box["width"] <= 320, box
    assert box["width"] >= 200, box

    # It is a layout column, so it must not cover the content column.
    content = guide.locator("div.guide-content").bounding_box()
    assert content is not None
    assert box["x"] + box["width"] <= content["x"] + 1, (box, content)

    # Keyboard reachable.
    first_link = guide.locator("nav.task-index-nav ol li a").first
    first_link.focus()
    assert guide.evaluate(
        "() => document.activeElement.tagName.toLowerCase() === 'a'"
    )
    _evidence(guide, "floating-index-after-scroll")


def test_theme_control_works_and_survives_a_reload(page, ingest_dashboard_server):
    base_url = ingest_dashboard_server
    _open_launcher(page, base_url)
    guide = _open_guide_tab(page)

    def state():
        return guide.evaluate(
            "() => ({"
            " attr: document.documentElement.getAttribute('data-theme'),"
            " bg: getComputedStyle(document.body).backgroundColor,"
            " fg: getComputedStyle(document.body).color,"
            " pressed: Array.from("
            "   document.querySelectorAll('[data-theme-option]'))"
            "   .map(b => [b.getAttribute('data-theme-option'),"
            "              b.getAttribute('aria-pressed')])"
            "})"
        )

    initial = state()
    assert initial["attr"] is None, initial
    assert initial["pressed"] == [
        ["light", "false"],
        ["dark", "false"],
        ["system", "true"],
    ], initial

    guide.locator('[data-theme-option="dark"]').click()
    guide.wait_for_timeout(300)
    dark = state()
    assert dark["attr"] == "dark", dark
    assert dark["pressed"] == [
        ["light", "false"],
        ["dark", "true"],
        ["system", "false"],
    ], dark
    assert dark["bg"] != initial["bg"], (dark, initial)
    # Sensible contrast: dark background, light text.
    assert dark["bg"] == "rgb(13, 17, 23)", dark
    assert dark["fg"] == "rgb(230, 237, 243)", dark
    _evidence(guide, "standalone-dark-landing")

    guide.locator('[data-theme-option="light"]').click()
    guide.wait_for_timeout(300)
    light = state()
    assert light["attr"] == "light", light
    assert light["bg"] == "rgb(255, 255, 255)", light
    assert light["fg"] == "rgb(31, 35, 40)", light

    guide.locator('[data-theme-option="system"]').click()
    guide.wait_for_timeout(300)
    system = state()
    assert system["attr"] is None, system
    assert system["pressed"] == [
        ["light", "false"],
        ["dark", "false"],
        ["system", "true"],
    ], system

    # Preference persists across a reload.
    guide.locator('[data-theme-option="dark"]').click()
    guide.wait_for_timeout(300)
    guide.reload(wait_until="domcontentloaded")
    guide.locator(f"#{TASK_INDEX_ID}").wait_for(timeout=30_000)
    reloaded = state()
    assert reloaded["attr"] == "dark", reloaded
    assert reloaded["pressed"] == [
        ["light", "false"],
        ["dark", "true"],
        ["system", "false"],
    ], reloaded


def test_static_guide_is_readable_without_authentication(
    page, ingest_dashboard_server
):
    """The static route is not an authenticated page and must stay synthetic."""

    base_url = ingest_dashboard_server
    browser = page.context.browser
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    try:
        anonymous = context.new_page()
        anonymous.goto(base_url + STATIC_PATH, wait_until="domcontentloaded")
        anonymous.locator(f"#{TASK_INDEX_ID}").wait_for(timeout=30_000)

        # No sign-in happened, and no app chrome is present.
        assert anonymous.get_by_role("button", name="Sign in").count() == 0
        assert anonymous.locator('[data-testid="stSidebar"]').count() == 0
        _assert_standalone_document(anonymous)
        _assert_synthetic_only(anonymous)
        _assert_images_and_overflow(anonymous)
    finally:
        context.close()


# ---------------------------------------------------------------------------
# Browser Back
# ---------------------------------------------------------------------------


def test_ingest_guide_browser_back_returns_to_the_launcher(
    page, ingest_dashboard_server
):
    """Dashboard -> Ingest Guide -> Dashboard, then Back must stay in the app."""

    base_url = ingest_dashboard_server
    _sign_in(page, base_url)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(1_000)
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)

    _open_ingest_page(page, "Ingest Guide")
    page.get_by_role("link", name="Open guide in new tab").wait_for(timeout=30_000)
    assert "ingest_page=Ingest" in page.url, page.url

    _open_ingest_page(page, "Dashboard")
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    assert "ingest_page=Dashboard" in page.url, page.url

    page.go_back(wait_until="domcontentloaded")
    # Still the same synthetic app: Back must not leave the application.
    assert page.url.startswith(base_url), page.url
    assert "ingest_page=Ingest" in page.url, page.url
    page.get_by_role("link", name="Open guide in new tab").wait_for(timeout=30_000)
    _evidence(page, "launcher-after-browser-back")


# ---------------------------------------------------------------------------
# Defaults and fallbacks
# ---------------------------------------------------------------------------


def _assert_dashboard(page) -> None:
    page.locator('[data-testid="stSidebar"]').get_by_text(
        "Data Ingest", exact=False
    ).click()
    page.wait_for_timeout(1_000)
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)


def test_ingest_guide_default_page_is_the_dashboard(page, ingest_dashboard_server):
    """No ``ingest_page`` query parameter must land on the Dashboard."""

    _sign_in(page, ingest_dashboard_server)
    _assert_dashboard(page)
    _evidence(page, "dashboard-default")


def test_ingest_guide_invalid_page_falls_back_to_the_dashboard(
    page, ingest_dashboard_server
):
    """An unknown ``ingest_page`` value must fall back to the Dashboard."""

    base_url = ingest_dashboard_server
    _sign_in(page, f"{base_url}/?ingest_page=No%20Such%20Page")
    _assert_dashboard(page)
    _evidence(page, "invalid-page-fallback")
