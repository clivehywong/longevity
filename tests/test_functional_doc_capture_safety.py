"""Collected, browser-free safety self-tests for the functional documentation
capture harness.

``tests/e2e/functional_doc_capture.py`` is deliberately **not** collected by the
normal lane — its filename does not match ``test_*.py`` and every test in it
additionally skips unless ``NEUCONN_FUNCTIONAL_DOC_CAPTURE=1`` — because it
drives a real Streamlit server and headless Chromium.

Its *negative* self-tests are different: they prove that an uncontrolled
environment, an unexpected identifier, a cut text run and a foreign directory
each abort **without writing**. They start no server and drive no browser, so
they are collected here and run in the ordinary unit lane instead of being
gated behind an opt-in flag that would normally never be set.

The assertions are the harness's own, imported rather than copied, so they
cannot drift from the code they protect. The two fixtures they need
(``staging_root``, ``preprocessing_session``) come with them; nothing that
starts a server or a browser is imported, and no browser capture runs here.

Run:
    python -m pytest tests/test_functional_doc_capture_safety.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.e2e.functional_doc_capture import (  # noqa: E402
    CaptureGuardError,
    CaptureLayoutError,
    _registry,
    assert_controlled_environment,
    capture,
    prepare_staging,
    scan_region_text,
    # Fixtures. Imported so pytest registers them for this module; the harness
    # module is not collected, so they would otherwise never be resolved here.
    preprocessing_session,  # noqa: F401
    staging_root,  # noqa: F401
)


# ---------------------------------------------------------------------------
# Fakes: no browser, no server
# ---------------------------------------------------------------------------


class _FakeLocator:
    def __init__(self, box: dict[str, float]) -> None:
        self._box = box
        self.first = self

    def bounding_box(self) -> dict[str, float]:
        return self._box

    def scroll_into_view_if_needed(self) -> None:
        return None


class _FakePage:
    def __init__(self, text: str, box_right: float = 400.0) -> None:
        self._text = text
        self._box_right = box_right
        self.viewport_size = {"width": 1920, "height": 1080}
        self.screenshots: list[Path] = []

    def evaluate(self, _script: str, _box: dict[str, float]) -> dict[str, Any]:
        return {"text": self._text, "maxRight": self._box_right, "overflow": []}

    def screenshot(self, path: str, **_kwargs: Any) -> bytes:
        target = Path(path)
        target.write_bytes(b"not-a-real-screenshot")
        self.screenshots.append(target)
        return b"not-a-real-screenshot"


# ---------------------------------------------------------------------------
# Deliberate negative self-tests
# ---------------------------------------------------------------------------


def test_negative_uncontrolled_environment_aborts_without_writing(
    staging_root: Path, preprocessing_session
) -> None:
    outside = staging_root.parent / "functional-outside"
    outside.mkdir(parents=True, exist_ok=True)
    fake_registry = outside / "projects.yaml"
    fake_registry.write_text(
        'projects:\n  longevity:\n    root: "/"\nauth: {}\n', encoding="utf-8"
    )
    env = {
        "HOME": str(outside),
        "XDG_CONFIG_HOME": str(outside),
        "XDG_CACHE_HOME": str(outside),
        "XDG_DATA_HOME": str(outside),
    }
    before = sorted(p.name for p in preprocessing_session.output_dir.iterdir())
    with pytest.raises(CaptureGuardError):
        assert_controlled_environment(
            staging_root,
            registry=fake_registry,
            server_env=env,
            output_dir=preprocessing_session.output_dir,
        )
    assert sorted(p.name for p in preprocessing_session.output_dir.iterdir()) == before


def test_negative_unexpected_identifier_aborts_without_writing(
    staging_root: Path, preprocessing_session
) -> None:
    unexpected = "sub-" + "0" + "41"
    page = _FakePage(f"Local Measures Coverage {unexpected} / ses-01")
    locator = _FakeLocator({"x": 10.0, "y": 200.0, "width": 600.0, "height": 200.0})
    before = sorted(p.name for p in preprocessing_session.output_dir.iterdir())
    with pytest.raises(CaptureGuardError):
        capture(
            page,
            preprocessing_session,
            capture_id="negative-identifier",
            filename="negative-identifier.png",
            locators=[locator],
            server_env={},
            registry=_registry(staging_root),
        )
    assert sorted(p.name for p in preprocessing_session.output_dir.iterdir()) == before
    assert page.screenshots == []


def test_negative_text_cut_aborts_without_writing(
    staging_root: Path, preprocessing_session
) -> None:
    page = _FakePage("fMRI Preprocessing Dashboard", box_right=1800.0)
    locator = _FakeLocator({"x": 10.0, "y": 200.0, "width": 1600.0, "height": 200.0})
    before = sorted(p.name for p in preprocessing_session.output_dir.iterdir())
    with pytest.raises(CaptureLayoutError):
        capture(
            page,
            preprocessing_session,
            capture_id="negative-width",
            filename="negative-width.png",
            locators=[locator],
            server_env={},
            registry=_registry(staging_root),
        )
    assert sorted(p.name for p in preprocessing_session.output_dir.iterdir()) == before
    assert page.screenshots == []


def test_negative_foreign_directory_is_preserved(tmp_path: Path) -> None:
    foreign = tmp_path / "operator-data"
    foreign.mkdir()
    keep = foreign / "keep.txt"
    keep.write_text("operator data", encoding="utf-8")
    with pytest.raises(CaptureGuardError):
        prepare_staging(foreign)
    assert keep.is_file()
    assert keep.read_text(encoding="utf-8") == "operator data"


def test_negative_real_range_identifier_is_rejected() -> None:
    real_range = "sub-" + "0" + "33"
    violations = scan_region_text(f"Findings for {real_range} / ses-01")
    assert any("unexpected subject id" in item for item in violations), violations


# ---------------------------------------------------------------------------
# The opt-in gate still covers the browser captures
# ---------------------------------------------------------------------------


def test_browser_captures_remain_opt_in_and_uncollected() -> None:
    """Moving the self-tests must not have opened the browser lane."""

    from tests.e2e import functional_doc_capture as harness

    # The harness filename does not match ``test_*.py``, so pytest never
    # collects it in the normal lane.
    assert not harness.__name__.rsplit(".", 1)[-1].startswith("test_")
    # And every test that remains in it is still gated.
    marks = harness.pytestmark
    if not isinstance(marks, (list, tuple)):
        marks = [marks]
    assert marks, "the opt-in skip marker must still be applied"
    reasons = [str(mark.kwargs.get("reason", "")) for mark in marks]
    assert any(harness.GATE_ENV in reason for reason in reasons), reasons
