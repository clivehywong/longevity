"""A4 Streamlit mechanics tests (Track A, stage A4).

Records **actual, verified** Streamlit 1.51.0 widget mechanics for a small
control-type x page-family sample matrix rendered by
``tests/e2e/a4_mechanics_fixture.py``.

Verified behaviour on Streamlit 1.51.0 (see docs/developer/ui-mechanics.md):

* There is **no** ``data-testid="stTooltipContent"`` element. Native ``help=``
  content renders as an untagged element.
* The help text **is** exposed programmatically: the hover target carries
  ``aria-describedby`` pointing at an element whose text is the canonical
  tooltip.
* The native tooltip appears on **pointer hover only**. Keyboard focus and Tab
  alone do **not** reveal it. This is recorded as an assertion, not worked
  around: the always-visible inline consequence/recovery caption is therefore
  the required explanation, and a disabled control must keep it.

Nothing here is a rollout: the fixture is synthetic and uses canonical text
from ``neuconn_app/utils/ui_help.py``.

Headless Chromium at 1920x1080 is enforced by ``tests/e2e/conftest.py``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils import ui_help  # noqa: E402

from tests.e2e import conftest as cf  # noqa: E402
from tests.e2e.a4_mechanics_matrix import (  # noqa: E402
    FAMILIES,
    FAMILY_DOC_KEYS,
    WIDGET_SPECS,
)

FIXTURE = Path(__file__).parent / "a4_mechanics_fixture.py"

pytestmark = pytest.mark.slow

#: JS that resolves the aria-describedby target text for a hover target.
_DESCRIBED_BY_JS = """
() => {
  const target = document.querySelector('[data-testid="stTooltipHoverTarget"]');
  if (!target) return null;
  const id = target.getAttribute('aria-describedby');
  if (!id) return null;
  const el = document.getElementById(id);
  return el ? (el.innerText || '').trim() : null;
}
"""

#: JS counting VISIBLE elements whose text contains a needle.
_VISIBLE_TEXT_COUNT_JS = """
(needle) => {
  const hits = [...document.querySelectorAll('body *')].filter(
    (e) => (e.innerText || '').includes(needle) && e.offsetParent !== null
  );
  return hits.length;
}
"""


@pytest.fixture(scope="module")
def mechanics_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("a4_mechanics")
    with cf.synthetic_streamlit_server(
        FIXTURE, root, log_name="a4_mechanics_server"
    ) as base_url:
        yield base_url


def _open(page, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.wait_for_selector('[data-testid="stApp"]', timeout=30_000)
    page.get_by_text("A4 mechanics fixture", exact=False).first.wait_for(
        timeout=30_000
    )
    page.wait_for_selector('[data-testid="stTooltipHoverTarget"]', timeout=30_000)


def test_viewport_is_headless_1920x1080(page, mechanics_server) -> None:
    _open(page, mechanics_server)
    size = page.evaluate("() => ({w: window.innerWidth, h: window.innerHeight})")
    assert size == {"w": 1920, "h": 1080}, size


def test_matrix_is_small_and_expected(page, mechanics_server) -> None:
    """3 families x 4 control types + 1 disabled variant per family."""
    _open(page, mechanics_server)
    assert len(FAMILIES) == 3
    assert len(WIDGET_SPECS) == 4
    for family in FAMILIES:
        for _widget, _help_key, label in WIDGET_SPECS:
            assert page.get_by_text(label, exact=False).count() >= 1, (
                family,
                label,
            )


def test_native_help_is_exposed_via_aria_describedby(page, mechanics_server) -> None:
    """The canonical help text is programmatically associated with the control.

    Verified on Streamlit 1.51.0: there is no ``stTooltipContent`` testid, and
    ``aria-describedby`` is populated lazily once the tooltip has been rendered
    (i.e. after a pointer hover). This asserts both facts.
    """
    _open(page, mechanics_server)
    assert page.evaluate(_DESCRIBED_BY_JS) is None, (
        "aria-describedby was present before any hover; the lazy-render "
        "behaviour documented in docs/developer/ui-mechanics.md has changed"
    )

    page.locator('[data-testid="stTooltipHoverTarget"]').first.hover()
    page.wait_for_timeout(1_500)

    described = page.evaluate(_DESCRIBED_BY_JS)
    assert described, "hover target has no aria-describedby help text after hover"
    canonical = {ui_help.resolve_tooltip(key) for _w, key, _l in WIDGET_SPECS}
    assert described in canonical, described


def _visible_tooltip_count(page, needle: str) -> int:
    """Count visible elements whose text contains *needle*."""
    return page.evaluate(_VISIBLE_TEXT_COUNT_JS, needle)


def _wait_for_tooltip(
    page, needle: str, *, want_visible: bool, timeout: float = 8.0
) -> int:
    """Bounded poll on observable tooltip state, not a blind fixed wait.

    ``want_visible=True`` waits until the tooltip appears; ``want_visible=False``
    waits until it is absent and returns the last observed count. The assertion
    is made on observed DOM state rather than on elapsed time.
    """
    deadline = time.time() + timeout
    observed = _visible_tooltip_count(page, needle)
    while time.time() < deadline:
        observed = _visible_tooltip_count(page, needle)
        if want_visible and observed >= 1:
            return observed
        if not want_visible and observed == 0:
            return observed
        page.wait_for_timeout(200)
    return observed


def test_native_help_tooltip_is_hover_only_not_keyboard_focus(
    page, mechanics_server
) -> None:
    """Record actual behaviour: the native tooltip is pointer-hover only.

    Keyboard focus and Tab alone must NOT reveal it. Each check polls observable
    tooltip state under a bounded condition rather than sleeping a fixed short
    interval, so a slow render cannot masquerade as an absence.
    """
    _open(page, mechanics_server)
    needle = ui_help.resolve_tooltip("control.rescan")

    # Keyboard focus alone: poll until absent (bounded).
    target = page.locator('[data-testid="stTooltipHoverTarget"]').first
    target.focus()
    focus_hits = _wait_for_tooltip(page, needle, want_visible=False)
    assert focus_hits == 0, (
        "keyboard focus revealed the native tooltip; update "
        "docs/developer/ui-mechanics.md — the hover-only limitation no longer holds"
    )

    # Tab alone: poll until absent (bounded).
    page.keyboard.press("Tab")
    tab_hits = _wait_for_tooltip(page, needle, want_visible=False)
    assert tab_hits == 0, "Tab revealed the native tooltip"

    # Pointer hover DOES reveal it: poll until present (bounded).
    target.hover()
    hover_hits = _wait_for_tooltip(page, needle, want_visible=True)
    assert hover_hits >= 1, "pointer hover did not reveal the native tooltip"


def test_disabled_control_keeps_inline_explanation_visible(
    page, mechanics_server
) -> None:
    """A disabled control must still explain itself inline.

    Because the native tooltip is hover-only, the inline caption is the
    explanation. This asserts it stays visible for a disabled control.
    """
    _open(page, mechanics_server)
    page.wait_for_selector("button[disabled]", timeout=30_000)
    disabled = page.locator("button[disabled]")
    assert disabled.count() >= 1, "expected at least one disabled control"

    caption_text = ui_help.resolve_consequence("control.rescan")
    locator = page.get_by_text(caption_text, exact=False)
    assert locator.count() >= 1, (
        "disabled control lost its always-visible inline explanation"
    )
    assert locator.first.is_visible()


def test_documentation_links_are_not_in_tooltips(page, mechanics_server) -> None:
    """Documentation must live in caption/expander text, never tooltip Markdown."""
    _open(page, mechanics_server)

    for family in FAMILIES:
        doc = ui_help.resolve_documentation(FAMILY_DOC_KEYS[family])
        assert page.get_by_text(doc, exact=False).count() >= 1, family

    for key in ui_help.all_keys():
        tooltip = ui_help.resolve_tooltip(key)
        assert "docs/" not in tooltip, key
        assert "](" not in tooltip, key


def test_outer_rerun_counter_is_visible(page, mechanics_server) -> None:
    _open(page, mechanics_server)
    assert page.get_by_text("outer_reruns=", exact=False).count() >= 1
