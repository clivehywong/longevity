"""A1-scoped probe helpers for Streamlit v1 ``pages/`` route reachability.

Scope: **Track A stage A1 only.**  This module exists so the A1 native-route
question can be answered empirically without touching the legacy E2E suite
(``tests/e2e/conftest.py`` and ``tests/e2e/test_ingest_e2e.py`` are left
untouched) and without ever contacting the real NeuConn app.

Safety properties
-----------------
* The app under test is **synthetic**: a throwaway directory containing a
  minimal ``app.py`` plus a ``pages/`` directory that reuses the *exact
  filenames* of ``neuconn_app/pages/`` (so Streamlit's URL-slug derivation is
  identical) but with trivial bodies.
* ``HOME``, ``XDG_CONFIG_HOME``, ``XDG_CACHE_HOME`` and ``XDG_DATA_HOME`` are
  redirected into the temporary root, so no real Streamlit config, credentials
  or project data can be read or written.
* The port is **dynamically allocated** and is asserted never to be 8500 or
  8501.
* No real credentials, BIDS data, derivatives or HPC config are involved.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_APP_DIR = REPO_ROOT / "neuconn_app"
REAL_PAGES_DIR = REAL_APP_DIR / "pages"
REAL_LEGACY_PAGES_DIR = REAL_APP_DIR / "legacy_pages"
REAL_APP_ENTRY = REAL_APP_DIR / "app.py"
REAL_STREAMLIT_CONFIG = REAL_APP_DIR / ".streamlit" / "config.toml"

#: The 8 slugs retired by the Track A native-route-privacy decision. They must
#: now be UNREACHABLE.
RETIRED_SLUGS: tuple[str, ...] = (
    "General_QC",
    "fMRI",
    "Connectivity",
    "dMRI",
    "Comparison",
    "matrix_demo",
    "Pipeline_Builder",
    "Group_Statistics",
)

#: Markers that must never appear when a retired slug is requested.
RETIRED_MARKERS: dict[str, str] = {
    "matrix_demo": "Correlation Matrix Visualization Demo",
    "Group_Statistics": "Group-Level Statistics Explorer",
    "General_QC": "General Quality Control",
    "fMRI": "fMRI Analysis Pipeline",
    "Connectivity": "fMRI Connectivity Analysis",
    "dMRI": "dMRI Analysis Pipeline",
    "Comparison": "Analysis Comparison Tool",
    "Pipeline_Builder": "Pipeline Builder",
}

#: The already-gated Track A artifact root. A1 failure screenshots must live in
#: the same scan/upload path as the rest of the lane.
DEFAULT_RESULT_DIR = (
    REPO_ROOT / "docs" / "test-results" / "python-e2e-2026-12-08"
)


def result_dir() -> Path:
    """Resolve the result directory.

    Overridable with ``NEUCONN_E2E_RESULT_DIR`` so a run can be redirected
    without code changes, while the default keeps the documented
    ``docs/test-results/{type}-{date}/`` shape and CI compatibility. The Track A
    root is fixed on purpose: a timestamp-derived path would make the artifact
    gate and the upload step non-deterministic.
    """
    override = os.environ.get("NEUCONN_E2E_RESULT_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_RESULT_DIR


SCREENSHOT_DIR = result_dir() / "images"
FORBIDDEN_PORTS = frozenset({8500, 8501})

MAIN_MARKER = "A1PROBE::MAIN"
PAGE_MARKER_PREFIX = "A1PROBE::PAGE::"

VIEWPORT = {"width": 1920, "height": 1080}

SYNTHETIC_APP_PY = '''\
"""Synthetic A1 probe entrypoint.

Mirrors only the *structural* properties of neuconn_app/app.py that can affect
Streamlit v1 ``pages/`` discovery and routing:

* a single-file entrypoint with a sibling ``pages/`` directory,
* a module-level ``st.set_page_config(...)`` call,
* custom sidebar navigation via ``st.sidebar.radio``,
* ``main()`` guarded by ``if __name__ == "__main__"``.

It contains no NeuConn logic, no auth, no config loading and no data access.
"""

import streamlit as st

st.set_page_config(
    page_title="A1 native route probe",
    layout="wide",
    initial_sidebar_state="expanded",
)

MARKER = "A1PROBE::MAIN"


def main():
    category = st.sidebar.radio(
        "Select Category:",
        ["Alpha", "Beta"],
        key="main_category",
    )
    st.markdown(MARKER)
    st.write(f"category={category}")


if __name__ == "__main__":
    main()
'''


def synthetic_page_body(url_path: str) -> str:
    return (
        '"""Synthetic A1 probe page body (no NeuConn logic)."""\n'
        "\n"
        "import streamlit as st\n"
        "\n"
        f'st.markdown("{PAGE_MARKER_PREFIX}{url_path}")\n'
    )


def allocate_port() -> int:
    """Return a free ephemeral port that is never 8500 or 8501."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    if port in FORBIDDEN_PORTS:
        raise RuntimeError(
            f"allocated port {port} is forbidden for A1 probing (8500/8501)"
        )
    return port


def native_page_filenames() -> list[str]:
    """The real ``neuconn_app/pages`` filenames, in Streamlit's sort order."""
    from streamlit.source_util import page_sort_key

    files = sorted(
        [
            path
            for path in REAL_PAGES_DIR.glob("*.py")
            if path.name.endswith(".py")
            and not path.name.startswith(".")
            and path.name != "__init__.py"
        ],
        key=page_sort_key,
    )
    return [path.name for path in files]


def slug_for_filename(name: str) -> tuple[str, str]:
    """Return ``(icon, url_path)`` using Streamlit's own derivation."""
    from streamlit.source_util import page_icon_and_name

    return page_icon_and_name(Path(name))


def build_synthetic_app(root: Path) -> dict[str, str]:
    """Materialise a synthetic app with NO ``pages/`` directory.

    This mirrors the post-retirement layout: Streamlit v1 auto-discovery has
    nothing to discover, so every retired slug must be unreachable. Returns
    ``{retired_slug: forbidden_marker}``.
    """
    (root / ".streamlit").mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text(SYNTHETIC_APP_PY, encoding="utf-8")

    # Mirror the real script-level Streamlit config verbatim.
    if not REAL_STREAMLIT_CONFIG.is_file():
        raise RuntimeError(f"missing real Streamlit config: {REAL_STREAMLIT_CONFIG}")
    shutil.copyfile(REAL_STREAMLIT_CONFIG, root / ".streamlit" / "config.toml")

    # The retired modules are NOT placed in a pages/ directory: that is the
    # whole point of the retirement.
    if (root / "pages").exists():
        raise RuntimeError("synthetic app must not contain a pages/ directory")

    return dict(RETIRED_MARKERS)


def probe_env(root: Path) -> dict[str, str]:
    """A minimal, isolated environment for the synthetic server."""
    home = root / "home"
    for sub in (home, home / ".config", home / ".cache", home / ".local" / "share"):
        sub.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
        "STREAMLIT_SERVER_HEADLESS": "true",
        "STREAMLIT_SERVER_FILE_WATCHER_TYPE": "none",
        "STREAMLIT_GLOBAL_DEVELOPMENT_MODE": "false",
    }


def wait_for_health(base_url: str, timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/_stcore/health", timeout=3) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


@contextlib.contextmanager
def synthetic_server(root: Path, port: int) -> Iterator[str]:
    """Start the synthetic Streamlit server; yield its base URL."""
    env = probe_env(root)
    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            str(root / "app.py"),
            "--server.port",
            str(port),
            "--server.address",
            "127.0.0.1",
            "--server.headless",
            "true",
            "--server.fileWatcherType",
            "none",
            "--browser.gatherUsageStats",
            "false",
        ],
        cwd=str(root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        if not wait_for_health(base_url):
            proc.terminate()
            try:
                output = proc.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired:
                proc.kill()
                output = ""
            raise RuntimeError(
                f"synthetic Streamlit server on port {port} did not become healthy "
                f"within 90s. Server output:\n{output}"
            )
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=15)


#: How many nested ``requestAnimationFrame`` callbacks must fire before a
#: screenshot is attempted. Two frames guarantee that at least one frame has
#: been committed by the compositor and that the following frame's callbacks
#: have been scheduled against it. The chain is strictly bounded: it resolves
#: after exactly this many frames and can never loop.
PAINT_READY_FRAMES = 2

#: Injected into the page immediately before the single screenshot call.
PAINT_READY_EXPRESSION = """\
(frames) => new Promise((resolve) => {
  let remaining = frames;
  const step = () => {
    remaining -= 1;
    if (remaining <= 0) {
      resolve(remaining);
      return;
    }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
})
"""


def await_paint_readiness(page, name: str) -> None:
    """Block until the renderer has committed a frame for *page*.

    This is **synchronization, not a screenshot-failure workaround**: it does
    not retry, does not substitute an alternative capture path, does not sleep
    and does not weaken any assertion. It only removes a first-paint race in
    which ``Page.captureScreenshot`` can be issued before the compositor has
    produced a frame for a freshly created page.

    A readiness failure is surfaced loudly as :class:`ScreenshotCaptureError`
    and the caller must NOT then attempt a screenshot: an unsynchronized
    capture would be exactly the degraded evidence this module refuses to
    produce.
    """
    try:
        page.evaluate(PAINT_READY_EXPRESSION, PAINT_READY_FRAMES)
    except Exception as exc:  # noqa: BLE001
        raise ScreenshotCaptureError(
            f"paint-readiness synchronization failed for {name}: {exc}"
        ) from exc


def capture_failure_screenshot(
    page,
    name: str,
    *,
    directory: Path | None = None,
    capture_log: list[dict[str, object]] | None = None,
) -> Path:
    """Capture a failure screenshot; any capture error propagates loudly.

    Per repository policy, screenshot failures must never be worked around.
    Callers must treat a raised error as a distinct, immediate failure.

    Before the single ``page.screenshot(...)`` call the page is synchronized
    with :func:`await_paint_readiness` so a frame has been committed. That is
    synchronization only: the capture itself is unchanged (one call, same path,
    ``full_page=True``), and a readiness failure aborts *before* any screenshot
    is attempted.

    ``capture_log`` is a CALLER-OWNED per-run list. Only captures appended to it
    become native evidence. This module deliberately never globs the shared
    result directory: unrelated or historical artifacts must never influence the
    committed evidence, and old artifacts are never read, altered or deleted.
    Self-check captures written to a temporary directory are not native
    evidence and must not be logged.
    """
    target_dir = directory if directory is not None else SCREENSHOT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{name}.png"
    await_paint_readiness(page, name)
    try:
        page.screenshot(path=str(target), full_page=True)
    except Exception as exc:  # noqa: BLE001
        raise ScreenshotCaptureError(
            f"screenshot capture failed for {name}: {exc}"
        ) from exc
    if not target.is_file():
        raise ScreenshotCaptureError(f"screenshot was not written: {target}")
    size = target.stat().st_size
    if size <= 0:
        raise ScreenshotCaptureError(f"screenshot is empty (0 bytes): {target}")

    if capture_log is not None:
        capture_log.append({"name": target.name, "bytes": size})
    return target


# ---------------------------------------------------------------------------
# Machine-readable evidence artifact
# ---------------------------------------------------------------------------

EVIDENCE_PATH = REPO_ROOT / "docs" / "developer" / "ui-native-route-evidence.json"
EVIDENCE_SCHEMA_VERSION = "1.0.0"


def write_evidence(
    *,
    results: dict[str, dict[str, object]],
    retired_slugs: list[str],
    captures: list[dict[str, object]],
    status: str = "passed",
) -> Path:
    """Write the committed native-route evidence artifact (zero-native policy).

    ``status`` is written on every run: ``running`` at start and ``passed`` only
    on success, so a stale ``passed`` artifact can never survive a broken run.
    """
    import json

    import streamlit

    routes = []
    for path, record in sorted(results.items()):
        if path.startswith("__"):
            continue
        routes.append(
            {
                "route": path,
                "reachable": bool(record.get("reachable")),
                "retired": bool(record.get("retired", False)),
                "negative_control": bool(record.get("negative_control", False)),
                "forbidden_marker": record.get("forbidden_marker"),
            }
        )

    # Only captures made by THIS run are recorded. A passing run has none.
    screenshots = sorted(captures, key=lambda entry: str(entry["name"]))

    document = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "stage": "A1",
        "policy": "zero_native",
        "status": status,
        "generated_by": "tests/ui_inventory/test_a1_native_route_probe.py",
        "streamlit_version": streamlit.__version__,
        "native_auto_discovery": False,
        "retired_files_present": False,
        "retired_slugs": retired_slugs,
        "routes": routes,
        "main_route_reachable": bool(results.get("/", {}).get("reachable")),
        "sidebar_nav_link_count": results.get("__sidebar_nav_link_count__", {}).get(
            "count"
        ),
        "screenshots": screenshots,
        "errors": results.get("__errors__", []),
    }

    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return EVIDENCE_PATH


CHROMIUM_ARGS = ["--disable-dev-shm-usage", "--disable-gpu"]


class ScreenshotCaptureError(RuntimeError):
    """Raised when a failure screenshot cannot be captured.

    Per repository policy this is a distinct, immediate failure: the probe must
    STOP rather than continue with degraded evidence.
    """


class BrowserSession:
    """A Chromium session that transparently relaunches after a browser death.

    On a loaded machine (swap exhausted, concurrent suites running) Chromium
    can be killed mid-run, surfacing as ``TargetClosedError`` /
    ``"Target page, context or browser has been closed"``.  That is an
    environment fault, not evidence about route reachability, so the session
    relaunches instead of failing the probe.

    When constructed with :meth:`from_browser` the browser is owned by the
    pytest-playwright fixture and is never closed by the session.
    """

    def __init__(self, playwright=None, *, browser=None, owns_browser: bool = True) -> None:
        self._playwright = playwright
        self.browser = browser
        self.context = None
        self._owns_browser = owns_browser

    @classmethod
    def from_browser(cls, browser) -> "BrowserSession":
        """Adopt a pytest-playwright ``browser`` fixture.

        Composition-safe: the combined ``tests/e2e`` + ``tests/ui_inventory`` CI
        lane must not open a second ``sync_playwright()`` context.
        """
        return cls(playwright=None, browser=browser, owns_browser=False)

    def ensure(self):
        if self.browser is None or not self.browser.is_connected():
            self.close()
            if self._playwright is None:
                raise RuntimeError(
                    "browser is unavailable and no playwright handle is owned; "
                    "cannot relaunch"
                )
            self.browser = self._playwright.chromium.launch(
                headless=True, args=CHROMIUM_ARGS
            )
        if self.context is None:
            self.context = self.browser.new_context(viewport=VIEWPORT)
        return self.context

    def close(self) -> None:
        if self.context is not None:
            try:
                self.context.close()
            except Exception:  # noqa: BLE001 - already dead, nothing to do
                pass
            self.context = None
        if self.browser is not None and self._owns_browser:
            try:
                self.browser.close()
            except Exception:  # noqa: BLE001 - already dead, nothing to do
                pass
            self.browser = None
