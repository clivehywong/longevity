"""A1-scoped Playwright fixtures for the native-route probe.

Composition-safe: these tests run in the same process as ``tests/e2e`` (the CI
lane combines both), so they must use the **pytest-playwright** ``browser`` /
``page`` fixtures rather than opening a second ``sync_playwright()`` context.

Headless Chromium at a fixed 1920x1080 viewport is enforced here, matching
``tests/e2e/conftest.py``.
"""

from __future__ import annotations

import pytest

from tests.e2e import conftest as e2e_conftest

VIEWPORT = e2e_conftest.VIEWPORT
CHROMIUM_ARGS = e2e_conftest.CHROMIUM_ARGS


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {
        **browser_type_launch_args,
        "headless": True,
        "args": CHROMIUM_ARGS,
    }


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """Fixed 1920x1080 viewport — no compromise."""
    return {**browser_context_args, "viewport": dict(VIEWPORT)}
