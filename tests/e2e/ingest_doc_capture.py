"""Opt-in, fail-closed documentation capture harness for the DICOM ingest guide.

This module is **not** collected by the normal Playwright lane: its filename does
not match ``test_*.py`` and every test additionally skips unless the explicit
opt-in environment variable is set::

    NEUCONN_INGEST_DOC_CAPTURE=1

Run it explicitly. The default staging root is
``/tmp/opencode/ingest-doc-capture``; override it with
``NEUCONN_INGEST_DOC_CAPTURE_OUT`` if you need another location outside the
user home (absolute paths the app displays would otherwise leak an account
name)::

    NEUCONN_INGEST_DOC_CAPTURE=1 python -m pytest tests/e2e/ingest_doc_capture.py -q

``NEUCONN_PROJECTS_CONFIG`` does not have to be exported by the operator. The
``staged`` fixture builds the synthetic project under the staging root, writes
``<staging>/projects.yaml`` and exports ``NEUCONN_PROJECTS_CONFIG`` to that path
before any server is launched; ``assert_controlled_environment`` then requires
the value it reads from ``os.environ`` to resolve inside the staging root. A
pre-existing shell value is replaced by the fixture.

What it does
------------
* Reuses the existing safe-lane helpers from ``tests/e2e/test_ingest_e2e.py`` by
  import (no helper refactor): the same isolated synthetic project builder and
  the same isolated Streamlit/uploader servers on dynamic ports, plus the
  headless Chromium 1920x1080 fixtures from ``tests/e2e/conftest.py``.
* Stages a **synthetic cast only** (``sub-901`` / ``sub-902`` / ``sub-957`` with
  ``SYNTHETIC^PATIENT`` names and no birth dates).
* Captures tightly cropped element regions (never full-page screenshots) into
  the staging output directory. It **never** writes into ``docs/``; promoting a
  staged capture into ``docs/user/workflows/assets/dicom-ingest/`` is a separate,
  deliberate, manual step.
* The last five captures back the task-oriented walkthroughs. They run after
  every other capture and deliberately mutate the staged project (hiding and
  restoring the pending job, and staging a committed second session), so no
  earlier capture ever observes the mutated state.

Fail-closed properties
----------------------
* Nothing is written unless ``NEUCONN_PROJECTS_CONFIG``, ``HOME``/``XDG_*``,
  every registered project root and the output directory all resolve **inside**
  the staging root.
* Nothing is written unless the visible text, the control values and the
  identifying attributes inside the captured region pass the identifier scan:
  subject IDs, session IDs and DICOM patient names must be in the synthetic
  allowlist, and e-mail addresses, user-home paths, tokens, birth dates and
  hospital-style identifiers are rejected outright.
* The staging root is only cleaned when it carries the harness ownership
  marker; a non-empty operator directory is refused and left untouched.
* Screenshot errors are never swallowed: any capture failure propagates.
* Deliberate negative self-tests prove that an uncontrolled environment and an
  unexpected identifier each abort **without writing**.

Known limitation: the identifier scan reads DOM text, control values and
identifying attributes. Streamlit dataframes are drawn on a canvas and therefore
contribute none of those, so any identifier inside a dataframe is covered by the
manual pixel review recorded in the capture manifest rather than by the
automatic scan.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "neuconn_app") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from tests.e2e.test_ingest_e2e import (  # noqa: E402
    _make_project,
    _start_isolated_app,
    _start_isolated_uploader,
)

# ---------------------------------------------------------------------------
# Opt-in gate, staging location and budgets
# ---------------------------------------------------------------------------

GATE_ENV = "NEUCONN_INGEST_DOC_CAPTURE"
OUTPUT_ENV = "NEUCONN_INGEST_DOC_CAPTURE_OUT"
DEFAULT_OUTPUT = Path("/tmp/opencode/ingest-doc-capture")
#: Written into the staging root so a later run can tell that the directory
#: is harness-owned and may be cleaned.
OWNERSHIP_MARKER = "ingest-doc-capture-staging.json"

#: Layout/size budgets shared with the static documentation tests.
MAX_WIDTH = 900
MIN_WIDTH = 200
#: The Streamlit header (Deploy button, main menu) overlays the top of the
#: viewport; a crop must never include it.
_HEADER_GUARD = 64
MAX_BYTES_PER_IMAGE = 300_000
MAX_TOTAL_BYTES = 12_000_000
#: Left margin added to a crop whose leading text would otherwise sit flush
#: against the image border. The right edge is unchanged, so the text-cut guard
#: is not affected; see :func:`_pad_box`.
LEFT_PADDING = 16

#: The only identifiers that may ever appear inside a captured region.
ALLOWED_SUBJECTS = frozenset({"sub-901", "sub-902", "sub-957"})
ALLOWED_SESSIONS = frozenset({"ses-01", "ses-02"})
ALLOWED_NAMES = frozenset({"SYNTHETIC^PATIENT^A", "SYNTHETIC^PATIENT^B"})
PROJECT_LABEL = "Longevity (synthetic demo)"

SUBJECT_RE = re.compile(r"\bsub-[0-9]{1,4}\b")
SESSION_RE = re.compile(r"\bses-[0-9]{1,4}\b")
DICOM_NAME_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:\^[A-Z0-9]+)+\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
USER_HOME_RE = re.compile(
    r"(?:/home/|/Users/)[A-Za-z0-9._-]+/"
    r"|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+[\\/]"
)
HOSPITAL_ID_RE = re.compile(r"\b[A-Z]{2}\d{6}\b")
#: High-entropy token-like strings only: a long run that mixes upper case,
#: lower case and digits. Timestamped path segments (all lower case hex plus
#: digits) are not tokens and must not be rejected.
TOKEN_RE = re.compile(
    r"\b(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*\d)"
    r"[A-Za-z0-9_-]{40,}\b"
)
#: A birth-date *value* near a birth-date label. The field name alone (for
#: example the read-only "PatientBirthDate" comparison row) is not a finding.
BIRTH_RE = re.compile(
    r"(?i)(?:birth[_ ]?date|date[_ ]?of[_ ]?birth|\bdob\b)[^\n]{0,20}?"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
)

pytestmark = pytest.mark.skipif(
    os.environ.get(GATE_ENV) != "1",
    reason=(
        f"opt-in documentation capture; set {GATE_ENV}=1 and run "
        "tests/e2e/ingest_doc_capture.py explicitly"
    ),
)


class CaptureGuardError(RuntimeError):
    """Raised when a fail-closed guard refuses to write a capture."""


class CaptureLayoutError(RuntimeError):
    """Raised when a requested region cannot be captured within the budgets."""


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _resolve_staging_root() -> Path:
    raw = os.environ.get(OUTPUT_ENV, "").strip()
    root = Path(raw).expanduser() if raw else DEFAULT_OUTPUT
    root = root.resolve()
    forbidden = (
        REPO_ROOT,
        REPO_ROOT / "docs",
        REPO_ROOT / "bids",
        REPO_ROOT / "derivatives",
        REPO_ROOT / "dicom",
        REPO_ROOT / "loneliness",
        REPO_ROOT / "neuconn_app",
    )
    for candidate in forbidden:
        if root == candidate or _is_within(root, candidate):
            raise CaptureGuardError(
                f"staging root {root} must not live inside {candidate}"
            )
    if USER_HOME_RE.search(root.as_posix() + "/") or USER_HOME_RE.search(
        str(root) + "/"
    ):
        raise CaptureGuardError(
            "staging root is inside a user home directory, so absolute paths "
            "shown by the app would leak the account name. Set "
            f"{OUTPUT_ENV} to a directory outside the home directory."
        )
    return root


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def _registry_paths(registry: Path) -> dict[str, str]:
    """Return every filesystem path declared by the synthetic projects registry."""

    import yaml

    data = yaml.safe_load(registry.read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}
    for project_id, project in (data.get("projects") or {}).items():
        for key in (
            "root",
            "config",
            "bids_dir",
            "dicom_dir",
            "ingest_dir",
            "archive_dir",
            "rules",
        ):
            value = (project or {}).get(key)
            if value:
                out[f"{project_id}.{key}"] = str(value)
    auth = data.get("auth") or {}
    if auth.get("users_file"):
        out["auth.users_file"] = str(auth["users_file"])
    return out


def assert_controlled_environment(
    staging_root: Path,
    *,
    registry: Path,
    server_env: dict[str, str],
    output_dir: Path,
) -> None:
    """Fail closed unless every relevant root is inside the staging root."""

    problems: list[str] = []
    if not _is_within(registry, staging_root):
        problems.append("projects registry is outside the staging root")
    if not _is_within(output_dir, staging_root):
        problems.append("output directory is outside the staging root")

    env_registry = os.environ.get("NEUCONN_PROJECTS_CONFIG", "")
    if not env_registry or not _is_within(Path(env_registry), staging_root):
        problems.append("NEUCONN_PROJECTS_CONFIG is not inside the staging root")

    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        value = server_env.get(key, "")
        if not value or not _is_within(Path(value), staging_root):
            problems.append(f"server {key} is not inside the staging root")

    for key, value in sorted(_registry_paths(registry).items()):
        if not _is_within(Path(value), staging_root):
            problems.append(f"registry path {key} is outside the staging root")

    if problems:
        raise CaptureGuardError(
            "uncontrolled capture environment: " + "; ".join(sorted(problems))
        )


def scan_region_text(text: str) -> list[str]:
    """Return every identifier violation found in the visible region text."""

    violations: list[str] = []
    for match in sorted(set(SUBJECT_RE.findall(text))):
        if match not in ALLOWED_SUBJECTS:
            violations.append(f"unexpected subject id {match}")
    for match in sorted(set(SESSION_RE.findall(text))):
        if match not in ALLOWED_SESSIONS:
            violations.append(f"unexpected session id {match}")
    for match in sorted(set(DICOM_NAME_RE.findall(text))):
        if match not in ALLOWED_NAMES:
            violations.append(f"unexpected DICOM patient name {match}")
    for label, pattern in (
        ("e-mail address", EMAIL_RE),
        ("user home path", USER_HOME_RE),
        ("hospital-style identifier", HOSPITAL_ID_RE),
        ("token-like string", TOKEN_RE),
        ("birth date", BIRTH_RE),
    ):
        match = pattern.search(text)
        if match:
            violations.append(f"{label}: {match.group(0)[:60]!r}")
    return violations


# ---------------------------------------------------------------------------
# Region helpers
# ---------------------------------------------------------------------------

_REGION_TEXT_JS = """
(args) => {
  const {x, y, width, height} = args;
  const out = [];
  const overflow = [];
  let maxRight = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const value = node.nodeValue;
    if (!value || !value.trim()) continue;
    const host = node.parentElement;
    if (!host) continue;
    // Collapsed Streamlit expanders keep their content in the DOM. Only text
    // that is actually rendered may be scanned, otherwise a hidden caption
    // could reject a crop that never shows it.
    const visible = host.checkVisibility
      ? host.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      : true;
    if (!visible) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    let hit = false;
    for (const rect of range.getClientRects()) {
      if (rect.width === 0 || rect.height === 0) continue;
      if (rect.right > x && rect.left < x + width &&
          rect.bottom > y && rect.top < y + height) {
        hit = true;
        if (rect.right > maxRight) maxRight = rect.right;
        if (rect.right > x + width + 1 && overflow.length < 5) {
          overflow.push(value.trim().slice(0, 80));
        }
      }
    }
    if (hit) out.push(value.trim());
  }
  // Control values and identifying attributes are not text nodes, so they are
  // collected separately. Password values are never read.
  const controls = document.querySelectorAll(
    'input, textarea, select, [title], [alt], [value], [placeholder]'
  );
  for (const el of controls) {
    const shown = el.checkVisibility
      ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      : true;
    if (!shown) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    if (!(rect.right > x && rect.left < x + width &&
          rect.bottom > y && rect.top < y + height)) continue;
    const bits = [];
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
      if ((el.type || '').toLowerCase() !== 'password') bits.push(el.value || '');
    } else if (el.tagName === 'SELECT') {
      const option = el.options[el.selectedIndex];
      if (option) bits.push(option.textContent || '');
    }
    for (const attr of ['title', 'alt', 'value', 'placeholder']) {
      const attrValue = el.getAttribute(attr);
      if (attrValue) bits.push(attrValue);
    }
    const text = bits.filter(Boolean).join(' ').trim();
    if (text) out.push(text);
  }
  return {text: out.join('\\n'), maxRight: maxRight, overflow: overflow};
}
"""


def _bounding_box(locator: Any) -> dict[str, float] | None:
    target = getattr(locator, "first", locator)
    return target.bounding_box()


def _union_box(locators: Sequence[Any]) -> dict[str, float]:
    boxes = [box for box in (_bounding_box(item) for item in locators) if box]
    if not boxes:
        raise CaptureLayoutError("no visible element matched the requested region")
    left = min(box["x"] for box in boxes)
    top = min(box["y"] for box in boxes)
    right = max(box["x"] + box["width"] for box in boxes)
    bottom = max(box["y"] + box["height"] for box in boxes)
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise CaptureLayoutError(f"{path} is not a PNG file")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


@dataclass
class CaptureRecord:
    capture_id: str
    filename: str
    path: Path
    sha256: str
    bytes: int
    width: int
    height: int
    clipped_horizontally: bool
    region_text: str


@dataclass
class CaptureSession:
    staging_root: Path
    output_dir: Path
    report_path: Path
    records: list[CaptureRecord] = field(default_factory=list)

    def add(self, record: CaptureRecord) -> CaptureRecord:
        self.records.append(record)
        self.report_path.write_text(
            json.dumps(
                [
                    {
                        "capture_id": item.capture_id,
                        "filename": item.filename,
                        "sha256": item.sha256,
                        "bytes": item.bytes,
                        "width": item.width,
                        "height": item.height,
                        "clipped_horizontally": item.clipped_horizontally,
                        "region_text": item.region_text,
                    }
                    for item in self.records
                ],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return record


def _scroll_region(page: Any, locators: Sequence[Any]) -> dict[str, float]:
    """Scroll so the whole region fits inside the 1920x1080 viewport.

    Streamlit scrolls inside its own container, so ``full_page`` screenshots do
    not expand the viewport and Playwright clamps a clip to the viewport. The
    region must therefore be fully visible before it is measured.
    """

    first = locators[0]
    last = locators[-1]
    if not hasattr(first, "evaluate"):
        return _union_box(locators)

    viewport = page.viewport_size or {"width": 1920, "height": 1080}
    first.evaluate("el => el.scrollIntoView({block: 'center', inline: 'nearest'})")
    page.wait_for_timeout(150)
    box = _union_box(locators)
    if box["y"] + box["height"] > viewport["height"]:
        last.evaluate("el => el.scrollIntoView({block: 'end', inline: 'nearest'})")
        page.wait_for_timeout(150)
        box = _union_box(locators)
    if box["y"] < _HEADER_GUARD:
        page.evaluate(
            """([el, dy]) => {
                let node = el;
                while (node && node !== document.body) {
                    if (node.scrollHeight > node.clientHeight + 1) {
                        node.scrollTop += dy;
                        return true;
                    }
                    node = node.parentElement;
                }
                window.scrollBy(0, dy);
                return false;
            }""",
            [first.element_handle(), _HEADER_GUARD - box["y"] + 8],
        )
        page.wait_for_timeout(200)
        box = _union_box(locators)
    return box


def _apply_limits(box: dict[str, float], max_width: int) -> dict[str, float]:
    """Clip to the width budget and keep the crop below the app header.

    Cropping is the normal case: the app uses a wide layout, so most elements
    span the full main column while their text is short and left-aligned. The
    text-cut guard in :func:`capture` is the real readability gate.
    """

    if box["width"] > max_width:
        box = {**box, "width": float(max_width)}
    if box["y"] < _HEADER_GUARD:
        # scrollIntoView can leave a sub-pixel overhang; clamp to the guard.
        box = {
            **box,
            "y": float(_HEADER_GUARD),
            "height": box["height"] + box["y"] - _HEADER_GUARD,
        }
    return box


def _pad_box(box: dict[str, float], pad_left: float) -> dict[str, float]:
    """Extend a box to the left without moving its right edge.

    A crop that starts exactly at an element's left edge leaves its leading
    text flush against the image border. Padding left keeps the same right edge,
    so the text-cut guard behaves exactly as it does without padding.
    """

    if pad_left <= 0:
        return box
    right = box["x"] + box["width"]
    x = max(0.0, box["x"] - pad_left)
    return {**box, "x": x, "width": right - x}


def capture(
    page: Any,
    session: CaptureSession,
    *,
    capture_id: str,
    filename: str,
    locators: Sequence[Any],
    server_env: dict[str, str],
    registry: Path,
    max_width: int = MAX_WIDTH,
    width_exception: str = "",
    box_override: Any = None,
    pad_left: float = 0.0,
) -> CaptureRecord:
    """Capture one tightly cropped region after every guard has passed.

    ``box_override`` is an optional callable returning an explicit crop box. It
    is used for halves of a wide canvas table, where cropping cannot shrink the
    text and the only legible option is to split the table.

    ``pad_left`` extends the crop to the left by that many pixels so leading
    text is not flush against the image border. The right edge is unchanged, so
    the text-cut guard is unaffected.
    """

    scrolled = _pad_box(_scroll_region(page, locators), pad_left)
    box = _apply_limits(
        box_override() if box_override is not None else scrolled,
        max_width + int(pad_left),
    )
    clipped = scrolled["width"] > max_width + int(pad_left)
    if box["width"] < MIN_WIDTH:
        raise CaptureLayoutError(
            f"{capture_id}: region is only {box['width']:.0f}px wide; "
            "choose a wider element range"
        )
    viewport = page.viewport_size or {"width": 1920, "height": 1080}
    if box["height"] > viewport["height"]:
        raise CaptureLayoutError(
            f"{capture_id}: region is {box['height']:.0f}px tall and does not fit "
            "the 1920x1080 viewport; split it into smaller captures"
        )
    if box["y"] < _HEADER_GUARD - 3:
        raise CaptureLayoutError(
            f"{capture_id}: region starts at y={box['y']:.1f}, inside the app header"
        )
    if box["y"] + box["height"] > viewport["height"] + 1:
        raise CaptureLayoutError(
            f"{capture_id}: region y={box['y']:.0f}..{box['y'] + box['height']:.0f} "
            f"does not fit the {viewport['height']}px viewport after scrolling"
        )

    region = page.evaluate(_REGION_TEXT_JS, box)
    region_text = region.get("text", "")
    if region.get("maxRight", 0) > box["x"] + box["width"] + 1:
        overflow = region.get("overflow", [])
        raise CaptureLayoutError(
            f"{capture_id}: visible text extends to x={region['maxRight']:.0f} but the "
            f"crop ends at x={box['x'] + box['width']:.0f}; narrow the region or widen "
            f"the capture. Offending text: {overflow[:3]}; box={box}"
        )
    violations = scan_region_text(region_text or "")
    if violations:
        raise CaptureGuardError(
            f"{capture_id}: identifier scan rejected the region: "
            + "; ".join(violations)
        )

    assert_controlled_environment(
        session.staging_root,
        registry=registry,
        server_env=server_env,
        output_dir=session.output_dir,
    )

    # Re-measure immediately before writing: a Streamlit rerun between the
    # measurement and the screenshot would silently capture the wrong pixels.
    fresh = _apply_limits(
        _pad_box(
            box_override() if box_override is not None else _union_box(locators),
            pad_left,
        ),
        max_width + int(pad_left),
    )
    if (
        abs(fresh["x"] - box["x"]) > 1
        or abs(fresh["y"] - box["y"]) > 1
        or abs(fresh["width"] - box["width"]) > 1
        or abs(fresh["height"] - box["height"]) > 1
    ):
        raise CaptureLayoutError(
            f"{capture_id}: the region moved before the screenshot was taken "
            f"(measured {box}, re-measured {fresh})"
        )

    target = session.output_dir / filename
    if target.exists():
        raise CaptureGuardError(
            f"{capture_id}: {target} already exists; captures are never overwritten"
        )
    page.screenshot(
        path=str(target),
        clip=box,
        animations="disabled",
        caret="hide",
        scale="css",
    )
    if not target.is_file():
        raise RuntimeError(f"screenshot was not written: {target}")
    if target.stat().st_size <= 0:
        raise RuntimeError(f"screenshot is empty (0 bytes): {target}")
    width, height = _png_size(target)
    record = CaptureRecord(
        capture_id=capture_id,
        filename=filename,
        path=target,
        sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
        bytes=target.stat().st_size,
        width=width,
        height=height,
        clipped_horizontally=clipped,
        region_text=region_text or "",
    )
    return session.add(record)


# ---------------------------------------------------------------------------
# Page interaction helpers
# ---------------------------------------------------------------------------


def _disable_animations(page: Any) -> None:
    page.add_style_tag(
        content=(
            "*,*::before,*::after{animation-duration:0s !important;"
            "animation-delay:0s !important;transition-duration:0s !important;"
            "transition-delay:0s !important;scroll-behavior:auto !important;}"
        )
    )


def _settle(page: Any, timeout: float = 30_000) -> None:
    """Park the pointer, then wait until Streamlit finished rendering.

    Parking first matters: a pointer left over a control keeps its help tooltip
    open, and the tooltip can overlay the region about to be captured. Parking
    before the wait also means any hover-triggered re-render completes before
    the caller builds its locators.
    """

    if hasattr(page, "mouse"):
        page.mouse.move(2, 2)
        page.wait_for_timeout(200)
    page.wait_for_load_state("networkidle")
    page.wait_for_function(
        """() => {
            if (document.querySelectorAll('[data-stale="true"]').length > 0) return false;
            const status = document.querySelector('[data-testid="stStatusWidget"]');
            if (status && /Running|Computing|Building/i.test(status.innerText || '')) {
                return false;
            }
            const images = Array.from(document.images || []);
            if (images.some((img) => !img.complete)) return false;
            return document.readyState === 'complete';
        }""",
        timeout=timeout,
    )
    page.wait_for_timeout(350)
    _disable_animations(page)


def _sign_in(page: Any, base_url: str, user: str, password: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=PROJECT_LABEL).click()
    page.locator('input[type="text"]').first.fill(user)
    page.locator('input[type="password"]').first.fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.locator('[data-testid="stSidebar"]').get_by_text(
        "Data Ingest", exact=False
    ).wait_for(timeout=30_000)
    _settle(page)


def _open_ingest_page(page: Any, option: str) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(400)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=option).click()
    _settle(page)


def _containers(page: Any):
    return page.locator('[data-testid="stElementContainer"]')


def _region(page: Any, first_text: str, last_text: str) -> list[Any]:
    """Element containers from the first marker up to and including the last."""

    containers = _containers(page)
    start = end = None
    count = containers.count()
    for index in range(count):
        text = containers.nth(index).inner_text()
        if start is None and first_text in text:
            start = index
        if start is not None and last_text in text:
            end = index
            break
    if start is None or end is None:
        raise CaptureLayoutError(
            f"could not locate the region between {first_text!r} and {last_text!r}"
        )
    return [containers.nth(index) for index in range(start, end + 1)]


def _half(locators: Sequence[Any], part: str):
    """Return a callable producing the left or right half of the union box."""

    def compute() -> dict[str, float]:
        box = _union_box(locators)
        half = box["width"] / 2
        if part == "left":
            return {**box, "width": half}
        return {
            "x": box["x"] + half,
            "y": box["y"],
            "width": half,
            "height": box["height"],
        }

    return compute


def _bordered(page: Any, text: str):
    """The bordered container (issue row, panel) whose text contains *text*."""

    return page.locator('[data-testid="stVerticalBlockBorderWrapper"]').filter(
        has_text=text
    )


# ---------------------------------------------------------------------------
# Synthetic staging
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _tiny_preview(path: Path) -> str:
    """Write a clearly synthetic, non-anatomical preview strip."""

    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(7)
    tile = np.linspace(0, 255, 48, dtype=np.uint8)
    panel = np.tile(tile, (48, 1))
    noise = rng.integers(0, 24, size=(48, 48), dtype=np.uint8)
    panel = np.clip(panel.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    strip = np.concatenate([panel, panel[:, ::-1], panel], axis=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(strip, mode="L").save(path, format="PNG")
    return str(path)


def _stage_project(staging: Path) -> dict[str, Any]:
    """Build the synthetic project, cast, BIDS sessions and ingest jobs."""

    import nibabel as nib
    import numpy as np
    from utils.ingest_jobs import create_job, update_job
    from utils.projects import get_project

    _make_project(staging)
    registry = staging / "projects.yaml"
    registry.write_text(
        registry.read_text(encoding="utf-8").replace(
            'label: "Ingest E2E"', f'label: "{PROJECT_LABEL}"'
        ),
        encoding="utf-8",
    )

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\tgroup\nsub-901\tControl\nsub-902\tWalking\nsub-957\tControl\n",
        encoding="utf-8",
    )

    # --- committed session with a physical BIDS directory (sub-901 / ses-01)
    anat = project.bids_dir / "sub-901" / "ses-01" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    t1 = anat / "sub-901_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4)), str(t1)
    )
    _write_json(
        t1.with_suffix("").with_suffix(".json"),
        {"SeriesNumber": 6, "SeriesDescription": "t1_mprage"},
    )
    committed = create_job(project, "sub-901", "ses-01", "admin", "inbox")
    update_job(committed, status="committed", created_at="2020-01-01T00:00:00")
    _write_json(
        committed / "t1_identity.json",
        {
            "status": "warn",
            "code": "identity_t1_warn",
            "best_score": 1.1,
            "threshold_pass": 1.12,
            "threshold_warn": 1.08,
            "reason": "Inspect the registered overlay.",
            "pairs": [],
        },
    )
    _write_json(
        committed / "series.json",
        {"mapping_summary": {"missing": {}, "extra": {}}, "series": []},
    )

    # --- pending review job used by the normal path (sub-901 / ses-02)
    pending = create_job(project, "sub-901", "ses-02", "ra1", "inbox")
    update_job(pending, status="review_ready")
    preview = _tiny_preview(pending / "previews" / "series-001.png")
    _write_json(
        pending / "series.json",
        {
            "mapping_summary": {"missing": {}, "extra": {}, "expected_ok": True},
            "series": [
                {
                    "series_uid": "series-001",
                    "series_number": 6,
                    "description": "t1_mprage_sag_p4_0.9iso",
                    "modality": "MR",
                    "dicom_count": 176,
                    "identity_hash": "identity-main",
                    "patient_name": "SYNTHETIC^PATIENT^A",
                    "primary_output": {"preview_png": preview},
                    "mapping": {
                        "action": "include",
                        "label": "T1w",
                        "suffix": "T1w",
                        "rule_id": "t1w",
                        "target_path": "sub-901/ses-02/anat/sub-901_ses-02_run-01_T1w",
                    },
                },
                {
                    "series_uid": "series-002",
                    "series_number": 14,
                    "description": "t2_space_sag_iso_p4_2X2",
                    "modality": "MR",
                    "dicom_count": 192,
                    "identity_hash": "identity-main",
                    "patient_name": "SYNTHETIC^PATIENT^A",
                    "primary_output": {},
                    "mapping": {
                        "action": "review",
                        "label": "T2w",
                        "suffix": "T2w",
                        "rule_id": "t2w",
                        "target_path": "sub-901/ses-02/anat/sub-901_ses-02_T2w",
                        "reason": "Automatic mapping needs a reviewer decision.",
                    },
                },
            ],
        },
    )
    _write_json(
        pending / "data_checks.json",
        {
            "status": "pass",
            "subject_id_match": True,
            "patient_identity_count": 1,
            "study_uid_count": 1,
        },
    )
    _write_json(
        pending / "t1_identity.json",
        {
            "status": "warn",
            "code": "identity_t1_warn",
            "best_score": 1.1,
            "threshold_pass": 1.12,
            "threshold_warn": 1.08,
            "reason": "NMI 1.10 is inside the warning band; inspect the overlay.",
            "pairs": [],
        },
    )
    _write_json(
        pending / "within_session_identity.json",
        {
            "status": "computed",
            "pairs": [
                {
                    "kind": "same_modality",
                    "modality": "T1w",
                    "candidate_series": 6,
                    "reference_series": 10,
                    "candidate_description": "t1_mprage_sag_p4_0.9iso",
                    "reference_description": "t1_mprage_sag_p4_0.9iso",
                    "score": 1.55,
                    "status": "computed",
                }
            ],
        },
    )

    # --- mixed-participant job (sub-902 / ses-01) with a protocol gap
    mixed = create_job(project, "sub-902", "ses-01", "ra1", "inbox")
    update_job(mixed, status="review_ready")
    mixed_preview = _tiny_preview(mixed / "previews" / "series-001.png")
    _write_json(
        mixed / "series.json",
        {
            "mapping_summary": {"missing": {"T1w": 1}, "extra": {}},
            "series": [
                {
                    "series_uid": "series-001",
                    "series_number": 6,
                    "description": "t1_mprage_sag_p4_0.9iso",
                    "modality": "MR",
                    "dicom_count": 176,
                    "identity_hash": "identity-main",
                    "patient_name": "SYNTHETIC^PATIENT^A",
                    "primary_output": {"preview_png": mixed_preview},
                    "mapping": {
                        "action": "include",
                        "label": "T1w",
                        "suffix": "T1w",
                        "rule_id": "t1w",
                        "target_path": "sub-902/ses-01/anat/sub-902_ses-01_run-01_T1w",
                    },
                },
                {
                    "series_uid": "series-002",
                    "series_number": 45,
                    "description": "ep2d_diff_acc6_1sh",
                    "modality": "MR",
                    "dicom_count": 74,
                    "identity_hash": "identity-other",
                    "patient_name": "SYNTHETIC^PATIENT^B",
                    "primary_output": {},
                    "mapping": {
                        "action": "include",
                        "label": "dwi",
                        "suffix": "dwi",
                        "rule_id": "dwi",
                        "target_path": "sub-902/ses-01/dwi/sub-902_ses-01_run-01_dwi",
                    },
                },
                {
                    "series_uid": "series-003",
                    "series_number": 52,
                    "description": "ep2d_bold_rest",
                    "modality": "MR",
                    "dicom_count": 0,
                    "identity_hash": "identity-main",
                    "patient_name": "SYNTHETIC^PATIENT^A",
                    "conversion_error": "dcm2niix reported no output for this series.",
                    "primary_output": {},
                    "mapping": {
                        "action": "review",
                        "label": "task-rest_bold",
                        "suffix": "bold",
                        "rule_id": "bold_rest",
                        "target_path": "",
                    },
                },
            ],
        },
    )
    _write_json(
        mixed / "data_checks.json",
        {
            "status": "fail",
            "patient_identity_count": 2,
            "subject_id_match": False,
            "study_uid_count": 2,
        },
    )
    _write_json(mixed / "t1_identity.json", {"status": "not_applicable", "pairs": []})

    # --- BIDS-only historical session (sub-957 / ses-01): no ingest job at all
    hist = project.bids_dir / "sub-957" / "ses-01" / "anat"
    hist.mkdir(parents=True, exist_ok=True)
    hist_t1 = hist / "sub-957_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4)), str(hist_t1)
    )
    _write_json(
        hist_t1.with_suffix("").with_suffix(".json"),
        {"SeriesNumber": 6, "SeriesDescription": "t1_mprage"},
    )

    # --- one not-expected override (sub-957 / ses-02) in the documented format
    qc = project.bids_dir.parent / "derivatives" / "qc"
    qc.mkdir(parents=True, exist_ok=True)
    (qc / "session_status.tsv").write_text(
        "participant_id\tsession_id\tstatus\tnotes\n"
        "sub-957\tses-02\tnot_expected\t"
        "Synthetic demo: no follow-up acquisition is planned.\n",
        encoding="utf-8",
    )

    # --- one shared-inbox item that is deliberately not a sub-*/ses-* pair
    inbox_item = Path(project.dicom_dir) / "session-export-01"
    inbox_item.mkdir(parents=True, exist_ok=True)
    (inbox_item / "one.dcm").write_bytes(b"1234")
    (inbox_item / "two.dcm").write_bytes(b"5678")

    # --- one derivative that still references the committed sub-901 / ses-01
    #     session, so the uncommit / replacement guards can be shown blocked.
    deriv = (
        Path(project.root)
        / "derivatives"
        / "preprocessing"
        / "sub-901"
        / "ses-01"
        / "anat"
    )
    deriv.mkdir(parents=True, exist_ok=True)
    nib.save(
        nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4)),
        str(deriv / "sub-901_ses-01_run-01_T1w.nii.gz"),
    )

    return {
        "project": project,
        "registry": registry,
        "pending_job": pending,
        "mixed_job": mixed,
        "committed_job": committed,
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def prepare_staging(root: Path) -> None:
    """Create the staging root, refusing to delete a directory we do not own.

    Only a directory that already carries :data:`OWNERSHIP_MARKER` is cleaned,
    and even then only its direct children are removed. A non-empty directory
    without the marker is an operator directory and is left untouched.
    """

    if root.exists():
        if not root.is_dir():
            raise CaptureGuardError(f"staging root {root} is not a directory")
        marker = root / OWNERSHIP_MARKER
        children = [item for item in root.iterdir() if item.name != OWNERSHIP_MARKER]
        if children and not marker.is_file():
            raise CaptureGuardError(
                f"{root} is not empty and carries no {OWNERSHIP_MARKER} ownership "
                "marker; refusing to delete a directory this harness did not create"
            )
        for child in children:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    root.mkdir(parents=True, exist_ok=True)
    (root / OWNERSHIP_MARKER).write_text(
        json.dumps({"owner": "tests/e2e/ingest_doc_capture.py"}, indent=2) + "\n",
        encoding="utf-8",
    )


@pytest.fixture(scope="session")
def capture_session() -> CaptureSession:
    staging = _resolve_staging_root()
    prepare_staging(staging)
    output_dir = staging / "captures"
    output_dir.mkdir(parents=True, exist_ok=True)
    return CaptureSession(
        staging_root=staging,
        output_dir=output_dir,
        report_path=staging / "capture-report.json",
    )


@pytest.fixture(scope="session")
def staged(capture_session: CaptureSession) -> dict[str, Any]:
    return _stage_project(capture_session.staging_root)


@pytest.fixture(scope="session")
def app_server(capture_session: CaptureSession, staged: dict[str, Any]):
    with _start_isolated_app(capture_session.staging_root) as base_url:
        yield base_url


@pytest.fixture(scope="session")
def uploader_server(capture_session: CaptureSession, staged: dict[str, Any]):
    from utils.uploader_auth import create_token

    token = create_token(staged["project"], "ra1", batch=True)
    with _start_isolated_uploader(capture_session.staging_root) as base_url:
        yield f"{base_url}/#token={token}"


@pytest.fixture(scope="session")
def server_env(capture_session: CaptureSession) -> dict[str, str]:
    from tests.e2e import conftest as cf

    return cf.isolated_env(capture_session.staging_root)


def _registry(capture_session: CaptureSession) -> Path:
    return capture_session.staging_root / "projects.yaml"


# ---------------------------------------------------------------------------
# Deliberate negative self-tests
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


def test_negative_uncontrolled_environment_aborts_without_writing(
    capture_session: CaptureSession,
) -> None:
    outside = capture_session.staging_root.parent / "outside"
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
    before = sorted(p.name for p in capture_session.output_dir.iterdir())
    with pytest.raises(CaptureGuardError):
        assert_controlled_environment(
            capture_session.staging_root,
            registry=fake_registry,
            server_env=env,
            output_dir=capture_session.output_dir,
        )
    assert sorted(p.name for p in capture_session.output_dir.iterdir()) == before


def test_negative_unexpected_identifier_aborts_without_writing(
    capture_session: CaptureSession,
) -> None:
    unexpected = "sub-" + "7" + "77"
    page = _FakePage(f"Review & Commit {unexpected} / ses-01")
    locator = _FakeLocator({"x": 10.0, "y": 200.0, "width": 600.0, "height": 200.0})
    before = sorted(p.name for p in capture_session.output_dir.iterdir())
    with pytest.raises(CaptureGuardError):
        capture(
            page,
            capture_session,
            capture_id="negative-identifier",
            filename="negative-identifier.png",
            locators=[locator],
            server_env={},
            registry=_registry(capture_session),
        )
    assert sorted(p.name for p in capture_session.output_dir.iterdir()) == before
    assert page.screenshots == []


def test_negative_foreign_directory_is_preserved(tmp_path: Path) -> None:
    """An operator directory without the ownership marker is never deleted."""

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


def test_negative_text_cut_aborts_without_writing(
    capture_session: CaptureSession,
) -> None:
    page = _FakePage("Dashboard", box_right=1800.0)
    locator = _FakeLocator({"x": 10.0, "y": 200.0, "width": 1600.0, "height": 200.0})
    before = sorted(p.name for p in capture_session.output_dir.iterdir())
    with pytest.raises(CaptureLayoutError):
        capture(
            page,
            capture_session,
            capture_id="negative-width",
            filename="negative-width.png",
            locators=[locator],
            server_env={},
            registry=_registry(capture_session),
        )
    assert sorted(p.name for p in capture_session.output_dir.iterdir()) == before
    assert page.screenshots == []


# ---------------------------------------------------------------------------
# Captures
# ---------------------------------------------------------------------------


def _shot(page, capture_session, server_env, capture_id, locators, **kwargs):
    return capture(
        page,
        capture_session,
        capture_id=capture_id,
        filename=f"{capture_id}.png",
        locators=locators,
        server_env=server_env,
        registry=_registry(capture_session),
        **kwargs,
    )


def _main(page):
    """Element containers inside the main view (never the sidebar)."""

    return page.locator(
        '[data-testid="stMainBlockContainer"] [data-testid="stElementContainer"]'
    )


def _region_main(page, first_text: str, last_text: str) -> list[Any]:
    """Main-view element containers from the first marker to the last."""

    containers = _main(page)
    start = end = None
    count = containers.count()
    for index in range(count):
        text = containers.nth(index).inner_text()
        if start is None and first_text in text:
            start = index
        if start is not None and last_text in text:
            end = index
            break
    if start is None or end is None:
        raise CaptureLayoutError(
            f"could not locate the region between {first_text!r} and {last_text!r}"
        )
    return [containers.nth(index) for index in range(start, end + 1)]


def _ra(page, app_server: str) -> None:
    _sign_in(page, app_server, "ra1", "test-password-123")


def _admin(page, app_server: str) -> None:
    _sign_in(page, app_server, "admin", "admin-password-123")


def _dashboard_section(page, name: str) -> None:
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text=name
    ).click()
    _settle(page)


def _issue_columns(page, code: str, pair: str):
    """Return the evidence and action columns of one dashboard issue row."""

    content = (
        page.locator('[data-testid="stColumn"]')
        .filter(has_text=code)
        .filter(has_text=pair)
    )
    if content.count() == 0:
        raise CaptureLayoutError(f"no dashboard issue row reports {code} for {pair}")
    evidence = content.first
    action = evidence.locator(
        'xpath=following-sibling::*[@data-testid="stColumn"][1]'
    )
    if action.count() == 0:
        raise CaptureLayoutError(f"no action column found for {code} / {pair}")
    return evidence, action.first


def test_capture_01_login_project(page, capture_session, server_env, app_server) -> None:
    page.goto(app_server, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=PROJECT_LABEL).click()
    page.locator('input[type="text"]').first.fill("ra1")
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "01-login-project",
        [page.locator('[data-testid="stForm"]')],
        max_width=1120,
        width_exception=(
            "The sign-in form is centred in a wider column and its inline "
            "guidance caption wraps past 900px; 1120px keeps the project "
            "selector, both fields and the Sign in button intact."
        ),
    )


def test_capture_02_dashboard_header(page, capture_session, server_env, app_server) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _shot(
        page,
        capture_session,
        server_env,
        "02-dashboard-header",
        _region_main(page, "DICOM Ingest —", "Rescan all checks"),
    )


def test_capture_03_dashboard_metrics(page, capture_session, server_env, app_server) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    metrics = page.locator('[data-testid="stMetric"]')
    _shot(
        page,
        capture_session,
        server_env,
        "03-dashboard-metrics",
        [metrics.nth(0), metrics.nth(1)],
    )


def test_capture_04_dashboard_missing_session(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    evidence, _action = _issue_columns(page, "session_missing", "sub-902 / ses-02")
    _shot(
        page,
        capture_session,
        server_env,
        "04-dashboard-missing-session",
        [evidence],
    )


def test_capture_05_dashboard_missing_session_actions(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _evidence, action = _issue_columns(page, "session_missing", "sub-902 / ses-02")
    _shot(
        page,
        capture_session,
        server_env,
        "05-dashboard-missing-session-actions",
        [action],
    )


def test_capture_06_dashboard_identity_issue(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Identity mismatch")
    evidence, _action = _issue_columns(page, "identity_t1_warn", "sub-901 / ses-01")
    _shot(
        page,
        capture_session,
        server_env,
        "06-dashboard-identity-issue",
        [evidence],
    )


def test_capture_07_dashboard_identity_actions(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Identity mismatch")
    _evidence, action = _issue_columns(page, "identity_t1_warn", "sub-901 / ses-01")
    _shot(
        page,
        capture_session,
        server_env,
        "07-dashboard-identity-actions",
        [action],
    )


def _stage_participant_import(page) -> None:
    page.get_by_role("tab", name="CSV / TSV import").click()
    page.get_by_text("Import a participant CSV/TSV", exact=False).wait_for(timeout=30_000)
    page.locator('input[type="file"]').set_input_files(
        {
            "name": "participants.csv",
            "mimeType": "text/csv",
            "buffer": (
                b"participant_id,group,Age,Gender\n"
                b"901,Control,65,F\n902,Walking,64,M\n957,Control,61,F\n"
            ),
        }
    )
    page.get_by_text("Import preview", exact=False).wait_for(timeout=30_000)
    _settle(page)


def test_capture_08a_participants_import_diff_left(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Participants")
    _stage_participant_import(page)
    heading = _main(page).filter(has_text="Import preview").first
    table = page.locator('[data-testid="stDataFrame"]').last
    locators = [heading, table]
    _shot(
        page,
        capture_session,
        server_env,
        "08a-participants-import-diff-left",
        locators,
        box_override=_half(locators, "left"),
    )


def test_capture_08b_participants_import_diff_right(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Participants")
    _stage_participant_import(page)
    table = [page.locator('[data-testid="stDataFrame"]').last]
    _shot(
        page,
        capture_session,
        server_env,
        "08b-participants-import-diff-right",
        table,
        box_override=_half(table, "right"),
    )


def test_capture_08c_participants_import_confirm(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Participants")
    _stage_participant_import(page)
    checkbox = page.locator('[data-testid="stCheckbox"]').filter(
        has_text="I reviewed every added participant"
    )
    if checkbox.count() == 0:
        raise CaptureLayoutError("the import confirmation checkbox was not found")
    _shot(
        page,
        capture_session,
        server_env,
        "08c-participants-import-confirm",
        [checkbox.first],
    )


def test_capture_09_upload_session_buttons(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Upload DICOM")
    wanted = page.get_by_role("button", name=re.compile(r"^ses-0"))
    if wanted.count() == 0:
        raise CaptureLayoutError("no session buttons found")
    labels = [
        page.locator(
            '[data-testid="stMainBlockContainer"] [data-testid="stElementContainer"]'
        )
        .filter(has_text=re.compile(rf"^{name}$"))
        .first
        for name in ("sub-901", "sub-902")
    ]
    _shot(
        page,
        capture_session,
        server_env,
        "09-upload-session-buttons",
        labels + [wanted.nth(index) for index in range(wanted.count())],
    )


def _legend_column(page, index: int):
    legend = page.locator('[data-testid="stExpander"]').filter(
        has_text="Session status legend"
    )
    columns = legend.first.locator('[data-testid="stColumn"]')
    if index >= columns.count():
        raise CaptureLayoutError(f"legend column {index} was not found")
    return [columns.nth(index)]


def test_capture_10a_upload_status_legend_not_uploaded(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Upload DICOM")
    _shot(
        page,
        capture_session,
        server_env,
        "10a-upload-status-legend-not-uploaded",
        _legend_column(page, 0),
    )


def test_capture_10b_upload_status_legend_review(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Upload DICOM")
    _shot(
        page,
        capture_session,
        server_env,
        "10b-upload-status-legend-review",
        _legend_column(page, 1),
    )


def test_capture_10c_upload_status_legend_blocked(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Upload DICOM")
    _shot(
        page,
        capture_session,
        server_env,
        "10c-upload-status-legend-blocked",
        _legend_column(page, 2),
    )


def test_capture_11_upload_data_source(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Upload DICOM")
    _shot(
        page,
        capture_session,
        server_env,
        "11-upload-data-source",
        _region_main(page, "Where is the data?", "Start ingest"),
        max_width=960,
        width_exception=(
            "The browser drop zone is a full-width widget whose own text ends a "
            "few pixels past 900px."
        ),
    )


def test_capture_12_batch_preflight(
    page, capture_session, server_env, uploader_server
) -> None:
    staging = capture_session.staging_root
    batch = staging / "batch"
    valid = batch / "sub-901" / "ses-02"
    valid.mkdir(parents=True, exist_ok=True)
    (valid / "a.dcm").write_bytes(b"1234")
    duplicate = batch / "sub-901" / "ses-01"
    duplicate.mkdir(parents=True, exist_ok=True)
    (duplicate / "b.dcm").write_bytes(b"5678")
    page.goto(uploader_server, wait_until="domcontentloaded")
    page.locator("#folder").set_input_files(str(batch))
    page.get_by_text("Resolve all preflight errors", exact=False).wait_for(timeout=30_000)
    page.wait_for_timeout(500)
    _shot(
        page,
        capture_session,
        server_env,
        "12-batch-preflight",
        [page.locator("#preflight")],
    )


def test_capture_13_review_pair_attempt(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _shot(
        page,
        capture_session,
        server_env,
        "13-review-pair-attempt",
        _region_main(page, "Show sessions", "DICOM PatientName for this upload"),
    )


def test_capture_14_review_identity_evidence(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _shot(
        page,
        capture_session,
        server_env,
        "14-review-identity-evidence",
        _region_main(page, "DICOM data checks", "Best NMI:"),
    )


def test_capture_15_review_series_mapping(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _shot(
        page,
        capture_session,
        server_env,
        "15-review-series-mapping",
        _region_main(page, "Series mapping", "Target filename (without .nii.gz)"),
        max_width=960,
        width_exception=(
            "The BIDS mapping caption inside the expanded series row ends a few "
            "pixels past 900px; 960px keeps the mapping fields readable."
        ),
    )


def test_capture_16_review_commit_gates(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    commit = page.get_by_role("button", name="Commit to BIDS")
    commit.wait_for(timeout=30_000)
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "16-review-commit-gates",
        _region_main(page, "Save mapping decisions", "Commit to BIDS") + [commit],
        max_width=1100,
        width_exception=(
            "The commit gate list and the disabled Commit button are preceded "
            "by guidance captions that wrap past 900px."
        ),
    )


def test_capture_17_committed_queue(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    page.get_by_label("Show sessions").locator("label").filter(
        has_text="Committed"
    ).click()
    _settle(page)
    pair_box = (
        _main(page)
        .filter(has_text="Subject / session")
        .first.locator('[data-testid="stSelectbox"]')
        .first
    )
    pair_box.click()
    page.get_by_role("option", name="sub-901 / ses-01", exact=True).click()
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "17-committed-queue",
        _region_main(page, "Show sessions", "Attempt"),
    )


def test_capture_18_issue_mixed_patients(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Identity mismatch")
    evidence, _action = _issue_columns(
        page, "identity_mixed_patients", "sub-902 / ses-01"
    )
    _shot(
        page,
        capture_session,
        server_env,
        "18-issue-mixed-patients",
        [evidence],
    )


def _open_mixed_job(page) -> None:
    page.get_by_role("button", name="Next ▶").click()
    _settle(page)


def test_capture_19a_issue_foreign_series_row(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_mixed_job(page)
    row = page.locator('[data-testid="stExpander"]').filter(has_text="Series 45")
    if row.count() == 0:
        raise CaptureLayoutError("the foreign series row was not found")
    _shot(
        page,
        capture_session,
        server_env,
        "19a-issue-foreign-series-row",
        [row.first.locator("summary")],
    )


def test_capture_19b_issue_foreign_series_action(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_mixed_job(page)
    row = page.locator('[data-testid="stExpander"]').filter(has_text="Series 45")
    action = row.first.locator('[data-testid="stSelectbox"]').filter(
        has_text="Review action"
    )
    if action.count() == 0:
        raise CaptureLayoutError("the review action control was not found")
    _shot(
        page,
        capture_session,
        server_env,
        "19b-issue-foreign-series-action",
        [action.first],
    )


def test_capture_19c_issue_foreign_series_mapping(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_mixed_job(page)
    _shot(
        page,
        capture_session,
        server_env,
        "19c-issue-foreign-series-mapping",
        _region_main(page, "Reason / notes", "Target filename (without .nii.gz)"),
    )


def test_capture_20a_issue_protocol_finding(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Protocol mismatch")
    evidence, _action = _issue_columns(
        page, "protocol_series_missing", "sub-957 / ses-01"
    )
    _shot(
        page,
        capture_session,
        server_env,
        "20a-issue-protocol-finding",
        [evidence],
    )


def _open_not_expected_panel(page) -> None:
    page.get_by_role("button", name="Not expected (dropout)").first.click()
    page.get_by_text("as not expected", exact=False).wait_for(timeout=30_000)
    _settle(page)


def test_capture_21a_issue_not_expected_header(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _open_not_expected_panel(page)
    _shot(
        page,
        capture_session,
        server_env,
        "21a-issue-not-expected-header",
        _region_main(page, "as not expected", "Use this for dropouts"),
    )


def test_capture_21b_issue_not_expected_controls(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _open_not_expected_panel(page)
    _shot(
        page,
        capture_session,
        server_env,
        "21b-issue-not-expected-controls",
        _region_main(page, "Reason category", "Apply not-expected status"),
    )


def _open_identity_case(page) -> None:
    _dashboard_section(page, "Identity mismatch")
    page.get_by_role("button", name="Open Identity Review").first.click()
    page.get_by_text("Reviewer decision", exact=False).wait_for(timeout=30_000)
    _settle(page)


def test_capture_22_issue_identity_case_header(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _open_identity_case(page)
    _shot(
        page,
        capture_session,
        server_env,
        "22-issue-identity-case-header",
        _region_main(page, "Back to identity queue", "evidence"),
    )


def _fill_identity_note(page) -> None:
    note = page.get_by_label("Evidence and reason (required, at least 10 characters)")
    note.fill("Overlay and scan clock reviewed; metadata mismatch explained.")
    _settle(page)


def test_capture_23a_issue_identity_case_outcomes(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _open_identity_case(page)
    radio = page.locator('[data-testid="stRadio"]').filter(has_text="Choose an outcome")
    if radio.count() == 0:
        raise CaptureLayoutError("the outcome radio was not found")
    _shot(
        page,
        capture_session,
        server_env,
        "23a-issue-identity-case-outcomes",
        [radio.first],
    )


def test_capture_23b_issue_identity_case_note(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _open_identity_case(page)
    _fill_identity_note(page)
    _shot(
        page,
        capture_session,
        server_env,
        "23b-issue-identity-case-note",
        _region_main(page, "Evidence and reason", "Save decision"),
    )


def _open_recovery_preview(page) -> None:
    page.get_by_text("Committed BIDS history", exact=False).first.click()
    _settle(page)
    page.get_by_role("button", name="Preview recovery").first.click()
    page.get_by_role("button", name="Apply recovery").first.wait_for(timeout=30_000)
    _settle(page)


def _recovery_metric(page, label: str):
    metric = page.locator('[data-testid="stMetric"]').filter(has_text=label)
    if metric.count() == 0:
        raise CaptureLayoutError(f"recovery metric {label!r} was not found")
    return metric.first


def test_capture_24a_issue_recovery_session(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_recovery_preview(page)
    _shot(
        page,
        capture_session,
        server_env,
        "24a-issue-recovery-session",
        _region_main(page, "BIDS-only session to recover", "Preview recovery"),
    )


def test_capture_24b_issue_recovery_sources(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_recovery_preview(page)
    _shot(
        page,
        capture_session,
        server_env,
        "24b-issue-recovery-sources",
        [
            _recovery_metric(page, "NIfTI series"),
            _recovery_metric(page, "DICOM source"),
        ],
    )


def test_capture_24c_issue_recovery_guards(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_recovery_preview(page)
    _shot(
        page,
        capture_session,
        server_env,
        "24c-issue-recovery-guards",
        [
            _recovery_metric(page, "Derivative references"),
            _recovery_metric(page, "Active HPC reference"),
        ],
    )


def test_capture_24d_issue_recovery_confirm(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _open_recovery_preview(page)
    _shot(
        page,
        capture_session,
        server_env,
        "24d-issue-recovery-confirm",
        _region_main(page, "No DICOM source was found", "Type RECOVER to confirm"),
    )


def test_capture_25_issue_uncommit_blocked(
    page, capture_session, server_env, app_server
) -> None:
    _admin(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Identity mismatch")
    page.get_by_role("button", name="Uncommit", exact=True).first.click()
    page.get_by_text("Uncommit session", exact=True).wait_for(timeout=30_000)
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "25-issue-uncommit-blocked",
        _region_main(page, "Uncommit session", "derivatives reference this session"),
        max_width=1400,
        width_exception=(
            "The uncommit panel caption, the timestamped backup path and the "
            "blocking derivative reference are all longer than 900px, and the "
            "panel now spans the full main column."
        ),
    )


def test_capture_26_issue_compare_same_session(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Compare Series")
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "26-issue-compare-same-session",
        _region_main(page, "A source", "the comparison would be trivial"),
        max_width=1120,
        width_exception=(
            "The two source columns and the resulting warning are laid out "
            "side by side across the full column width."
        ),
    )


def test_capture_27_issue_accept_not_acquired(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Protocol mismatch")
    _evidence, action = _issue_columns(
        page, "protocol_series_missing", "sub-957 / ses-01"
    )
    _shot(
        page,
        capture_session,
        server_env,
        "27-issue-accept-not-acquired",
        [action],
    )


def _open_missing_source(page):
    expander = page.locator('[data-testid="stExpander"]').filter(
        has_text="BIDS sessions without a DICOM source"
    )
    if expander.count() == 0:
        raise CaptureLayoutError("the missing-source expander was not found")
    expander.first.click()
    _settle(page)
    return [expander.first]


def test_capture_28a_issue_bids_without_source_sessions(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Missing sessions")
    locators = _open_missing_source(page)
    _shot(
        page,
        capture_session,
        server_env,
        "28a-issue-bids-without-source-sessions",
        locators,
        box_override=_half(locators, "left"),
    )


def test_capture_28b_issue_bids_without_source_status(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Dashboard")
    _dashboard_section(page, "Missing sessions")
    locators = _open_missing_source(page)
    _shot(
        page,
        capture_session,
        server_env,
        "28b-issue-bids-without-source-status",
        locators,
        box_override=_half(locators, "right"),
    )


def test_capture_29_issue_rerun_t1_check(
    page, capture_session, server_env, app_server
) -> None:
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    # The T1 panel loads its evidence after the first render; settle again so the
    # region is built against the final layout.
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "29-issue-rerun-t1-check",
        _region_main(page, "Longitudinal T1 comparison", "Run T1 identity check"),
        pad_left=LEFT_PADDING,
    )


# ---------------------------------------------------------------------------
# Task-guide captures
# ---------------------------------------------------------------------------
#
# These captures support the task-oriented walkthroughs. They run **after**
# every capture above and deliberately mutate the staged synthetic project:
#
#   30 / 31  need the pending sub-901 / ses-02 job to exist;
#   31       additionally stages a temporary, single-identity swap partner
#            (sub-902 / ses-02) and removes it again, so the swap preview shows
#            two clean pending jobs instead of the mixed-participant fixture;
#   32 / 33  hide that job so the session is genuinely missing;
#   34  restores the job and stages a committed ses-02 so both sessions of
#            sub-901 read as committed.
#
# Every mutation is undone in a ``finally`` block, so a capture that fails — or
# a subset run selected with ``-k`` — never leaks a mutated project into the
# captures that follow. Every helper below is idempotent, so a single capture
# can also be selected on its own against a freshly staged project. Nothing
# here writes to BIDS through the application: the committed state in 34 is
# staged directly, exactly like the committed session built in
# :func:`_stage_project`.

_WORKFLOW_SNAPSHOT = "_workflow_pending_snapshot"


def _workflow_hide_pending_job(staging: Path, staged: dict[str, Any]) -> None:
    """Move the pending sub-901 / ses-02 job aside so the session reads missing."""

    job = Path(staged["pending_job"])
    snapshot = staging / _WORKFLOW_SNAPSHOT
    if not job.exists():
        return
    if snapshot.exists():
        shutil.rmtree(snapshot)
    shutil.move(str(job), str(snapshot))


def _workflow_restore_pending_job(staging: Path, staged: dict[str, Any]) -> None:
    """Put the hidden pending job back, if it is currently absent."""

    job = Path(staged["pending_job"])
    snapshot = staging / _WORKFLOW_SNAPSHOT
    if job.exists() or not snapshot.exists():
        return
    job.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(snapshot), str(job))


def _workflow_expander(page: Any, text: str):
    expander = page.locator('[data-testid="stExpander"]').filter(has_text=text)
    if expander.count() == 0:
        raise CaptureLayoutError(f"the {text!r} expander was not found")
    return expander.first


def _workflow_stage_clean_swap_partner(staged: dict[str, Any]) -> Path:
    """Stage a second, single-identity pending job for the swap preview.

    The staged project only has one other ``review_ready`` job, and that one is
    the mixed-participant fixture. Swapping it would be exactly the mistake the
    task guide warns against, so the preview is taken against a temporary clean
    partner that the caller removes again.
    """

    from utils.ingest_jobs import create_job, update_job

    project = staged["project"]
    job = create_job(project, "sub-902", "ses-02", "ra1", "inbox")
    update_job(job, status="review_ready")
    _write_json(
        job / "series.json",
        {
            "mapping_summary": {"missing": {}, "extra": {}, "expected_ok": True},
            "series": [
                {
                    "series_uid": "series-101",
                    "series_number": 6,
                    "description": "t1_mprage_sag_p4_0.9iso",
                    "modality": "MR",
                    "dicom_count": 176,
                    "identity_hash": "identity-partner",
                    "patient_name": "SYNTHETIC^PATIENT^B",
                    "primary_output": {},
                    "mapping": {
                        "action": "include",
                        "label": "T1w",
                        "suffix": "T1w",
                        "rule_id": "t1w",
                        "target_path": "sub-902/ses-02/anat/sub-902_ses-02_run-01_T1w",
                    },
                }
            ],
        },
    )
    _write_json(
        job / "data_checks.json",
        {
            "status": "pass",
            "subject_id_match": True,
            "patient_identity_count": 1,
            "study_uid_count": 1,
        },
    )
    _write_json(job / "t1_identity.json", {"status": "not_applicable", "pairs": []})
    return job


def test_capture_30_workflow_reassign_pending(
    page, capture_session, server_env, app_server, staged
) -> None:
    """A pending job assigned to the wrong subject, with the destination typed."""

    _workflow_restore_pending_job(capture_session.staging_root, staged)
    _ra(page, app_server)
    _open_ingest_page(page, "Review & Commit")
    _settle(page)
    panel = _workflow_expander(page, "Reassign this job to a different subject/session")
    panel.click()
    _settle(page)
    page.get_by_label("New subject ID").first.fill("sub-902")
    page.get_by_label("New session").first.fill("ses-02")
    confirm = page.locator('[data-testid="stCheckbox"]').filter(
        has_text="I confirm this job belongs to the new subject/session"
    )
    if confirm.count() == 0:
        raise CaptureLayoutError("the reassignment confirmation was not found")
    confirm.first.click()
    _settle(page)
    _shot(
        page,
        capture_session,
        server_env,
        "30-workflow-reassign-pending",
        [panel],
        max_width=1120,
    )


def test_capture_31_workflow_swap_preview(
    page, capture_session, server_env, app_server, staged
) -> None:
    """The previewed swap of two clean pending jobs, before any apply."""

    _workflow_restore_pending_job(capture_session.staging_root, staged)
    partner = _workflow_stage_clean_swap_partner(staged)
    try:
        _ra(page, app_server)
        _open_ingest_page(page, "Review & Commit")
        _settle(page)
        pair_box = (
            _main(page)
            .filter(has_text="Subject / session")
            .first.locator('[data-testid="stSelectbox"]')
            .first
        )
        pair_box.click()
        page.get_by_role("option", name="sub-901 / ses-02", exact=True).click()
        _settle(page)
        panel = _workflow_expander(page, "Swap subject with another pending job")
        panel.click()
        _settle(page)
        target = page.locator('[data-testid="stSelectbox"]').filter(
            has_text="Pending job to swap with"
        )
        if target.count() == 0:
            raise CaptureLayoutError("the swap target selector was not found")
        target.first.click()
        page.get_by_role("option", name=re.compile(r"sub-902\s\W\sses-02")).click()
        _settle(page)
        page.get_by_role("button", name="Preview subject swap").first.click()
        page.get_by_text("Type SWAP to confirm", exact=False).first.wait_for(
            timeout=30_000
        )
        _settle(page)
        _shot(
            page,
            capture_session,
            server_env,
            "31-workflow-swap-preview",
            _region_main(
                page, "Verify both identities and destinations", "Type SWAP to confirm"
            ),
            max_width=1120,
            pad_left=LEFT_PADDING,
        )
    finally:
        # The partner exists only for this preview; later captures must observe
        # the untouched staged project.
        shutil.rmtree(partner, ignore_errors=True)


def test_capture_32_workflow_ses02_missing(
    page, capture_session, server_env, app_server, staged
) -> None:
    """The expected-but-absent follow-up session of an already committed subject."""

    _workflow_hide_pending_job(capture_session.staging_root, staged)
    try:
        _ra(page, app_server)
        _open_ingest_page(page, "Dashboard")
        page.get_by_role("button", name="Rescan all checks").first.click()
        _settle(page)
        evidence, _action = _issue_columns(page, "session_missing", "sub-901 / ses-02")
        _shot(
            page,
            capture_session,
            server_env,
            "32-workflow-ses02-missing",
            [evidence],
        )
    finally:
        _workflow_restore_pending_job(capture_session.staging_root, staged)


def test_capture_33_workflow_ses02_upload_target(
    page, capture_session, server_env, app_server, staged
) -> None:
    """The follow-up session chosen as the upload target."""

    _workflow_hide_pending_job(capture_session.staging_root, staged)
    try:
        _ra(page, app_server)
        _open_ingest_page(page, "Upload DICOM")
        page.get_by_role("button", name="Rescan session status").first.click()
        _settle(page)
        label = _main(page).filter(has_text=re.compile(r"^sub-901$")).first
        buttons = page.get_by_role("button", name=re.compile(r"^ses-0"))
        if buttons.count() < 2:
            raise CaptureLayoutError("the session buttons were not found")
        # The subject panels are rendered in sorted order, so the first two
        # session buttons belong to sub-901.
        buttons.nth(1).click()
        _settle(page)
        banner = _main(page).filter(has_text="Selected sub-901 / ses-02").first
        _shot(
            page,
            capture_session,
            server_env,
            "33-workflow-ses02-upload-target",
            [label, buttons.nth(0), buttons.nth(1), banner],
            max_width=900,
        )
    finally:
        _workflow_restore_pending_job(capture_session.staging_root, staged)


def test_capture_34_workflow_both_sessions_final(
    page, capture_session, server_env, app_server, staged
) -> None:
    """Both sessions of one subject committed in BIDS."""

    import nibabel as nib
    import numpy as np
    from utils.ingest_jobs import update_job

    staging = capture_session.staging_root
    _workflow_restore_pending_job(staging, staged)
    project = staged["project"]

    from utils.ingest_jobs import load_job

    job_dir = Path(staged["pending_job"])
    original = load_job(job_dir)
    session_dir = project.bids_dir / "sub-901" / "ses-02"
    anat = session_dir / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    t1 = anat / "sub-901_ses-02_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4)), str(t1)
    )
    _write_json(
        t1.with_suffix("").with_suffix(".json"),
        {"SeriesNumber": 6, "SeriesDescription": "t1_mprage"},
    )
    update_job(job_dir, status="committed", created_at="2020-01-02T00:00:00")

    try:
        _ra(page, app_server)
        _open_ingest_page(page, "Upload DICOM")
        page.get_by_role("button", name="Rescan session status").first.click()
        _settle(page)
        completed = _workflow_expander(page, "Completed / not-expected subjects")
        completed.click()
        _settle(page)
        label = _main(page).filter(has_text=re.compile(r"^sub-901$")).first
        buttons = completed.get_by_role("button", name=re.compile(r"^ses-0"))
        if buttons.count() < 2:
            raise CaptureLayoutError("the completed session buttons were not found")
        _shot(
            page,
            capture_session,
            server_env,
            "34-workflow-both-sessions-final",
            [label, buttons.nth(0), buttons.nth(1)],
            max_width=900,
        )
    finally:
        # Leave the staged project exactly as it was found, so a subset run or
        # a later capture never observes the staged committed state.
        shutil.rmtree(session_dir, ignore_errors=True)
        update_job(
            job_dir,
            status=original.get("status"),
            created_at=original.get("created_at"),
        )
