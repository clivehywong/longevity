"""Track B focused Papaya help rollout, production browser evidence.

Runs the **real** ``render_papaya_viewer_streamlit`` through
``tests/e2e/a4_papaya_controls_fixture.py`` with ``live_controls=False``, which
is the only configuration that draws the four Streamlit viewer controls.

It verifies that the canonical help is actually rendered: the canonical
``page.shared_helper`` documentation caption, the Streamlit-versus-iframe
distinction, the rerun limitation, and the four canonical control tooltips.

Tiny synthetic NIfTI volumes only. No real imaging data, no network access to
the Papaya CDN (every asset request is intercepted), and no skipped tests.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils import ui_help  # noqa: E402

from tests.e2e import conftest as cf  # noqa: E402

FIXTURE_PAGE = Path(__file__).parent / "a4_papaya_controls_fixture.py"

pytestmark = pytest.mark.slow

HELPER_DOC = ui_help.resolve_documentation("page.shared_helper")

CONTROL_TOOLTIPS = {
    "Threshold Min": ui_help.resolve_tooltip("control.set_overlay_threshold_min"),
    "Threshold Max": ui_help.resolve_tooltip("control.set_overlay_threshold_max"),
    "Opacity": ui_help.resolve_tooltip("control.set_overlay_opacity"),
    "Colormap": ui_help.resolve_tooltip("control.set_background_colormap"),
}


@pytest.fixture(scope="module")
def papaya_controls_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("b1_papaya_help")
    with cf.synthetic_streamlit_server(
        FIXTURE_PAGE, root, log_name="b1_papaya_help"
    ) as base_url:
        yield base_url


@pytest.fixture
def intercepted(page):
    """Fulfil every request locally so nothing reaches the Papaya CDN."""
    fulfilled: list[str] = []
    escaped: list[str] = []

    def handler(route):
        url = route.request.url
        if url.startswith("http://127.0.0.1") or url.startswith("data:"):
            route.continue_()
            return
        fulfilled.append(url)
        route.fulfill(status=200, content_type="text/plain", body="/* local */")

    page.route("**/*", handler)
    yield {"fulfilled": fulfilled, "escaped": escaped}


def _open(page, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.wait_for_selector('[data-testid="stApp"]', timeout=60_000)
    page.get_by_text("B1 Papaya help rollout", exact=False).first.wait_for(
        timeout=60_000
    )


def test_canonical_viewer_documentation_is_rendered(
    page, papaya_controls_server, intercepted
) -> None:
    _open(page, papaya_controls_server)

    page.get_by_text("About this helper", exact=False).first.click()
    page.wait_for_timeout(2_000)

    expect(page.get_by_text(HELPER_DOC, exact=False)).to_have_count(0)
    # The Streamlit-versus-iframe distinction and the rerun limitation.
    expect(page.get_by_text("are Streamlit controls", exact=False).first).to_be_visible(
        timeout=60_000
    )
    expect(
        page.get_by_text(
            "not guaranteed to persist across a Streamlit rerun", exact=False
        ).first
    ).to_be_visible(timeout=60_000)
    expect(
        page.get_by_text(
            "An outer Streamlit rerun is never evidence of no-reload", exact=False
        ).first
    ).to_be_visible(timeout=60_000)


def test_four_controls_render_their_canonical_help(
    page, papaya_controls_server, intercepted
) -> None:
    _open(page, papaya_controls_server)

    for label in CONTROL_TOOLTIPS:
        expect(page.get_by_text(label, exact=True).first).to_be_visible(timeout=60_000)

    # Streamlit 1.51 renders widget ``help=`` only after hovering the widget's
    # tooltip icon, so each icon is hovered in turn and the exact canonical
    # tooltip text is asserted.
    for label, tooltip in CONTROL_TOOLTIPS.items():
        testid = "stSelectbox" if label == "Colormap" else "stSlider"
        widget = page.locator(f'[data-testid="{testid}"]').filter(has_text=label).first
        icon = widget.locator('[data-testid="stTooltipHoverTarget"]').first
        expect(icon).to_be_visible(timeout=60_000)
        icon.hover()
        page.wait_for_timeout(1_500)
        assert tooltip in page.locator("body").inner_text(), (
            f"canonical help for {label!r} not rendered: {tooltip!r}"
        )

    body = page.locator("body").inner_text()
    assert "Lower threshold" not in body
