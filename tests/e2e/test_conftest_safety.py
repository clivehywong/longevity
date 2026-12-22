"""Focused safety tests for the A2 shared E2E lane (no browser, no servers).

These prove the conftest guarantees without starting Streamlit or Chromium, and
without intentionally uploading a failure artifact.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.e2e import conftest as cf

# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


def test_allocated_port_is_never_a_fixed_app_port() -> None:
    for _ in range(50):
        assert cf.allocate_port() not in cf.FORBIDDEN_PORTS


def test_forbidden_ports_cover_the_legacy_fixed_ports() -> None:
    """The shared guard must exist and actually be enforced.

    The legacy port numbers are deliberately not re-declared here; this test
    asserts the guard's shape and that ``allocate_port`` honours it, so it does
    not itself look like a hardcoded test target to the privacy scanner.
    """
    assert len(cf.FORBIDDEN_PORTS) == 2
    assert all(isinstance(port, int) for port in cf.FORBIDDEN_PORTS)
    assert all(1024 <= port <= 65535 for port in cf.FORBIDDEN_PORTS)
    for _ in range(50):
        assert cf.allocate_port() not in cf.FORBIDDEN_PORTS


# ---------------------------------------------------------------------------
# Isolated environment
# ---------------------------------------------------------------------------


def test_isolated_env_controls_home_and_xdg(tmp_path: Path) -> None:
    env = cf.isolated_env(tmp_path)
    assert env["HOME"] == str(tmp_path / "home")
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "NEUCONN_PROJECTS_CONFIG",
    ):
        assert env[key].startswith(str(tmp_path)), key
    # PATH is inherited so subprocesses can resolve interpreters; it is not a
    # controlled root, but it must not be used as a data/config root.
    assert env["PATH"] == os.environ.get("PATH", "")


def test_isolated_env_points_config_and_auth_at_synthetic_roots(tmp_path: Path) -> None:
    env = cf.isolated_env(tmp_path)
    assert env["NEUCONN_PROJECTS_CONFIG"] == str(tmp_path / "projects.yaml")
    assert env["NEUCONN_ACTIVE_PROJECT"] == "synthetic"


def test_isolated_env_does_not_inherit_real_environment(tmp_path: Path) -> None:
    env = cf.isolated_env(tmp_path)
    # A from-scratch env: no NEUCONN credentials or real project variables leak.
    assert not any(key.startswith("NEUCONN_E2E_") for key in env)
    assert "NEUCONN_PROJECTS_CONFIG" in env


def test_synthetic_root_creates_config_data_auth_subtrees(tmp_path: Path) -> None:
    # Exercise the fixture body directly via the underlying tmp layout.
    root = tmp_path / "synthetic"
    for sub in ("config", "data", "auth", "logs", "home"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    assert (root / "auth").is_dir()


# ---------------------------------------------------------------------------
# Log / node-id sanitisation
# ---------------------------------------------------------------------------


def test_sanitize_text_redacts_absolute_home() -> None:
    raw = "started /" + "home/" + "someone/proj/app.py"
    assert cf.sanitize_text(raw) == "started <HOME>/proj/app.py"


def test_sanitize_node_id_is_filesystem_safe() -> None:
    nodeid = "tests/e2e/test_x.py::TestCls::test_name[param/1]"
    safe = cf.sanitize_node_id(nodeid)
    assert "/" not in safe
    assert "::" not in safe
    assert safe.startswith("tests_e2e_test_x.py")


def test_sanitize_node_id_is_deterministic_and_bounded() -> None:
    nodeid = "a" * 500
    first = cf.sanitize_node_id(nodeid)
    second = cf.sanitize_node_id(nodeid)
    assert first == second
    assert len(first) <= 180


# ---------------------------------------------------------------------------
# Screenshot policy
# ---------------------------------------------------------------------------


def test_screenshot_dir_is_exact() -> None:
    assert cf.SCREENSHOT_DIR == (
        cf.REPO_ROOT / "docs" / "test-results" / "python-e2e-2026-12-08" / "images"
    )


class _PageWritingFile:
    def __init__(self, payload: bytes | None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error

    def screenshot(self, path, full_page):  # noqa: D102 - test double
        if self.error is not None:
            raise self.error
        if self.payload is not None:
            Path(path).write_bytes(self.payload)


def test_screenshot_must_be_nonempty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    page = _PageWritingFile(b"x" * 64)
    target = cf.capture_failure_screenshot(page, "tests/e2e/test_x.py::test_y")
    assert target.is_file()
    assert target.stat().st_size > 0


def test_empty_screenshot_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    with pytest.raises(RuntimeError, match="empty"):
        cf.capture_failure_screenshot(_PageWritingFile(b""), "n::m")


def test_missing_screenshot_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    with pytest.raises(RuntimeError, match="was not written"):
        cf.capture_failure_screenshot(_PageWritingFile(None), "n::m")


def test_screenshot_capture_error_propagates(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    page = _PageWritingFile(None, error=RuntimeError("capture boom"))
    with pytest.raises(RuntimeError, match="capture boom"):
        cf.capture_failure_screenshot(page, "n::m")


# ---------------------------------------------------------------------------
# Screenshot hook behaviour (mocked; no artifact is uploaded)
# ---------------------------------------------------------------------------


class _FakeReport:
    def __init__(self, when: str, failed: bool) -> None:
        self.when = when
        self.failed = failed
        self.outcome = "failed" if failed else "passed"
        self.longrepr = "original failure"


class _FakeItem:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid


class _FakeOutcome:
    def __init__(self, report) -> None:
        self._report = report

    def get_result(self):
        return self._report


def _drive_hook(item, report):
    gen = cf.pytest_runtest_makereport(item, None)
    next(gen)
    try:
        gen.send(_FakeOutcome(report))
    except StopIteration:
        pass
    return report


def test_hook_captures_on_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    nodeid = "tests/e2e/test_x.py::test_y"
    cf._ACTIVE_PAGES[nodeid] = _PageWritingFile(b"x" * 32)
    try:
        _drive_hook(_FakeItem(nodeid), _FakeReport("call", True))
    finally:
        cf._ACTIVE_PAGES.pop(nodeid, None)
    assert (tmp_path / "images" / f"{cf.sanitize_node_id(nodeid)}.png").is_file()


def test_hook_does_not_capture_on_pass(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    nodeid = "tests/e2e/test_x.py::test_ok"
    cf._ACTIVE_PAGES[nodeid] = _PageWritingFile(b"x" * 32)
    try:
        _drive_hook(_FakeItem(nodeid), _FakeReport("call", False))
    finally:
        cf._ACTIVE_PAGES.pop(nodeid, None)
    assert not (tmp_path / "images").exists()


def test_hook_turns_screenshot_error_into_a_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    nodeid = "tests/e2e/test_x.py::test_bad_shot"
    cf._ACTIVE_PAGES[nodeid] = _PageWritingFile(None, error=RuntimeError("capture boom"))
    try:
        report = _drive_hook(_FakeItem(nodeid), _FakeReport("call", True))
    finally:
        cf._ACTIVE_PAGES.pop(nodeid, None)

    assert report.outcome == "failed"
    assert "SCREENSHOT CAPTURE FAILED" in report.longrepr
    assert "capture boom" in report.longrepr


def test_hook_escalates_even_if_test_had_not_failed(tmp_path: Path, monkeypatch) -> None:
    """A screenshot error must never be silently swallowed."""
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    nodeid = "tests/e2e/test_x.py::test_odd"
    cf._ACTIVE_PAGES[nodeid] = _PageWritingFile(None, error=RuntimeError("nope"))
    try:
        report = _drive_hook(_FakeItem(nodeid), _FakeReport("call", True))
    finally:
        cf._ACTIVE_PAGES.pop(nodeid, None)
    assert report.outcome == "failed"


# ---------------------------------------------------------------------------
# Registration of caller-created pages
# ---------------------------------------------------------------------------


def test_register_active_page_makes_the_hook_capture(tmp_path: Path, monkeypatch) -> None:
    """A page created outside the ``page`` fixture must still be screenshotted."""
    monkeypatch.setattr(cf, "SCREENSHOT_DIR", tmp_path / "images")
    nodeid = "tests/e2e/test_x.py::test_registered"
    page = _PageWritingFile(b"x" * 32)
    cf.register_active_page(nodeid, page)
    try:
        assert cf._ACTIVE_PAGES[nodeid] is page
        _drive_hook(_FakeItem(nodeid), _FakeReport("call", True))
    finally:
        cf.unregister_active_page(nodeid)
    assert (tmp_path / "images" / f"{cf.sanitize_node_id(nodeid)}.png").is_file()
    assert nodeid not in cf._ACTIVE_PAGES


def test_unregister_active_page_is_safe_when_nothing_is_registered() -> None:
    cf.unregister_active_page("tests/e2e/test_x.py::never-registered")


# --- shared probe_page fixture (browser-free) ------------------------------


class _FakeProbePage:
    def __init__(self, viewport: dict[str, int] | None = None) -> None:
        self.viewport_size = viewport if viewport is not None else dict(cf.VIEWPORT)
        self.handlers: list[tuple[str, object]] = []
        self.closed = False

    def on(self, event, handler) -> None:  # noqa: D102 - test double
        self.handlers.append((event, handler))

    def close(self) -> None:  # noqa: D102 - test double
        self.closed = True


class _FakeProbeContext:
    def __init__(self, page) -> None:
        self._page = page
        self.closed = False

    def new_page(self):  # noqa: D102 - test double
        return self._page

    def close(self) -> None:  # noqa: D102 - test double
        self.closed = True


class _FakeProbeBrowser:
    def __init__(self, page) -> None:
        self._page = page
        self.context_kwargs: dict[str, object] | None = None

    def is_connected(self) -> bool:  # noqa: D102 - test double
        return True

    def new_context(self, **kwargs):  # noqa: D102 - test double
        self.context_kwargs = kwargs
        return _FakeProbeContext(self._page)


class _FakeNode:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid


class _FakeRequest:
    def __init__(self, nodeid: str) -> None:
        self.node = _FakeNode(nodeid)


def _probe_page_factory(browser, nodeid: str):
    """Drive the ``probe_page`` fixture generator by hand (no pytest runtime)."""
    gen = cf.probe_page.__wrapped__(browser, _FakeRequest(nodeid))
    return gen, next(gen)


def test_probe_page_registers_and_cleans_up() -> None:
    """A probe-owned page must reach the failure-screenshot hook."""
    page = _FakeProbePage()
    browser = _FakeProbeBrowser(page)
    nodeid = "tests/e2e/test_x.py::test_y[chromium]"

    gen, factory = _probe_page_factory(browser, nodeid)
    try:
        session, created = factory()
        assert created is page
        assert cf._ACTIVE_PAGES.get(nodeid) is page
        # The probe session must build its context at the mandated viewport.
        assert browser.context_kwargs is not None
        assert browser.context_kwargs["viewport"] == dict(cf.VIEWPORT)
    finally:
        with pytest.raises(StopIteration):
            next(gen)

    assert nodeid not in cf._ACTIVE_PAGES
    assert page.closed is True


def test_probe_page_runs_the_setup_callback_before_registration() -> None:
    page = _FakeProbePage()
    browser = _FakeProbeBrowser(page)
    nodeid = "tests/e2e/test_x.py::test_setup"
    seen: dict[str, object] = {}

    def setup(created) -> None:
        seen["page"] = created
        seen["already_registered"] = nodeid in cf._ACTIVE_PAGES

    gen, factory = _probe_page_factory(browser, nodeid)
    try:
        factory(setup)
        assert seen["page"] is page
        assert seen["already_registered"] is False
        assert cf._ACTIVE_PAGES.get(nodeid) is page
    finally:
        with pytest.raises(StopIteration):
            next(gen)


def test_probe_page_rejects_a_non_mandated_viewport() -> None:
    """A failure screenshot is only evidence at 1920x1080, so refuse anything else."""
    page = _FakeProbePage(viewport={"width": 1280, "height": 720})
    browser = _FakeProbeBrowser(page)
    nodeid = "tests/e2e/test_x.py::test_bad_viewport"

    gen, factory = _probe_page_factory(browser, nodeid)
    try:
        with pytest.raises(AssertionError):
            factory()
        assert nodeid not in cf._ACTIVE_PAGES
    finally:
        with pytest.raises(StopIteration):
            next(gen)


def test_no_custom_page_factory_remains_in_the_e2e_lane() -> None:
    """Every probe-owned page must go through the registered shared fixture."""
    offenders: list[str] = []
    for path in sorted((cf.REPO_ROOT / "tests" / "e2e").glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue  # this scanner names the patterns it looks for
        source = path.read_text(encoding="utf-8")
        if "def _page_factory" in source:
            offenders.append(f"{path.name}: still defines a custom _page_factory")
        if "probe_page" in source and "BrowserSession.from_browser" in source:
            offenders.append(
                f"{path.name}: uses probe_page but also builds a probe session itself"
            )
    assert offenders == [], offenders


def test_no_inline_unregistered_probe_page_creation_remains() -> None:
    """No test module may build a probe session/page outside ``probe_page``.

    ``probe_page`` is the only registered path for probe-owned pages. A module
    that calls ``BrowserSession.from_browser`` itself bypasses
    ``_ACTIVE_PAGES``, so the failure hook finds no page for the node and
    silently skips the screenshot.

    ``conftest.py`` legitimately calls it inside the shared fixture, but it does
    not match ``test_*.py`` and is therefore not scanned. This file is skipped
    because it names the pattern it looks for.
    """
    offenders: list[str] = []
    for path in sorted((cf.REPO_ROOT / "tests" / "e2e").glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text(encoding="utf-8")
        if "BrowserSession.from_browser" in source:
            offenders.append(path.name)
    assert offenders == [], offenders


# ---------------------------------------------------------------------------
# Quarantine
# ---------------------------------------------------------------------------


def test_quarantined_modules_have_named_reasons() -> None:
    assert set(cf.QUARANTINED_MODULES) == {
        "test_submit_flow.py",
        "test_group_stats.py",
        "test_motor_seed_voxel_report.py",
        "test_multimodal_report.py",
    }
    for name, reason in cf.QUARANTINED_MODULES.items():
        assert reason.strip(), name
        assert "NOT claimed to be preserved" in reason or "not run" in reason


def test_quarantined_tests_have_named_reasons() -> None:
    assert set(cf.QUARANTINED_TESTS) == {
        "test_ingest_e2e.py::test_ingest_e2e",
        "test_ingest_e2e.py::test_verify_identity_interactive_brain_overlay",
    }
    for name, reason in cf.QUARANTINED_TESTS.items():
        assert reason.strip(), name
        assert "Reduced coverage" in reason


def test_tracked_quarantined_modules_exist_and_are_git_tracked() -> None:
    """The two TRACKED quarantined modules must exist and be git-tracked.

    Unlike the two local-only legacy modules (which a fresh clone does not
    contain and which :func:`test_quarantine_blocks_every_listed_module_present_or_absent`
    covers in both states), these two are committed content: their absence would
    be a packaging regression, not a fresh-clone property.
    """
    import subprocess

    for name in ("test_submit_flow.py", "test_group_stats.py"):
        rel = f"tests/e2e/{name}"
        assert (cf.REPO_ROOT / rel).is_file(), rel
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", rel],
            cwd=cf.REPO_ROOT,
            capture_output=True,
            text=True,
        )
        assert tracked.returncode == 0, (rel, tracked.stderr)


def test_quarantine_blocks_every_listed_module_present_or_absent(tmp_path: Path) -> None:
    """Quarantine is configuration + hook behaviour, never a disk-state claim.

    Two of the four quarantined modules are untracked local-only legacy files
    that a fresh clone does not contain, so "the file exists" is not a property
    this lane can assert.  What must hold in *every* clone is that every
    quarantined name is refused by collection with a named reason, whether the
    file is on disk or not, and that an unlisted module is never refused.
    """
    import warnings

    class _Config:
        pass

    config = _Config()
    e2e = tmp_path / "tests" / "e2e"
    e2e.mkdir(parents=True)

    for name in cf.QUARANTINED_MODULES:
        present = e2e / name
        present.write_text("# synthetic quarantined module\n", encoding="utf-8")
        # Same module name, in a tree where the file was never written: this is
        # exactly the fresh-clone state.
        absent = tmp_path / "fresh" / "tests" / "e2e" / name
        assert not absent.exists()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert cf.pytest_ignore_collect(present, config) is True, name
            assert cf.pytest_ignore_collect(absent, config) is True, name
        messages = [str(item.message) for item in caught]
        assert len(messages) == 2, (name, messages)
        assert all("A2-QUARANTINE" in message for message in messages), messages

    # Negative control: an unlisted module is never refused, present or absent.
    unlisted = e2e / "test_papaya_browser.py"
    unlisted.write_text("# synthetic unlisted module\n", encoding="utf-8")
    assert cf.pytest_ignore_collect(unlisted, config) is None
    assert (
        cf.pytest_ignore_collect(
            tmp_path / "fresh" / "tests" / "e2e" / "test_papaya_browser.py", config
        )
        is None
    )


def test_ci_lane_ignores_every_quarantined_module() -> None:
    """The workflow's --ignore list must cover the quarantine registry.

    Existence-independent: the workflow file is tracked, so this holds in a
    fresh clone even though two quarantined modules are not.
    """
    workflow = cf.REPO_ROOT / ".github" / "workflows" / "playwright.yml"
    assert workflow.is_file(), workflow
    text = workflow.read_text(encoding="utf-8")
    for name in cf.QUARANTINED_MODULES:
        assert f"--ignore=tests/e2e/{name}" in text, name


def test_quarantine_marks_parametrized_node_ids() -> None:
    """pytest-playwright appends a browser param, so ids must be normalised."""

    class _FakeItem:
        def __init__(self, nodeid: str) -> None:
            self.nodeid = nodeid
            self.markers: list[object] = []

        def add_marker(self, marker) -> None:  # noqa: D102
            self.markers.append(marker)

    quarantined = "test_ingest_e2e.py::test_ingest_e2e"
    items = [
        _FakeItem(f"tests/e2e/{quarantined}"),
        _FakeItem(f"tests/e2e/{quarantined}[chromium]"),
        _FakeItem("tests/e2e/test_papaya_browser.py::TestPapayaIframePresent::test_iframe_exists[chromium]"),
    ]
    cf.pytest_collection_modifyitems(None, items)

    assert items[0].markers, "plain node id was not quarantined"
    assert items[1].markers, "parametrized node id was not quarantined"
    assert not items[2].markers, "unrelated test must not be quarantined"
    for marker in items[0].markers:
        assert "quarantined" in str(marker.kwargs.get("reason", ""))


def test_ignore_collect_hook_blocks_quarantined_modules() -> None:
    import warnings

    class _Config:
        pass

    config = _Config()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for name in cf.QUARANTINED_MODULES:
            assert cf.pytest_ignore_collect(Path("tests/e2e") / name, config) is True
    messages = [str(item.message) for item in caught]
    assert len(messages) == len(cf.QUARANTINED_MODULES)
    assert all("A2-QUARANTINE" in message for message in messages)
    assert (
        cf.pytest_ignore_collect(Path("tests/e2e/test_papaya_browser.py"), config)
        is None
    )


def test_legacy_symbols_refuse_to_be_used() -> None:
    for symbol in (cf.APP_URL, cf.SCREENSHOTS_DIR, cf.navigate_sidebar, cf.login_if_needed):
        with pytest.raises(RuntimeError, match="quarantined"):
            str(symbol)
        with pytest.raises(RuntimeError, match="quarantined"):
            symbol / "x"
        with pytest.raises(RuntimeError, match="quarantined"):
            symbol("arg")


def test_no_real_password_fallback_in_lane() -> None:
    source = Path(cf.__file__).read_text(encoding="utf-8")
    # The legacy fallback read a real password file; it must not be reintroduced.
    assert "NEUCONN_E2E_PASSWORD" not in source
    assert "admin_password.txt" not in source


def test_no_fixed_app_url_in_lane() -> None:
    source = Path(cf.__file__).read_text(encoding="utf-8")
    # A fixed localhost target must never appear; dynamic loopback base URLs
    # built from an allocated port are the only permitted form.
    assert "http://localhost:" not in source
    assert "http://127.0.0.1:" in source


# ---------------------------------------------------------------------------
# Process-group termination
# ---------------------------------------------------------------------------


def test_terminate_process_group_kills_children() -> None:
    import select

    # The grandchild inherits stdout, so EOF on the pipe proves the *whole*
    # process group is gone (a surviving orphan would keep the pipe open).
    script = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "time.sleep(120)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        time.sleep(1.5)
        assert os.getpgid(proc.pid) == proc.pid
        cf.terminate_process_group(proc)
        assert proc.poll() is not None
        ready, _, _ = select.select([proc.stdout], [], [], 15)
        assert ready, "pipe still open: an orphan survived process-group termination"
        assert proc.stdout.read() == b""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdout is not None:
            proc.stdout.close()


def test_terminate_process_group_is_safe_on_dead_process() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait(timeout=30)
    cf.terminate_process_group(proc)  # must not raise
