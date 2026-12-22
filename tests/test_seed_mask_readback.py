"""Viewer read-back: a fallback-masked seed map is never shown as compliant.

``neuconn_app/pages_connectivity/02_Seed_Connectivity.py`` is imported by file
path (its module name starts with a digit) and its module-level ``st`` is
replaced with a recorder, so the assertions are about what the page *renders*
without starting Streamlit.

Run:
    python -m pytest tests/test_seed_mask_readback.py -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils import brain_mask_policy as bmp  # noqa: E402

PAGE_PATH = REPO_ROOT / "neuconn_app" / "pages_connectivity" / "02_Seed_Connectivity.py"
NAME = bmp.BRAIN_MASK_FILENAME


def _load_page():
    spec = importlib.util.spec_from_file_location("seed_conn_page_under_test", PAGE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def page():
    return _load_page()


class _Column:
    def __init__(self, recorder: "_StRecorder") -> None:
        self._recorder = recorder

    def metric(self, *args, **kwargs) -> None:
        self._recorder.calls.append(("metric", args, kwargs))


class _Expander:
    def __init__(self, recorder: "_StRecorder", label: str) -> None:
        self._recorder = recorder
        self._recorder.calls.append(("expander", (label,), {}))

    def __enter__(self) -> "_Expander":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


class _StRecorder:
    """Records every display call the page makes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def _record(self, kind: str):
        def call(*args, **kwargs) -> None:
            self.calls.append((kind, args, kwargs))

        return call

    def __getattr__(self, name: str):
        if name in {"success", "error", "warning", "info", "caption", "markdown"}:
            return self._record(name)
        raise AttributeError(name)

    def expander(self, label, **kwargs) -> _Expander:
        return _Expander(self, label)

    def columns(self, spec, **kwargs):
        count = spec if isinstance(spec, int) else len(spec)
        return [_Column(self) for _ in range(count)]

    # ── assertions helpers ────────────────────────────────────────────────
    def kinds(self) -> list[str]:
        return [kind for kind, _args, _kwargs in self.calls]

    def texts(self, kind: str) -> list[str]:
        return [
            " ".join(str(arg) for arg in args)
            for call_kind, args, _kwargs in self.calls
            if call_kind == kind
        ]


def _install(page, monkeypatch) -> _StRecorder:
    recorder = _StRecorder()
    monkeypatch.setattr(page, "st", recorder, raising=True)
    return recorder


def _write_meta(seed_dir: Path, prefix: str, payload: dict) -> Path:
    seed_dir.mkdir(parents=True, exist_ok=True)
    meta_path = seed_dir / f"{prefix}_meta.json"
    meta_path.write_text(json.dumps(payload), encoding="utf-8")
    return meta_path


# ---------------------------------------------------------------------------
# Provenance rendering
# ---------------------------------------------------------------------------


def test_project_mask_keeps_the_success_banner(page, monkeypatch) -> None:
    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "n_brain_voxels": 10,
            "brain_mask_source": bmp.SOURCE_PROJECT,
        }
    )

    page._render_mask_provenance(prov)

    assert recorder.texts("success")
    assert "Brain mask applied" in recorder.texts("success")[0]
    assert recorder.texts("error") == []
    assert recorder.texts("warning") == []
    assert bmp.COMPLIANT_LABEL in recorder.texts("caption")[0]


def test_fallback_mask_is_labelled_noncompliant_and_never_success(
    page, monkeypatch
) -> None:
    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance(
        {
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "n_brain_voxels": 20,
            "brain_mask_source": bmp.SOURCE_FSL_FALLBACK,
        }
    )

    page._render_mask_provenance(prov)

    assert recorder.texts("success") == [], "a fallback map must never look applied"
    errors = recorder.texts("error")
    assert len(errors) == 1
    assert bmp.NONCOMPLIANT_LABEL in errors[0]
    assert "policy-compliant whole-brain result" in errors[0]


def test_unmasked_map_is_not_reported_as_compliant(page, monkeypatch) -> None:
    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance({"brain_mask_path": None})

    page._render_mask_provenance(prov)

    assert recorder.texts("success") == []
    assert recorder.texts("error") == []
    assert any("provenance not recorded" in text for text in recorder.texts("warning"))


def test_unprovable_mask_is_labelled_noncompliant(page, monkeypatch) -> None:
    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance({"brain_mask_path": f"/proj/masks/{NAME}"})

    page._render_mask_provenance(prov)

    assert recorder.texts("success") == []
    assert any(
        bmp.NONCOMPLIANT_LABEL in text for text in recorder.texts("warning")
    )


def test_bare_mask_file_name_in_metadata_renders_without_raising(
    page, monkeypatch
) -> None:
    """A basename-only provenance carries nothing; it must warn, not crash."""

    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance({"brain_mask_path": NAME})

    page._render_mask_provenance(prov)

    assert recorder.texts("success") == []
    assert any(
        bmp.NONCOMPLIANT_LABEL in text for text in recorder.texts("warning")
    )


def test_claiming_project_source_without_a_path_is_not_a_success(
    page, monkeypatch
) -> None:
    recorder = _install(page, monkeypatch)
    prov = bmp.read_brain_mask_provenance(
        {"brain_mask_source": bmp.SOURCE_PROJECT, "brain_mask_path": None}
    )

    page._render_mask_provenance(prov)

    assert recorder.texts("success") == []
    assert any(
        bmp.NONCOMPLIANT_LABEL in text for text in recorder.texts("warning")
    )


def test_banner_labels_a_bare_file_name_provenance(
    page, monkeypatch, tmp_path
) -> None:
    recorder = _install(page, monkeypatch)
    sdir = tmp_path / "seed"
    prefix = "sub-901_ses-01_seed-x"
    _write_meta(sdir, prefix, {"brain_mask_path": NAME})

    page._render_mask_policy_banner(sdir, prefix)

    assert recorder.texts("success") == []
    assert any(
        bmp.NONCOMPLIANT_LABEL in text for text in recorder.texts("warning")
    )


# ---------------------------------------------------------------------------
# Banner above the map (not hidden in the collapsed expander)
# ---------------------------------------------------------------------------


def test_banner_is_silent_for_a_compliant_map(page, monkeypatch, tmp_path) -> None:
    recorder = _install(page, monkeypatch)
    sdir = tmp_path / "seed"
    prefix = "sub-901_ses-01_seed-x"
    _write_meta(
        sdir,
        prefix,
        {
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "brain_mask_source": bmp.SOURCE_PROJECT,
        },
    )

    page._render_mask_policy_banner(sdir, prefix)

    assert recorder.calls == []


def test_banner_labels_a_fallback_map_outside_the_expander(
    page, monkeypatch, tmp_path
) -> None:
    recorder = _install(page, monkeypatch)
    sdir = tmp_path / "seed"
    prefix = "sub-901_ses-01_seed-x"
    _write_meta(
        sdir,
        prefix,
        {
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "brain_mask_source": bmp.SOURCE_FSL_FALLBACK,
        },
    )

    page._render_mask_policy_banner(sdir, prefix)

    assert "expander" not in recorder.kinds()
    errors = recorder.texts("error")
    assert len(errors) == 1
    assert bmp.NONCOMPLIANT_LABEL in errors[0]


def test_banner_is_silent_when_no_metadata_exists(page, monkeypatch, tmp_path) -> None:
    recorder = _install(page, monkeypatch)
    page._render_mask_policy_banner(tmp_path / "missing", "prefix")
    assert recorder.calls == []


# ---------------------------------------------------------------------------
# Quality-metrics panel
# ---------------------------------------------------------------------------


def test_quality_panel_never_shows_success_for_a_fallback_map(
    page, monkeypatch, tmp_path
) -> None:
    recorder = _install(page, monkeypatch)
    sdir = tmp_path / "seed"
    prefix = "sub-901_ses-01_seed-x"
    _write_meta(
        sdir,
        prefix,
        {
            "pipeline": "fc",
            "bold_variant": "denoisedSmoothed",
            "tr": 0.8,
            "n_timepoints": 24,
            "brain_mask_path": f"/opt/fsl/data/standard/{NAME}",
            "n_brain_voxels": 20,
            "brain_mask_source": bmp.SOURCE_FSL_FALLBACK,
            "brain_mask_policy_compliant": False,
        },
    )

    page._render_quality_metrics(sdir, prefix)

    assert recorder.texts("success") == []
    assert any(bmp.NONCOMPLIANT_LABEL in text for text in recorder.texts("error"))


def test_quality_panel_keeps_success_for_the_project_mask(
    page, monkeypatch, tmp_path
) -> None:
    recorder = _install(page, monkeypatch)
    sdir = tmp_path / "seed"
    prefix = "sub-901_ses-01_seed-x"
    _write_meta(
        sdir,
        prefix,
        {
            "pipeline": "fc",
            "bold_variant": "denoisedSmoothed",
            "tr": 0.8,
            "n_timepoints": 24,
            "brain_mask_path": f"/proj/atlases/{NAME}",
            "n_brain_voxels": 10,
            "brain_mask_source": bmp.SOURCE_PROJECT,
            "brain_mask_policy_compliant": True,
        },
    )

    page._render_quality_metrics(sdir, prefix)

    assert any("Brain mask applied" in text for text in recorder.texts("success"))
    assert recorder.texts("error") == []
