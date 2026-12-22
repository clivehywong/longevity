"""Shared, safe Python Playwright lane for the NeuConn end-to-end tests.

Track A, stage A2.

Safety properties
-----------------
* Every server is **synthetic and isolated**: dynamic port (never 8500/8501),
  a from-scratch environment with controlled ``HOME`` / ``XDG_*`` directories,
  and config/data/auth roots inside ``tmp_path``.
* No fallback to real ``.neuconn`` passwords, and no fixed ``APP_URL``.
* Server processes are started in their own process group and terminated as a
  group, so no orphan Streamlit survives a failed test.
* Server output is captured to a log file; a **sanitized** copy is written to
  ``docs/test-results/python-e2e-2026-12-08/logs/`` for optional upload.
* Screenshots on failure go to exactly
  ``docs/test-results/python-e2e-2026-12-08/images/`` with sanitized node IDs.
  They must exist and be non-empty.  A screenshot-capture error **fails the
  test loudly**; it is never worked around.
* Headless Chromium at a fixed 1920x1080 viewport.

Quarantine
----------
``QUARANTINED_MODULES`` are never collected in the active lane.
``QUARANTINED_TESTS`` are collected but skipped with a named reason.  See
``docs/developer/ui-e2e-privacy.md``.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import warnings
from pathlib import Path
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The only directory failure screenshots may be written to.
SCREENSHOT_DIR = (
    REPO_ROOT / "docs" / "test-results" / "python-e2e-2026-12-08" / "images"
)
#: Sanitized synthetic server logs (optional upload).
LOG_DIR = REPO_ROOT / "docs" / "test-results" / "python-e2e-2026-12-08" / "logs"

VIEWPORT = {"width": 1920, "height": 1080}
CHROMIUM_ARGS = ["--disable-dev-shm-usage", "--disable-gpu"]

FORBIDDEN_PORTS = frozenset({8500, 8501})

PAPAYA_TEST_PAGE = Path(__file__).parent / "papaya_test_page.py"

# ---------------------------------------------------------------------------
# Quarantine registry (named reasons; no silent allowlisting)
# ---------------------------------------------------------------------------

QUARANTINED_MODULES: dict[str, str] = {
    "test_submit_flow.py": (
        "Attaches to the real NeuConn app on a fixed APP_URL and drives real "
        "project config/data. Not rewritten or moved (A2 scope); it must not "
        "run in the synthetic lane. Its coverage is NOT claimed to be preserved."
    ),
    "test_group_stats.py": (
        "Attaches to the real NeuConn app on a fixed APP_URL and reads real "
        "group-stats fixture data. Not rewritten or moved (A2 scope); it must "
        "not run in the synthetic lane. Its coverage is NOT claimed to be preserved."
    ),
    "test_motor_seed_voxel_report.py": (
        "Validates a real generated report and reads real derivatives stats "
        "under docs/reports and derivatives/analysis. Untracked legacy module; "
        "not rewritten or moved. Its coverage is NOT claimed to be preserved."
    ),
    "test_multimodal_report.py": (
        "Validates a real generated multimodal report from docs/reports. "
        "Untracked legacy module; not rewritten or moved. Its coverage is NOT "
        "claimed to be preserved."
    ),
}

QUARANTINED_TESTS: dict[str, str] = {
    "test_ingest_e2e.py::test_ingest_e2e": (
        "Requires a real DICOM-to-NIfTI converter (dcm2niix) and the ingest "
        "worker subprocess. The active lane only provides a deterministic fake "
        "tool, so this test cannot pass synthetically. Reduced coverage: the "
        "full upload -> convert -> commit path is not exercised in CI."
    ),
    "test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay": (
        "Requires external registration and brain-extraction tools (FSL "
        "flirt/BET or DeepBet) and the Papaya interactive overlay. Papaya "
        "production work belongs to A4. Reduced coverage: interactive brain "
        "overlay is not exercised in CI."
    ),
}


# ---------------------------------------------------------------------------
# Backwards-compatible sentinels for quarantined legacy modules
# ---------------------------------------------------------------------------


class _QuarantinedSymbol:
    """Importable placeholder that refuses to be used.

    Quarantined legacy modules import ``APP_URL`` / ``SCREENSHOTS_DIR`` /
    ``navigate_sidebar`` / ``login_if_needed`` from this module.  Those modules
    are never collected in the active lane; if someone forces collection, they
    get a clear, named error instead of silently attaching to the real app.
    """

    def __init__(self, name: str, reason: str) -> None:
        self._name = name
        self._reason = reason

    def _fail(self):
        raise RuntimeError(
            f"{self._name} is quarantined and must not be used: {self._reason}"
        )

    def __getattr__(self, item):
        self._fail()

    def __str__(self):
        self._fail()

    def __repr__(self):
        return f"<quarantined {self._name}>"

    def __fspath__(self):
        self._fail()

    def __truediv__(self, other):
        self._fail()

    def __call__(self, *args, **kwargs):
        self._fail()


APP_URL = _QuarantinedSymbol(
    "APP_URL",
    "the active lane uses dynamic ports on synthetic servers; a fixed APP_URL "
    "would attach tests to the real app.",
)
SCREENSHOTS_DIR = _QuarantinedSymbol(
    "SCREENSHOTS_DIR",
    "failure screenshots must go to docs/test-results/python-e2e-2026-12-08/images.",
)
navigate_sidebar = _QuarantinedSymbol(
    "navigate_sidebar",
    "sidebar navigation helpers targeted the real app; not available in the "
    "synthetic lane.",
)
login_if_needed = _QuarantinedSymbol(
    "login_if_needed",
    "it fell back to real .neuconn passwords; the synthetic lane never "
    "authenticates against real credentials.",
)


# ---------------------------------------------------------------------------
# Quarantine hooks
# ---------------------------------------------------------------------------


def pytest_ignore_collect(collection_path, config):
    """Never collect quarantined modules in the active lane."""
    name = Path(collection_path).name
    if name in QUARANTINED_MODULES:
        warnings.warn(
            f"A2-QUARANTINE: not collecting {name}: {QUARANTINED_MODULES[name]}",
            UserWarning,
            stacklevel=2,
        )
        return True
    return None


_PARAM_SUFFIX_RE = re.compile(r"\[[^\[\]]*\]$")


def pytest_collection_modifyitems(config, items):
    """Skip quarantined tests with their named reason.

    Node ids are normalised first: pytest-playwright appends a browser
    parameter (e.g. ``...[chromium]``), so a plain ``endswith`` on the
    unparameterised name would never match.
    """
    for item in items:
        base = _PARAM_SUFFIX_RE.sub("", item.nodeid)
        for suffix, reason in QUARANTINED_TESTS.items():
            if base.endswith(suffix):
                item.add_marker(pytest.mark.skip(reason=f"quarantined: {reason}"))
                break


# ---------------------------------------------------------------------------
# Ports, environment, logs
# ---------------------------------------------------------------------------


def allocate_port() -> int:
    """Return a free ephemeral port that is never 8500 or 8501."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    if port in FORBIDDEN_PORTS:
        raise RuntimeError(f"allocated forbidden port {port}")
    return port


def isolated_env(root: Path) -> dict[str, str]:
    """A from-scratch environment with controlled HOME/XDG and config roots."""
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
        # Synthetic config/data/auth roots.
        "NEUCONN_PROJECTS_CONFIG": str(root / "projects.yaml"),
        "NEUCONN_ACTIVE_PROJECT": "synthetic",
    }


_ABS_HOME_RE = re.compile(r"(?:/home/|/Users/)[A-Za-z0-9._-]+/")
_ABS_WIN_RE = re.compile(r"[A-Za-z]:\\\\Users\\\\[A-Za-z0-9._-]+\\\\")


def sanitize_text(text: str) -> str:
    """Redact absolute user home paths from captured server logs."""
    text = _ABS_HOME_RE.sub("<HOME>/", text)
    text = _ABS_WIN_RE.sub("<HOME>\\\\", text)
    return text


def sanitize_node_id(nodeid: str) -> str:
    """Turn a pytest node id into a safe, deterministic filename stem."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", nodeid).strip("_")
    return cleaned[:180] or "unnamed"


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


def terminate_process_group(proc: subprocess.Popen) -> None:
    """Terminate a server started with ``start_new_session=True``.

    Kills the whole process group so no orphan Streamlit/worker survives.
    """
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    try:
        proc.wait(timeout=15)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass


@contextlib.contextmanager
def synthetic_streamlit_server(
    script: Path,
    root: Path,
    *,
    log_name: str,
    extra_args: list[str] | None = None,
    env_overrides: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> Iterator[str]:
    """Start an isolated synthetic Streamlit server; yield its base URL.

    ``env_overrides`` lets a caller point NeuConn config/data/auth roots at a
    specific synthetic location while keeping the controlled HOME/XDG base.
    ``cwd`` defaults to the synthetic root; pass the repo root only when a
    server genuinely needs it.
    """
    port = allocate_port()
    base_url = f"http://127.0.0.1:{port}"
    env = isolated_env(root)
    if env_overrides:
        env.update(env_overrides)
    raw_log = root / f"{log_name}.raw.log"
    raw_log.parent.mkdir(parents=True, exist_ok=True)

    with open(raw_log, "wb") as log_handle:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(script),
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
                *(extra_args or []),
            ],
            cwd=str(cwd if cwd is not None else root),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            if not wait_for_health(base_url):
                raise RuntimeError(
                    f"synthetic server {log_name} on port {port} never became healthy"
                )
            yield base_url
        finally:
            terminate_process_group(proc)
            try:
                log_handle.flush()
            except Exception:  # noqa: BLE001
                pass
            _write_sanitized_log(raw_log, log_name)


@contextlib.contextmanager
def synthetic_process_server(
    argv: list[str],
    root: Path,
    *,
    log_name: str,
    health_path: str = "/health",
    env_overrides: dict[str, str] | None = None,
    cwd: Path | None = None,
    health_timeout: float = 60.0,
    port: int | None = None,
) -> Iterator[str]:
    """Start an isolated non-Streamlit server (e.g. the uploader); yield base URL.

    ``port`` must be supplied when ``argv`` already embeds a port; otherwise a
    fresh port is allocated and the caller is responsible for passing it into
    ``argv``.
    """
    if port is None:
        port = allocate_port()
    base_url = f"http://127.0.0.1:{port}"
    env = isolated_env(root)
    if env_overrides:
        env.update(env_overrides)
    raw_log = root / f"{log_name}.raw.log"
    raw_log.parent.mkdir(parents=True, exist_ok=True)

    with open(raw_log, "wb") as log_handle:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd if cwd is not None else root),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            deadline = time.time() + health_timeout
            healthy = False
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(
                        base_url + health_path, timeout=3
                    ) as response:
                        if response.status == 200:
                            healthy = True
                            break
                except (urllib.error.URLError, OSError):
                    pass
                time.sleep(0.25)
            if not healthy:
                raise RuntimeError(
                    f"synthetic process server {log_name} on port {port} "
                    "never became healthy"
                )
            yield base_url
        finally:
            terminate_process_group(proc)
            try:
                log_handle.flush()
            except Exception:  # noqa: BLE001
                pass
            _write_sanitized_log(raw_log, log_name)


def _write_sanitized_log(raw_log: Path, log_name: str) -> None:
    """Write a sanitized copy of a captured server log for optional upload."""
    try:
        raw = raw_log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / f"{sanitize_node_id(log_name)}.log").write_text(
        sanitize_text(raw), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Screenshots
# ---------------------------------------------------------------------------


def capture_failure_screenshot(page, nodeid: str) -> Path:
    """Capture a failure screenshot; any capture error propagates loudly.

    The file must exist and be non-empty.  Callers must not swallow errors.
    """
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    target = SCREENSHOT_DIR / f"{sanitize_node_id(nodeid)}.png"
    page.screenshot(path=str(target), full_page=True)
    if not target.is_file():
        raise RuntimeError(f"screenshot was not written: {target}")
    if target.stat().st_size <= 0:
        raise RuntimeError(f"screenshot is empty (0 bytes): {target}")
    return target


_ACTIVE_PAGES: dict[str, object] = {}


def register_active_page(nodeid: str, page) -> None:
    """Register a caller-created page for the failure-screenshot hook.

    The ``page`` fixture covers the common case. A module that must own its own
    context — an A1 probe ``BrowserSession`` that must not open a second
    ``sync_playwright()`` — creates its pages directly; without this call the
    hook finds no page for the node and silently skips the screenshot.

    The caller is responsible for unregistering in **fixture teardown**, which
    pytest runs after ``pytest_runtest_makereport`` for the call phase. Closing
    or unregistering the page inside the test body would remove it before the
    hook can capture a failure.
    """
    _ACTIVE_PAGES[nodeid] = page


def unregister_active_page(nodeid: str) -> None:
    """Drop the registration for *nodeid*; safe when nothing is registered."""
    _ACTIVE_PAGES.pop(nodeid, None)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Capture a screenshot on test failure; never work around capture errors."""
    outcome = yield
    report = outcome.get_result()
    if report.when != "call" or not report.failed:
        return
    page = _ACTIVE_PAGES.get(item.nodeid)
    if page is None:
        return
    try:
        capture_failure_screenshot(page, item.nodeid)
    except Exception as exc:  # noqa: BLE001
        # Fail loudly: a screenshot-capture error must never be swallowed or
        # worked around. Force the report to failed and surface the reason.
        report.outcome = "failed"
        report.longrepr = (
            f"SCREENSHOT CAPTURE FAILED: {exc}\n\n{report.longrepr}"
        )


# ---------------------------------------------------------------------------
# Playwright fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {
        **browser_type_launch_args,
        "headless": True,
        "args": CHROMIUM_ARGS,
    }


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """Fixed 1920x1080 viewport for all E2E tests — no compromise."""
    return {**browser_context_args, "viewport": dict(VIEWPORT)}


@pytest.fixture
def page(browser, request):
    """A fresh 1920x1080 page registered for failure screenshots."""
    context = browser.new_context(viewport=dict(VIEWPORT))
    page = context.new_page()
    register_active_page(request.node.nodeid, page)
    try:
        yield page
    finally:
        unregister_active_page(request.node.nodeid)
        with contextlib.suppress(Exception):
            context.close()


@pytest.fixture
def probe_page(browser, request):
    """Factory for probe-owned 1920x1080 pages registered for failure screenshots.

    Modules that must own their own browser context — an A1 probe
    ``BrowserSession`` that must not open a second ``sync_playwright()`` —
    create pages here instead of through the shared ``page`` fixture.

    Registration and cleanup live in fixture teardown, which pytest runs
    *after* ``pytest_runtest_makereport`` for the call phase. Closing or
    unregistering a page inside the test body would remove it before the hook
    could capture a failure, which is exactly how these pages used to escape
    the screenshot policy.

    ``setup`` is an optional callable invoked with the new page before it is
    registered, for per-module wiring such as a request recorder.

    Yields a callable returning ``(session, page)``.
    """
    # Imported lazily so this shared lane does not depend on the A1 probe
    # module at collection time.
    from tests.ui_inventory import a1_native_probe as probe

    nodeid = request.node.nodeid
    created: list[tuple[object, object]] = []

    def factory(setup=None):
        session = probe.BrowserSession.from_browser(browser)
        context = session.ensure()
        page = context.new_page()
        # The probe session builds its own context; assert the mandated
        # viewport rather than trusting it, because a failure screenshot is
        # only evidence at 1920x1080.
        assert page.viewport_size == dict(VIEWPORT), page.viewport_size
        if setup is not None:
            setup(page)
        register_active_page(nodeid, page)
        assert _ACTIVE_PAGES.get(nodeid) is page
        created.append((session, page))
        return session, page

    try:
        yield factory
    finally:
        unregister_active_page(nodeid)
        for session, page in created:
            with contextlib.suppress(Exception):
                page.close()
            session.close()


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def synthetic_root(tmp_path: Path) -> Path:
    """An isolated root holding home/config/data/auth subtrees."""
    root = tmp_path / "synthetic"
    for sub in ("config", "data", "auth", "logs", "home"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    (root / "projects.yaml").write_text(
        "projects:\n"
        "  synthetic:\n"
        '    label: "Synthetic E2E"\n'
        f'    root: "{root / "data"}"\n'
        f'    config: "{root / "config" / "synthetic.yaml"}"\n'
        f'    bids_dir: "{root / "data" / "bids"}"\n'
        f'    dicom_dir: "{root / "data" / "dicom"}"\n'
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
    (root / "config" / "synthetic.yaml").write_text(
        f'project_root: "{root / "data"}"\n'
        "project:\n"
        '  name: "Synthetic E2E"\n'
        "paths:\n"
        f'  bids_dir: "{root / "data" / "bids"}"\n'
        f'  derivatives_dir: "{root / "data" / "derivatives"}"\n',
        encoding="utf-8",
    )
    return root


@pytest.fixture(scope="session")
def streamlit_test_server(tmp_path_factory):
    """Isolated synthetic Papaya page server on a dynamic port."""
    root = tmp_path_factory.mktemp("papaya_synthetic")
    with synthetic_streamlit_server(
        PAPAYA_TEST_PAGE, root, log_name="papaya_synthetic_server"
    ) as base_url:
        yield base_url
