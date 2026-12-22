"""Focused checks for the read-only functional-guide launchers."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import guide_launcher  # noqa: E402

APP_ENTRY = REPO_ROOT / "neuconn_app" / "app.py"
HELPER = REPO_ROOT / "neuconn_app" / "utils" / "guide_launcher.py"
GENERATOR = REPO_ROOT / "script" / "build_ingest_guide_html.py"

FMRI_CATEGORY = "\U0001f9e0 fMRI Analysis"
GUIDE_OPTIONS = (
    "\U0001f4d6 Preprocessing Guide",
    "\U0001f4d6 Functional Analysis Guide",
)
ALL_GUIDE_KEYS = ("ingest", "functional_preprocessing", "functional_analysis")

EXPECTED_GUIDES = {
    "functional_preprocessing": "functional_preprocessing_guide.xml",
    "functional_analysis": "functional_analysis_guide.xml",
}
PAGE_PATHS = (
    REPO_ROOT / "neuconn_app/pages_fmri/preprocessing/08_preprocessing_guide.py",
    REPO_ROOT / "neuconn_app/pages_connectivity/00_Functional_Analysis_Guide.py",
)


def test_exact_guide_registry_and_artifact_containment() -> None:
    assert set(guide_launcher.GUIDES) == set(EXPECTED_GUIDES)
    for guide_id, filename in EXPECTED_GUIDES.items():
        spec = guide_launcher.get_guide(guide_id)
        assert spec.artifact == filename
        assert Path(spec.artifact).name == filename
        assert spec.static_route == f"/app/static/{filename}"
        path = guide_launcher.artifact_path(guide_id)
        assert path.resolve().is_relative_to(guide_launcher.STATIC_DIR.resolve())


def test_unknown_or_path_like_guide_id_fails_closed() -> None:
    for value in ("ingest", "../../users.yaml", "", "functional_analysis.xml"):
        with pytest.raises(KeyError, match="unknown guide id"):
            guide_launcher.get_guide(value)


def test_guide_url_preserves_base_url_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Streamlit's st.context.url contract already removes query and fragment.
    monkeypatch.setattr(
        guide_launcher,
        "st",
        SimpleNamespace(context=SimpleNamespace(url="https://example.test/prefix/")),
    )
    assert guide_launcher.guide_url("functional_analysis") == (
        "https://example.test/prefix/app/static/functional_analysis_guide.xml"
    )


def test_guide_url_relative_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        guide_launcher, "st", SimpleNamespace(context=SimpleNamespace(url=""))
    )
    assert guide_launcher.guide_url("functional_preprocessing") == (
        "app/static/functional_preprocessing_guide.xml"
    )


def test_missing_artifact_is_an_error_not_a_runtime_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEUCONN_TEST_GUIDE_STATIC", str(tmp_path / "missing"))
    script = """
import os
from pathlib import Path
from utils import guide_launcher
guide_launcher.STATIC_DIR = Path(os.environ["NEUCONN_TEST_GUIDE_STATIC"])
guide_launcher.render_launcher("functional_analysis")
"""
    app = AppTest.from_string(script, default_timeout=20)
    app.run()
    assert not app.exception
    assert len(app.error) == 1
    assert "generated functional analysis guide is missing" in app.error[0].value
    assert not tmp_path.exists() or list(tmp_path.iterdir()) == []


def test_page_modules_use_only_registered_guide_ids_and_render_contract() -> None:
    for path, guide_id, documentation_key in (
        (PAGE_PATHS[0], "functional_preprocessing", "page.preprocessing"),
        (PAGE_PATHS[1], "functional_analysis", "page.analysis"),
    ):
        source = path.read_text(encoding="utf-8")
        assert "def render() -> None:" in source
        assert 'if __name__ == "__main__":' in source
        assert f'GUIDE_ID = "{guide_id}"' in source
        assert "guide_launcher.render_launcher(GUIDE_ID)" in source
        assert f'resolve_documentation("{documentation_key}")' in source
        assert "components.html" not in source
        assert "st.write(" not in source
        assert "write_text(" not in source
        assert "build_document(" not in source


def test_launcher_has_only_read_only_link_side_effect() -> None:
    source = (REPO_ROOT / "neuconn_app/utils/guide_launcher.py").read_text(
        encoding="utf-8"
    )
    assert "st.link_button" in source
    assert 'resolve_tooltip("control.open_guide_in_new_tab")' in source
    assert "st.download_button" not in source
    assert "st.file_uploader" not in source
    assert "subprocess" not in source
    assert "write_bytes(" not in source
    assert "write_text(" not in source


def test_launcher_modules_load_no_external_resource() -> None:
    """The launcher must not pull anything from outside this server."""

    for path in (HELPER, *PAGE_PATHS):
        source = path.read_text(encoding="utf-8")
        for forbidden in (
            "http://",
            "https://",
            "<iframe",
            "components.html",
            "st.components",
            "requests",
            "urllib",
            "socket",
        ):
            assert forbidden not in source, f"{path.name}: {forbidden}"


def test_helper_takes_no_path_from_query_or_session_state() -> None:
    source = HELPER.read_text(encoding="utf-8")
    for forbidden in ("st.query_params", "st.session_state", "os.environ", "sys.argv"):
        assert forbidden not in source, forbidden


def test_guide_options_exist_only_inside_the_role_guarded_fmri_category() -> None:
    """Both options must stay unreachable for a role without analysis access."""

    tree = ast.parse(APP_ENTRY.read_text(encoding="utf-8"))
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    assert "render_fmri_analysis" in functions
    fmri = functions["render_fmri_analysis"]
    start, end = fmri.lineno, fmri.end_lineno

    for option in GUIDE_OPTIONS:
        lines = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == option
        ]
        assert lines, f"{option} is not declared in app.py"
        assert all(start <= line <= end for line in lines), (option, lines)

    # render_fmri_analysis is called exactly once, from the analyzed category
    # branch, and that branch still refuses a role without analysis access.
    main = functions["main"]
    calls = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "render_fmri_analysis"
    ]
    assert len(calls) == 1, calls

    branch = next(
        node
        for node in ast.walk(main)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "category"
        and any(
            isinstance(comparator, ast.Constant) and comparator.value == FMRI_CATEGORY
            for comparator in node.test.comparators
        )
    )
    guard = branch.body[0]
    assert isinstance(guard, ast.If)
    assert isinstance(guard.test, ast.UnaryOp) and isinstance(guard.test.op, ast.Not)
    assert isinstance(guard.test.operand, ast.Name)
    assert guard.test.operand.id == "analyze"
    assert any(isinstance(node, ast.Return) for node in guard.body)
    assert calls[0].lineno > guard.lineno


@pytest.mark.parametrize("guide_key", ALL_GUIDE_KEYS)
def test_every_published_guide_artifact_is_not_stale(guide_key: str) -> None:
    spec = importlib.util.spec_from_file_location("guide_generator", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["guide_generator"] = module
    spec.loader.exec_module(module)
    assert module.main(["--guide", guide_key, "--check"]) == 0


def test_new_launcher_sources_are_privacy_clean() -> None:
    spec = importlib.util.spec_from_file_location(
        "privacy_scan_launcher", REPO_ROOT / "script" / "privacy_scan.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["privacy_scan_launcher"] = module
    spec.loader.exec_module(module)

    findings = module.scan([HELPER, *PAGE_PATHS, APP_ENTRY])
    assert findings == [], [f"{f.path}:{f.rule}:{f.detail}" for f in findings]
