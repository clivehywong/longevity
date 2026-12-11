"""A4 production Papaya live-controls spike (Track A, stage A4).

Exercises the **real** ``render_papaya_viewer_streamlit`` (via
``tests/e2e/a4_papaya_fixture.py``) with ``live_controls=True``.

Evidence design
---------------
* The two pinned jsDelivr URLs are intercepted and fulfilled from the local
  vendored assets, so no live CDN request escapes. Every other non-local
  request is recorded and aborted, and the test asserts the record is empty.
* A DOM/JS sentinel is injected **after** the production viewer initialises. It
  holds a nonce, the viewer and container object identities, and a
  ``drawViewer`` call counter.
* Assertions use request logs, frame-navigation events and object identity --
  not sleeps.

Scope note: only the identity viewer uses live mode in production; see
``tests/test_a4_static.py``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "e2e"))

from utils import papaya_wrapper as pw  # noqa: E402

from tests.e2e import conftest as cf  # noqa: E402

FIXTURE = Path(__file__).parent / "a4_papaya_fixture.py"
LOCAL_JS = Path(__file__).parent / "fixtures" / "papaya.js"
LOCAL_CSS = Path(__file__).parent / "fixtures" / "papaya.css"

PINNED_JS_URL = pw.PAPAYA_JS_URL
PINNED_CSS_URL = pw.PAPAYA_CSS_URL

pytestmark = pytest.mark.slow

#: JS that installs the sentinel. Returns the nonce, or null if the production
#: viewer has not initialised yet.
_SENTINEL_JS = """
() => {
  if (typeof papayaContainers === 'undefined' || !papayaContainers.length) return null;
  const container = papayaContainers[0];
  const viewer = container && container.viewer;
  if (!viewer || !viewer.initialized) return null;
  const sentinel = {
    nonce: 'a4-' + Math.random().toString(36).slice(2),
    viewer: viewer,
    container: container,
    drawCount: 0,
    encoded: null,
  };
  const original = viewer.drawViewer.bind(viewer);
  viewer.drawViewer = function (...args) {
    sentinel.drawCount += 1;
    return original(...args);
  };
  sentinel.encoded = (window.papayaLoadableImages || []).length;
  window.__a4Sentinel = sentinel;
  window.__a4FrameMarker = 'a4-frame';
  return { nonce: sentinel.nonce, encoded: sentinel.encoded };
}
"""

_READ_SENTINEL_JS = """
() => {
  const s = window.__a4Sentinel;
  if (!s) return null;
  return {
    nonce: s.nonce,
    drawCount: s.drawCount,
    sameViewer: s.viewer === papayaContainers[0].viewer,
    sameContainer: s.container === papayaContainers[0],
    frameMarker: window.__a4FrameMarker || null,
    encoded: (window.papayaLoadableImages || []).length,
  };
}
"""


@pytest.fixture(scope="module")
def papaya_spike_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("a4_papaya_spike")
    with cf.synthetic_streamlit_server(
        FIXTURE, root, log_name="a4_papaya_spike_server"
    ) as base_url:
        yield base_url


@pytest.fixture
def intercepted(page):
    """Fulfil the two pinned URLs locally; record and abort everything else."""
    fulfilled: list[str] = []
    escaped: list[str] = []
    navigations: list[str] = []

    page.on("framenavigated", lambda frame: navigations.append(frame.url))

    def handler(route, request):
        url = request.url
        if url == PINNED_JS_URL:
            fulfilled.append(url)
            route.fulfill(
                status=200,
                content_type="application/javascript",
                body=LOCAL_JS.read_bytes(),
            )
            return
        if url == PINNED_CSS_URL:
            fulfilled.append(url)
            route.fulfill(
                status=200,
                content_type="text/css",
                body=LOCAL_CSS.read_bytes(),
            )
            return
        if url.startswith("http://127.0.0.1") or url.startswith("data:") or url.startswith("about:"):
            route.continue_()
            return
        escaped.append(url)
        route.abort()

    page.route("**/*", handler)
    return {"fulfilled": fulfilled, "escaped": escaped, "navigations": navigations}


def _component_frame(page):
    page.wait_for_selector("iframe", timeout=60_000)
    for frame in page.frames:
        if frame.url == "about:srcdoc":
            return frame
    raise AssertionError("no about:srcdoc component iframe found")


def _open_and_wait(page, base_url: str):
    page.goto(base_url, wait_until="domcontentloaded")
    page.wait_for_selector('[data-testid="stApp"]', timeout=30_000)
    page.get_by_text("A4 Papaya live-controls spike", exact=False).first.wait_for(
        timeout=30_000
    )
    frame = _component_frame(page)
    # Wait for the production viewer to initialise, then install the sentinel.
    for _ in range(60):
        if frame.evaluate("() => !!(window.papayaContainers && window.papayaContainers.length && papayaContainers[0].viewer && papayaContainers[0].viewer.initialized)"):
            break
        page.wait_for_timeout(500)
    else:  # pragma: no cover - failure path
        raise AssertionError("production Papaya viewer never initialised")
    installed = frame.evaluate(_SENTINEL_JS)
    assert installed, "sentinel could not be installed after initialisation"
    return frame, installed


def test_pinned_urls_are_intercepted_and_nothing_escapes(
    page, papaya_spike_server, intercepted
) -> None:
    _open_and_wait(page, papaya_spike_server)

    assert sorted(set(intercepted["fulfilled"])) == sorted(
        {PINNED_JS_URL, PINNED_CSS_URL}
    ), intercepted["fulfilled"]
    assert intercepted["escaped"] == [], (
        f"unexpected network requests escaped: {intercepted['escaped']}"
    )


def test_local_assets_match_the_pinned_build(page, papaya_spike_server, intercepted) -> None:
    import hashlib

    assert LOCAL_JS.read_bytes().startswith(b'var PAPAYA_BUILD_NUM="1455"')
    assert (
        hashlib.sha256(LOCAL_JS.read_bytes()).hexdigest()
        == "d675557ad9d9ce47d3d11a60c6e6f12cab2809c7be881d5b0fa1b549bc10b692"
    )
    assert (
        hashlib.sha256(LOCAL_CSS.read_bytes()).hexdigest()
        == "71517f2cb9a3f55c2c7220b9b68aec6baf5255f15422b994bff0a569b6c2c704"
    )


def test_live_controls_redraw_in_place_without_reload(
    page, papaya_spike_server, intercepted
) -> None:
    frame, installed = _open_and_wait(page, papaya_spike_server)
    before = frame.evaluate(_READ_SENTINEL_JS)
    assert before["nonce"] == installed["nonce"]
    assert before["frameMarker"] == "a4-frame"

    outer_before = page.get_by_text("outer_reruns=", exact=False).first.inner_text()
    navigations_before = len(intercepted["navigations"])

    # 1. range control
    frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_background_max');
            el.value = String(Number(el.max) * 0.5);
            el.dispatchEvent(new Event('input', {bubbles: true}));
        }"""
    )
    # 2. colormap control
    frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_background_lut');
            el.selectedIndex = 1;
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }"""
    )
    # 3. show-overlay toggle
    frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_overlay_visible');
            el.checked = false;
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }"""
    )

    after = frame.evaluate(_READ_SENTINEL_JS)

    # Value change took effect and a redraw happened.
    assert after["drawCount"] > before["drawCount"], (before, after)

    # Nonce and object identity persist.
    assert after["nonce"] == before["nonce"]
    assert after["sameViewer"] is True
    assert after["sameContainer"] is True

    # The iframe did not reload: the frame marker survives and no new
    # navigation was observed for the component frame.
    assert after["frameMarker"] == "a4-frame"
    assert len(intercepted["navigations"]) == navigations_before, (
        intercepted["navigations"][navigations_before:]
    )

    # Encoded image data was not reloaded.
    assert after["encoded"] == before["encoded"]

    # No outer Streamlit rerun.
    outer_after = page.get_by_text("outer_reruns=", exact=False).first.inner_text()
    assert outer_after == outer_before, (outer_before, outer_after)

    # Still no escaping network traffic.
    assert intercepted["escaped"] == []


def test_overlay_toggle_changes_overlay_visibility(
    page, papaya_spike_server, intercepted
) -> None:
    frame, _installed = _open_and_wait(page, papaya_spike_server)
    hidden = frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_overlay_visible');
            el.checked = false;
            el.dispatchEvent(new Event('change', {bubbles: true}));
            const v = papayaContainers[0].viewer;
            return v.screenVolumes[1] ? v.screenVolumes[1].hidden : null;
        }"""
    )
    assert hidden is True

    shown = frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_overlay_visible');
            el.checked = true;
            el.dispatchEvent(new Event('change', {bubbles: true}));
            const v = papayaContainers[0].viewer;
            return v.screenVolumes[1] ? v.screenVolumes[1].hidden : null;
        }"""
    )
    assert shown is False


@pytest.mark.slow
def test_outer_rerun_is_not_evidence_of_no_reload(
    page, papaya_spike_server, intercepted
) -> None:
    """An outer Streamlit rerun must never be read as no-reload evidence.

    Verified on Streamlit 1.51.0: an outer rerun increments the outer script
    counter, but whether the ``st.components.v1.html`` iframe is rebuilt (and
    therefore whether iframe-local control values and the injected sentinel
    survive) is NOT deterministic. A standalone probe observed a rebuild
    (marker gone, control value reset to its default); this test observes the
    sentinel surviving when the component HTML is unchanged.

    The invariant asserted here is therefore only what is actually true: an
    outer rerun happens, and it is not valid evidence either way. The
    no-reload proof comes exclusively from
    ``test_live_controls_redraw_in_place_without_reload``.
    """
    frame, installed = _open_and_wait(page, papaya_spike_server)

    frame.evaluate(
        """() => {
            const el = document.getElementById('a4spike_background_max');
            el.value = String(Number(el.max) * 0.25);
            el.dispatchEvent(new Event('input', {bubbles: true}));
        }"""
    )
    assert frame.evaluate(_READ_SENTINEL_JS)["nonce"] == installed["nonce"]

    outer_before = page.get_by_text("outer_reruns=", exact=False).first.inner_text()

    page.get_by_role("button", name="Force outer rerun").click()
    page.wait_for_function(
        "() => document.body.innerText.includes('forced_reruns=1')",
        timeout=30_000,
    )
    outer_after = page.get_by_text("outer_reruns=", exact=False).first.inner_text()
    assert outer_after != outer_before, (
        "an outer Streamlit rerun must increment the outer script counter"
    )

    srcdoc = [
        f for f in page.frames if f.url == "about:srcdoc" and not f.is_detached()
    ]
    assert srcdoc, "component iframe disappeared after the outer rerun"
    rebuilt = srcdoc[0]

    sentinel_survived = (
        rebuilt.evaluate("() => window.__a4Sentinel || null") is not None
    )
    value_after = rebuilt.evaluate(
        "() => document.getElementById('a4spike_background_max').value"
    )

    # Observed, not asserted: rebuild behaviour is non-deterministic. Iframe
    # local state is never guaranteed to persist, so it can never be used as
    # no-reload evidence.
    assert isinstance(sentinel_survived, bool)
    assert value_after is not None
