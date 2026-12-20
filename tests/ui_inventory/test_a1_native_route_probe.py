"""A1 native-route probe — zero-native policy (Track A, native-route-privacy).

Proves empirically that after the retirement:

* ``neuconn_app/pages`` no longer exists, so Streamlit v1 auto-discovery has
  nothing to discover;
* the main page is still reachable (positive control);
* all 8 retired slugs are **unreachable** and never render their former content;
* an unknown route is unreachable (negative control).

Writes a machine-readable evidence artifact consumed by
``script/generate_ui_page_inventory.py``.

Composes with the shared lane: uses the pytest-playwright ``browser`` fixture
via ``tests/ui_inventory/conftest.py`` and ``BrowserSession.from_browser``.
Headless Chromium at 1920x1080. Failure screenshots go to the already-gated
``docs/test-results/python-e2e-2026-12-08/images`` path and a capture error is
a distinct, immediate failure.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright", reason="A1 native-route probe needs Playwright")

from tests.ui_inventory import a1_native_probe as probe  # noqa: E402

BASELINE = probe.REPO_ROOT / "docs" / "developer" / "ui-page-inventory.json"

#: Bounded retries per navigation. Retries guard against Chromium crashes and
#: server starvation on a loaded machine; they cannot mask a genuinely
#: reachable retired route because the forbidden-marker assertion is absolute.
ATTEMPTS = 3

UNKNOWN_ROUTE = "A1NoSuchRouteExists"


def _baseline_retired_slugs() -> list[str]:
    document = json.loads(BASELINE.read_text(encoding="utf-8"))
    return sorted(
        module["former_url_path"]
        for module in document["inventory"]["retired_native_page_modules"]
    )


def test_real_pages_and_legacy_pages_directories_are_gone() -> None:
    """Both the auto-discovery dir and the retired-file dir must be absent."""
    assert probe.REAL_APP_ENTRY.is_file()
    assert not probe.REAL_PAGES_DIR.exists(), (
        f"{probe.REAL_PAGES_DIR} must not exist; native auto-discovery would "
        "re-expose unauthenticated routes"
    )
    assert not probe.REAL_LEGACY_PAGES_DIR.exists(), (
        f"{probe.REAL_LEGACY_PAGES_DIR} must not exist; the retired modules "
        "were DELETED in the retired-script cleanup"
    )


def test_retired_slugs_match_the_committed_baseline() -> None:
    assert sorted(probe.RETIRED_SLUGS) == _baseline_retired_slugs()


def test_allocated_port_is_never_a_fixed_app_port() -> None:
    """The shared guard is enforced; literals are not re-declared here."""
    assert probe.FORBIDDEN_PORTS
    for _ in range(25):
        assert probe.allocate_port() not in probe.FORBIDDEN_PORTS


def test_synthetic_app_has_no_pages_directory(tmp_path: Path) -> None:
    markers = probe.build_synthetic_app(tmp_path / "app_root")
    assert sorted(markers) == sorted(probe.RETIRED_SLUGS)
    assert not (tmp_path / "app_root" / "pages").exists()
    assert (
        (tmp_path / "app_root" / ".streamlit" / "config.toml").read_text(
            encoding="utf-8"
        )
        == probe.REAL_STREAMLIT_CONFIG.read_text(encoding="utf-8")
    )


@pytest.mark.slow
def test_screenshot_helper_fails_loudly_and_writes_nonempty(page, tmp_path) -> None:
    """Self-check without polluting the failure-artifact folder."""
    page.set_content("<html><body><h1>A1 screenshot self-check</h1></body></html>")
    target = probe.capture_failure_screenshot(
        page,
        "a1-screenshot-selfcheck",
        directory=tmp_path,
        capture_log=None,  # self-check captures are NOT native evidence
    )
    assert target.parent == tmp_path
    assert target.is_file()
    assert target.stat().st_size > 0
    assert not (probe.SCREENSHOT_DIR / "a1-screenshot-selfcheck.png").exists()


@pytest.mark.slow
def test_forced_screenshot_capture_error_is_a_distinct_failure(page, tmp_path) -> None:
    page.set_content("<html><body><h1>forced error</h1></body></html>")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("forced capture failure")

    page.screenshot = _boom  # type: ignore[method-assign]
    with pytest.raises(probe.ScreenshotCaptureError) as excinfo:
        probe.capture_failure_screenshot(
            page, "a1-forced-error", directory=tmp_path, capture_log=None
        )
    assert "forced capture failure" in str(excinfo.value)


class _FakePage:
    """Ordered-call double for :func:`probe.capture_failure_screenshot`.

    Synthetic only: no browser is launched, so these assertions pin the helper's
    call contract (readiness first, then exactly one screenshot) without
    depending on the compositor.
    """

    def __init__(self, *, evaluate_error: Exception | None = None) -> None:
        self.calls: list[tuple[str, object, object]] = []
        self._evaluate_error = evaluate_error

    def evaluate(self, expression, arg=None):
        self.calls.append(("evaluate", expression, arg))
        if self._evaluate_error is not None:
            raise self._evaluate_error
        return None

    def screenshot(self, path=None, full_page=False):
        self.calls.append(("screenshot", path, full_page))
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"a1" * 32)


def test_paint_readiness_is_awaited_before_the_single_screenshot(
    tmp_path: Path,
) -> None:
    """Readiness is synchronization: awaited first, then one unchanged capture."""
    page = _FakePage()
    capture_log: list[dict[str, object]] = []

    target = probe.capture_failure_screenshot(
        page, "a1-fake-readiness", directory=tmp_path, capture_log=capture_log
    )

    # Exactly one readiness call and exactly one screenshot call, in that order:
    # no retry, no alternate capture path.
    assert [call[0] for call in page.calls] == ["evaluate", "screenshot"]
    expression, frames = page.calls[0][1], page.calls[0][2]
    assert "requestAnimationFrame" in str(expression)
    assert frames == probe.PAINT_READY_FRAMES

    # The screenshot call keeps its shape and its target.
    assert page.calls[1][1] == str(target)
    assert page.calls[1][2] is True

    # Artifact semantics are unchanged: documented name, real non-empty file,
    # one caller-owned log entry, and no pollution of the native evidence dir.
    assert target == tmp_path / "a1-fake-readiness.png"
    assert target.is_file()
    assert target.stat().st_size > 0
    assert capture_log == [
        {"name": "a1-fake-readiness.png", "bytes": target.stat().st_size}
    ]
    assert not (probe.SCREENSHOT_DIR / "a1-fake-readiness.png").exists()


def test_paint_readiness_failure_aborts_before_any_screenshot(tmp_path: Path) -> None:
    """A readiness failure is loud and must never degrade into a screenshot."""
    page = _FakePage(evaluate_error=RuntimeError("no frame committed"))
    capture_log: list[dict[str, object]] = []

    with pytest.raises(probe.ScreenshotCaptureError) as excinfo:
        probe.capture_failure_screenshot(
            page,
            "a1-fake-no-readiness",
            directory=tmp_path,
            capture_log=capture_log,
        )

    assert "no frame committed" in str(excinfo.value)
    # The screenshot was never attempted.
    assert [call[0] for call in page.calls] == ["evaluate"]
    assert capture_log == []
    assert not (tmp_path / "a1-fake-no-readiness.png").exists()


@pytest.mark.slow
def test_no_native_auto_discovery_and_retired_slugs_unreachable(
    browser, tmp_path: Path
) -> None:
    root = tmp_path / "app_root"
    markers = probe.build_synthetic_app(root)
    port = probe.allocate_port()

    results: dict[str, dict[str, object]] = {}
    # Per-run capture log. Only captures appended here become native evidence;
    # the shared result directory is never globbed.
    run_captures: list[dict[str, object]] = []
    probe.write_evidence(
        results={},
        retired_slugs=sorted(markers),
        captures=run_captures,
        status="running",
    )

    with probe.synthetic_server(root, port) as base_url:
        session = probe.BrowserSession.from_browser(browser)
        try:
            def attempt(path: str) -> str:
                context = session.ensure()
                page = context.new_page()
                try:
                    page.goto(base_url + path, wait_until="domcontentloaded")
                    page.wait_for_timeout(2_000)
                    return page.locator("body").inner_text()
                finally:
                    try:
                        page.close()
                    except Exception:  # noqa: BLE001
                        pass

            def visit(path: str, name: str) -> str:
                last: Exception | None = None
                for _ in range(ATTEMPTS):
                    try:
                        return attempt(path)
                    except Exception as exc:  # noqa: BLE001
                        last = exc
                        session.close()
                context = session.ensure()
                page = context.new_page()
                try:
                    probe.capture_failure_screenshot(
                        page, name, capture_log=run_captures
                    )
                finally:
                    page.close()
                results.setdefault("__errors__", []).append(f"{path}: {last}")
                return ""

            main_text = visit("/", "a1-main")
            results["/"] = {
                "reachable": probe.MAIN_MARKER in main_text,
                "retired": False,
                "negative_control": False,
            }

            for slug in sorted(markers):
                body = visit(f"/{slug}", f"a1-retired-{slug}")
                results[f"/{slug}"] = {
                    "reachable": markers[slug] in body,
                    "retired": True,
                    "negative_control": False,
                    "forbidden_marker": markers[slug],
                }

            unknown_body = visit(f"/{UNKNOWN_ROUTE}", "a1-negative")
            # With no pages/ directory Streamlit performs no multipage routing,
            # so any path falls back to the main script. An unknown route is
            # therefore "not a distinct page" when it renders the main page.
            results[f"/{UNKNOWN_ROUTE}"] = {
                "reachable": probe.MAIN_MARKER not in unknown_body,
                "retired": False,
                "negative_control": True,
            }
        finally:
            session.close()

    assert results["/"]["reachable"], "main page must remain reachable"

    reachable_retired = sorted(
        path
        for path, record in results.items()
        if record.get("retired") and record.get("reachable")
    )
    assert not reachable_retired, (
        "RETIRED native routes rendered their former content: "
        f"{reachable_retired}"
    )
    assert not results[f"/{UNKNOWN_ROUTE}"]["reachable"], (
        "unknown route rendered as a real page; the probe cannot distinguish "
        "reachable from unreachable routes"
    )

    # A passing run records no failure captures.
    assert run_captures == [], run_captures
    probe.write_evidence(
        results=results,
        retired_slugs=sorted(markers),
        captures=run_captures,
        status="passed",
    )
