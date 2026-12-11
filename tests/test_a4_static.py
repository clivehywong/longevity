"""A4 static (non-browser) checks (Track A, stage A4).

Proves, without launching any browser or server:

* ``live_controls=True`` appears in production **only** in the identity viewer.
* No mutable ``@master`` Papaya URL survives in production or in rendered HTML.
* The pinned commit constants are immutable and used by the rendered HTML.
* The vendored assets match the pinned build (hash + ``PAPAYA_BUILD_NUM``).
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import papaya_wrapper as pw  # noqa: E402

APP_DIR = REPO_ROOT / "neuconn_app"
FIXTURES = REPO_ROOT / "tests" / "e2e" / "fixtures"

PINNED_COMMIT = "c371318f9c1447abfc8a3f1a597b15e0dcd8e71a"
PINNED_BUILD_NUM = "1455"
JS_SHA256 = "d675557ad9d9ce47d3d11a60c6e6f12cab2809c7be881d5b0fa1b549bc10b692"
CSS_SHA256 = "71517f2cb9a3f55c2c7220b9b68aec6baf5255f15422b994bff0a569b6c2c704"

#: The only production call site allowed to enable live mode.
IDENTITY_VIEWER = APP_DIR / "pages_ingest" / "06_verify_identity.py"

_MUTABLE_REF_RE = re.compile(r"cdn\.jsdelivr\.net/[^\"'\s]*@master")


def _python_sources() -> list[Path]:
    return sorted(
        path
        for path in APP_DIR.rglob("*.py")
        if "__pycache__" not in path.parts
    )


# ---------------------------------------------------------------------------
# live_controls production scope
# ---------------------------------------------------------------------------


def test_live_controls_true_only_in_identity_viewer() -> None:
    """``live_controls=True`` must appear in exactly one production file."""
    offenders: list[str] = []
    hits: list[str] = []

    for path in _python_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "live_controls":
                    continue
                if isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
                    rel = path.relative_to(REPO_ROOT).as_posix()
                    hits.append(rel)
                    if path != IDENTITY_VIEWER:
                        offenders.append(f"{rel}:{node.lineno}")

    assert hits, "expected at least one live_controls=True call site"
    assert offenders == [], f"live mode enabled outside the identity viewer: {offenders}"
    assert hits == [IDENTITY_VIEWER.relative_to(REPO_ROOT).as_posix()]


def test_live_controls_default_is_false() -> None:
    signature = ast.parse(
        (APP_DIR / "utils" / "papaya_wrapper.py").read_text(encoding="utf-8")
    )
    function = next(
        node
        for node in ast.walk(signature)
        if isinstance(node, ast.FunctionDef)
        and node.name == "render_papaya_viewer_streamlit"
    )
    defaults = {
        arg.arg: value
        for arg, value in zip(
            function.args.args[-len(function.args.defaults):], function.args.defaults
        )
        if isinstance(value, ast.Constant)
    }
    live = defaults.get("live_controls")
    assert live is not None, "live_controls has no default"
    assert live.value is False, f"live_controls default is {live.value!r}"


# ---------------------------------------------------------------------------
# Pinned Papaya assets
# ---------------------------------------------------------------------------


def test_pinned_constants_are_immutable() -> None:
    assert pw.PAPAYA_PINNED_COMMIT == PINNED_COMMIT
    assert pw.PAPAYA_PINNED_BUILD_NUM == PINNED_BUILD_NUM
    assert PINNED_COMMIT in pw.PAPAYA_JS_URL
    assert PINNED_COMMIT in pw.PAPAYA_CSS_URL
    assert "@master" not in pw.PAPAYA_JS_URL
    assert "@master" not in pw.PAPAYA_CSS_URL


def test_rendered_html_has_no_mutable_master_url() -> None:
    html = pw._create_papaya_html(images=["synthetic.nii.gz"])
    assert pw.PAPAYA_JS_URL in html
    assert pw.PAPAYA_CSS_URL in html
    assert not _MUTABLE_REF_RE.search(html), "a mutable @master CDN URL was rendered"


def test_no_mutable_master_url_anywhere_in_production() -> None:
    offenders: list[str] = []
    for path in _python_sources():
        text = path.read_text(encoding="utf-8")
        if _MUTABLE_REF_RE.search(text):
            offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == [], f"mutable @master Papaya URL present in: {offenders}"


def test_vendored_assets_match_the_pinned_build() -> None:
    js = (FIXTURES / "papaya.js").read_bytes()
    css = (FIXTURES / "papaya.css").read_bytes()

    assert hashlib.sha256(js).hexdigest() == JS_SHA256
    assert hashlib.sha256(css).hexdigest() == CSS_SHA256
    assert js.startswith(f'var PAPAYA_BUILD_NUM="{PINNED_BUILD_NUM}"'.encode())


def test_provenance_artifact_records_the_pinned_assets() -> None:
    provenance = FIXTURES / "papaya-provenance.json"
    assert provenance.is_file(), "missing tests/e2e/fixtures/papaya-provenance.json"

    import json

    document = json.loads(provenance.read_text(encoding="utf-8"))
    assert document["pinned_commit"] == PINNED_COMMIT
    assert document["build_num"] == PINNED_BUILD_NUM
    assert document["js_url"] == pw.PAPAYA_JS_URL
    assert document["css_url"] == pw.PAPAYA_CSS_URL
    assert document["js_sha256"] == JS_SHA256
    assert document["css_sha256"] == CSS_SHA256
    assert document["verification"]["confirmed_by"] == "orchestrator"
