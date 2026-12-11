"""Guarded nilearn visualisation fallback — synthetic regression tests.

Defect under test
-----------------
``neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py`` imported its
optional visualisation dependencies (``matplotlib`` / ``matplotlib.pyplot`` /
``nilearn``) *before* the rendering ``try`` blocks in
``_render_stat_map_png`` and ``_render_interactive_viewer_html``, and
``neuconn_app/utils/seed_viz.py::make_seed_preview_png`` imported its optional
dependencies with no guard at all.  A missing dependency therefore escaped as an
``ImportError`` instead of returning the ``None`` fallback, which aborted
``_render_viewer`` before the page could ever reach its cluster controls.

Everything here is synthetic and offline:

* tiny NIfTI volumes written under ``tmp_path``;
* a synthetic group-result tree (no real subject data);
* an import hook that blocks ``nilearn`` / ``matplotlib.pyplot``;
* a *targeted* fake for the cluster backend entry points, installed only to
  prevent real execution and to prove the button is wired — the backend module
  itself is never replaced.

No real data, no HPC, no network, no real cluster analysis.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.abc
import socket
import sys
from pathlib import Path
from urllib.error import URLError

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

PAGE_03 = "pages_connectivity.03_Group_Seed_Connectivity"
PAGE_04 = "pages_connectivity.04_Group_Results_Summary"

PIPELINE = "fc"
SEED_DIR = "sphere--46_16_32_r6"
MEASURE = "pearson"

#: The page's own existing fallback warnings (no new user-facing string is added).
INTERACTIVE_FALLBACK_WARNING = "Could not render interactive t-stat map."
CLUSTER_BUTTON_LABEL = "Run Cluster Analysis"


# ---------------------------------------------------------------------------
# Import blocking
# ---------------------------------------------------------------------------


class _ImportBlocker(importlib.abc.MetaPathFinder):
    """Meta-path finder that makes *prefixes* unimportable.

    Raising from ``find_spec`` propagates out of the import machinery as an
    ``ImportError``, which is exactly the condition the production code must
    survive.
    """

    def __init__(self, prefixes: tuple[str, ...]) -> None:
        self._prefixes = prefixes

    def find_spec(self, fullname, path=None, target=None):  # noqa: D102
        for prefix in self._prefixes:
            if fullname == prefix or fullname.startswith(prefix + "."):
                raise ImportError(
                    f"No module named {fullname!r} (blocked by regression test)"
                )
        return None


def _matches(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


@contextlib.contextmanager
def blocked_imports(*prefixes: str):
    """Make *prefixes* (and their submodules) raise ``ImportError`` on import.

    Already-imported modules under those prefixes are removed for the duration
    and restored afterwards, so a blocker cannot be defeated by a warm
    ``sys.modules`` entry and cannot leak into later tests.

    Removing the ``sys.modules`` entry alone is **not** enough: once a submodule
    has been imported, its parent package keeps a cached attribute for it, and
    ``from package import submodule`` resolves through that attribute without
    consulting ``sys.meta_path`` at all.  The attribute is therefore detached
    from the parent for the duration and re-attached on exit — otherwise an
    earlier test file in the same session could silently defeat the blocker.
    """
    prefixes = tuple(prefixes)
    blocker = _ImportBlocker(prefixes)
    saved = {n: m for n, m in sys.modules.items() if _matches(n, prefixes)}

    saved_attrs: list[tuple[object, str, object]] = []
    for name in saved:
        parent_name, _, attr = name.rpartition(".")
        if not parent_name:
            continue
        parent = sys.modules.get(parent_name)
        if parent is not None and hasattr(parent, attr):
            saved_attrs.append((parent, attr, getattr(parent, attr)))

    for name in saved:
        del sys.modules[name]
    for parent, attr, _ in saved_attrs:
        with contextlib.suppress(AttributeError):
            delattr(parent, attr)

    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        with contextlib.suppress(ValueError):
            sys.meta_path.remove(blocker)
        for name in [n for n in list(sys.modules) if _matches(n, prefixes)]:
            del sys.modules[name]
        sys.modules.update(saved)
        for parent, attr, value in saved_attrs:
            setattr(parent, attr, value)


# ---------------------------------------------------------------------------
# Network guard
# ---------------------------------------------------------------------------


def _is_remote(address) -> bool:
    if isinstance(address, (str, bytes)):
        return False  # AF_UNIX / AF_VSOCK style local addresses
    try:
        host = address[0]
    except (TypeError, IndexError):
        return False
    return host not in {"127.0.0.1", "::1", "localhost", "0.0.0.0", ""}


@contextlib.contextmanager
def forbid_network():
    """Fail loudly if any non-loopback socket connection is attempted."""
    real_connect = socket.socket.connect
    real_create = socket.create_connection
    attempted: list[object] = []

    def _guard_connect(self, address, *args, **kwargs):
        if _is_remote(address):
            attempted.append(address)
            raise AssertionError(f"unexpected network connection: {address!r}")
        return real_connect(self, address, *args, **kwargs)

    def _guard_create(address, *args, **kwargs):
        if _is_remote(address):
            attempted.append(address)
            raise AssertionError(f"unexpected network connection: {address!r}")
        return real_create(address, *args, **kwargs)

    socket.socket.connect = _guard_connect
    socket.create_connection = _guard_create
    try:
        yield attempted
    finally:
        socket.socket.connect = real_connect
        socket.create_connection = real_create


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


def _write_nifti(path: Path, fill: float, shape=(10, 10, 10)) -> Path:
    """Write a tiny deterministic NIfTI volume (no real data)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    affine = np.eye(4)
    affine[0, 0] = affine[1, 1] = affine[2, 2] = 4.0
    data = np.zeros(shape, dtype=np.float32)
    data[3:7, 3:7, 3:7] = fill
    nib.save(nib.Nifti1Image(data, affine), str(path))
    return path


def _seed_fc_tree(root: Path) -> Path:
    """Create a synthetic randomise Seed-FC group result; return the output dir."""
    out_dir = (
        root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / "group"
        / "seed"
        / SEED_DIR
        / f"measure-{MEASURE}"
        / "2x2_mixed"
        / "randomise_outputs"
    )
    _write_nifti(out_dir / "randomise_tstat1.nii.gz", 5.0)
    _write_nifti(out_dir / "randomise_tfce_corrp_tstat1.nii.gz", 0.99)
    return out_dir


def _alff_reho_tree(root: Path, stat: str) -> Path:
    """Create a synthetic randomise ALFF/ReHo group result; return the output dir."""
    out_dir = (
        root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / "group"
        / stat
        / "2x2_mixed"
        / "randomise_outputs"
    )
    _write_nifti(out_dir / "randomise_tstat1.nii.gz", 5.0)
    _write_nifti(out_dir / "randomise_tfce_corrp_tstat1.nii.gz", 0.99)
    return out_dir


@pytest.fixture
def page03():
    module = importlib.import_module(PAGE_03)
    for name in (
        "_render_stat_map_png",
        "_render_interactive_viewer_html",
        "_scan_group_results",
        "_scan_alff_reho_results",
    ):
        cached = getattr(module, name, None)
        clear = getattr(cached, "clear", None)
        if callable(clear):
            clear()
    return module


@pytest.fixture
def page04():
    module = importlib.import_module(PAGE_04)
    for name in ("_render_seed_roi_png", "_render_tstat_thumb", "_render_corrp_thumb"):
        cached = getattr(module, name, None)
        clear = getattr(cached, "clear", None)
        if callable(clear):
            clear()
    return module


@pytest.fixture
def fake_cluster_backend(monkeypatch):
    """Prevent real cluster execution and record calls.

    Only the two entry points the page calls are substituted, and only on the
    real backend module — the module itself is never replaced and its real
    ``ClusterResult`` dataclass is used for the return value.
    """
    from utils import group_cluster_analysis as gca

    calls: list[dict] = []

    def _fake(**kwargs):
        calls.append(kwargs)
        return gca.ClusterResult(tables={}, params={"fake_backend": True})

    monkeypatch.setattr(gca, "run_tfce_cluster", _fake, raising=True)
    monkeypatch.setattr(gca, "run_grf_cluster", _fake, raising=True)
    return calls


def _app_test(page_path: Path, root: Path, **session_state):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(page_path), default_timeout=300)
    at.session_state["config"] = {
        "project_root": str(root),
        "paths": {"project_root": str(root)},
    }
    for key, value in session_state.items():
        at.session_state[key] = value
    return at


def _button_labels(at) -> list[str]:
    return [b.label for b in at.button]


def _warnings(at) -> list[str]:
    return [w.value for w in at.warning]


# ---------------------------------------------------------------------------
# The import hook itself
# ---------------------------------------------------------------------------


def test_blocked_imports_really_block_only_the_named_prefixes() -> None:
    """Sanity: the hook raises ImportError for nilearn and leaves others alone."""
    with blocked_imports("nilearn"):
        with pytest.raises(ImportError):
            importlib.import_module("nilearn")
        with pytest.raises(ImportError):
            importlib.import_module("nilearn.plotting")
        # An unrelated module must still import normally.
        assert importlib.import_module("json") is not None

    # After the context the real package is importable again.
    assert importlib.import_module("nilearn") is not None


def test_blocked_imports_defeat_a_warm_cached_submodule_attribute() -> None:
    """A warmed ``from nilearn import plotting`` must still be blocked.

    Direct regression for the packaging defect found when this file was wired
    into the combined CI lane: removing ``sys.modules`` entries alone does not
    block ``from package import submodule``, because the parent package keeps a
    cached attribute and the import resolves through that attribute without
    consulting ``sys.meta_path``.

    The test warms the cache itself, so it is order-independent, and it restores
    the exact prior state in ``finally`` so a failed assertion cannot leak
    warmed state into later tests.
    """
    submodule_name = "nilearn.plotting"

    # Snapshot the exact prior state before warming anything.
    snapshot = {
        name: module
        for name, module in sys.modules.items()
        if name == "nilearn" or name.startswith("nilearn.")
    }
    parent = snapshot.get("nilearn")
    if parent is None:  # pragma: no cover - only on a cold interpreter
        import nilearn  # noqa: PLC0415

        parent = nilearn
    had_attr = hasattr(parent, "plotting")
    prior_attr = getattr(parent, "plotting", None)

    try:
        # Warm the cache exactly as an earlier test file in the same session
        # would: import the real submodule and let the parent cache it.
        from nilearn import plotting as warm

        original = warm
        assert original is sys.modules[submodule_name]
        assert parent.plotting is original

        with blocked_imports("nilearn"):
            with pytest.raises(ImportError):
                importlib.import_module("nilearn")
            # The submodule is unimportable despite the warm cache ...
            with pytest.raises(ImportError):
                from nilearn import plotting  # noqa: F401
            # ... and the cached parent attribute is genuinely absent, not
            # merely hidden behind a still-populated ``sys.modules``.
            assert not hasattr(parent, "plotting")
            assert submodule_name not in sys.modules

        # The ORIGINAL module object is restored, on the parent and in the cache.
        assert parent.plotting is original
        assert sys.modules[submodule_name] is original
        assert sys.modules["nilearn"] is parent
    finally:
        # Restore anything the blocker removed, but never *remove* modules the
        # warming import added.  ``nilearn.plotting`` registers matplotlib
        # colormaps at import time, so purging it and letting a later test
        # re-import it would double-register them and raise
        # ``ValueError: A colormap named "cold_hot" is already registered``.
        # A superset of the prior state is therefore the only safe restoration;
        # the parent attribute is still returned to its exact prior presence and
        # value, and ``sys.modules`` keeps the warmed submodule so a later
        # ``from nilearn import plotting`` resolves from the cache instead of
        # re-executing the module.
        sys.modules.update(snapshot)
        if had_attr:
            parent.plotting = prior_attr
        else:
            with contextlib.suppress(AttributeError):
                delattr(parent, "plotting")


# ---------------------------------------------------------------------------
# (a) Blocked dependency — helper level
# ---------------------------------------------------------------------------


def test_static_png_helper_returns_none_when_nilearn_import_fails(page03, tmp_path) -> None:
    nifti = _write_nifti(tmp_path / "corrp.nii.gz", 0.99)
    with blocked_imports("nilearn"):
        result = page03._render_stat_map_png(
            str(nifti),
            nifti.stat().st_mtime,
            threshold=0.95,
            vmax=1.0,
            cmap="autumn",
            title="blocked",
        )
    assert result is None


def test_interactive_helper_returns_none_when_nilearn_import_fails(
    page03, tmp_path
) -> None:
    nifti = _write_nifti(tmp_path / "tstat.nii.gz", 5.0)
    with blocked_imports("nilearn"):
        result = page03._render_interactive_viewer_html(
            str(nifti),
            nifti.stat().st_mtime,
            threshold=2.3,
            vmax=6.0,
            title="blocked",
        )
    assert result is None


def test_static_png_helper_returns_none_when_pyplot_is_unavailable(
    page03, tmp_path
) -> None:
    """A missing pyplot must return None — never an ``UnboundLocalError``.

    ``nilearn`` stays importable here, so this isolates the pyplot guard and
    proves the cleanup path cannot reference an unbound ``plt``.
    """
    nifti = _write_nifti(tmp_path / "corrp2.nii.gz", 0.99)
    with blocked_imports("matplotlib.pyplot"):
        result = page03._render_stat_map_png(
            str(nifti),
            nifti.stat().st_mtime,
            threshold=0.95,
            vmax=1.0,
            cmap="autumn",
            title="no-pyplot",
        )
    assert result is None


def test_interactive_helper_returns_none_when_nilearn_submodule_fails(
    page03, tmp_path
) -> None:
    """Blocking only ``nilearn.plotting`` must also degrade, not raise."""
    nifti = _write_nifti(tmp_path / "tstat2.nii.gz", 5.0)
    with blocked_imports("nilearn.plotting"):
        result = page03._render_interactive_viewer_html(
            str(nifti),
            nifti.stat().st_mtime,
            threshold=2.3,
            vmax=6.0,
            title="blocked-submodule",
        )
    assert result is None


# ---------------------------------------------------------------------------
# (b) Available dependency — helper level
# ---------------------------------------------------------------------------


def test_static_png_helper_returns_png_bytes_when_available(page03, tmp_path) -> None:
    nifti = _write_nifti(tmp_path / "avail_corrp.nii.gz", 0.99)
    result = page03._render_stat_map_png(
        str(nifti),
        nifti.stat().st_mtime,
        threshold=0.95,
        vmax=1.0,
        cmap="autumn",
        title="available",
    )
    assert isinstance(result, bytes)
    assert result[:8] == b"\x89PNG\r\n\x1a\n"


def test_interactive_helper_returns_html_when_available(page03, tmp_path) -> None:
    nifti = _write_nifti(tmp_path / "avail_tstat.nii.gz", 5.0)
    result = page03._render_interactive_viewer_html(
        str(nifti),
        nifti.stat().st_mtime,
        threshold=2.3,
        vmax=6.0,
        title="available",
    )
    assert isinstance(result, str)
    assert result.strip()


# ---------------------------------------------------------------------------
# (a) Blocked dependency — full page behaviour through AppTest
# ---------------------------------------------------------------------------


def test_seed_fc_viewer_reaches_cluster_analysis_when_nilearn_is_blocked(
    page03, fake_cluster_backend, tmp_path
) -> None:
    _seed_fc_tree(tmp_path)
    with blocked_imports("nilearn"):
        at = _app_test(REPO_ROOT / "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py", tmp_path)
        at.run()

        assert not at.exception, [str(e) for e in at.exception]
        assert any(CLUSTER_BUTTON_LABEL in label for label in _button_labels(at))
        assert INTERACTIVE_FALLBACK_WARNING in _warnings(at)
        # Nothing was rendered, and nothing was executed.
        assert len(at.get("imgs")) == 0
        assert len(at.get("iframe")) == 0
        assert fake_cluster_backend == []


@pytest.mark.parametrize("stat", ["alff", "reho"])
def test_alff_reho_viewer_reaches_cluster_analysis_when_nilearn_is_blocked(
    page03, fake_cluster_backend, tmp_path, stat
) -> None:
    _alff_reho_tree(tmp_path, stat)
    with blocked_imports("nilearn"):
        at = _app_test(
            REPO_ROOT / "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
            tmp_path,
            group_seed_map_type=stat.upper(),
        )
        at.run()

        assert not at.exception, [str(e) for e in at.exception]
        assert any(CLUSTER_BUTTON_LABEL in label for label in _button_labels(at))
        assert INTERACTIVE_FALLBACK_WARNING in _warnings(at)
        assert len(at.get("imgs")) == 0
        assert len(at.get("iframe")) == 0
        assert fake_cluster_backend == []


# ---------------------------------------------------------------------------
# (b) Available dependency — full page behaviour through AppTest
# ---------------------------------------------------------------------------


def test_seed_fc_viewer_renders_maps_without_fallback_warning_when_available(
    page03, fake_cluster_backend, tmp_path
) -> None:
    _seed_fc_tree(tmp_path)
    at = _app_test(
        REPO_ROOT / "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
        tmp_path,
    )
    at.run()

    assert not at.exception, [str(e) for e in at.exception]
    assert any(CLUSTER_BUTTON_LABEL in label for label in _button_labels(at))
    warnings = _warnings(at)
    assert INTERACTIVE_FALLBACK_WARNING not in warnings
    assert not any("Could not render" in w for w in warnings)
    # The corrected-p map PNG and the interactive viewer really rendered.
    assert len(at.get("imgs")) >= 1
    assert len(at.get("iframe")) >= 1
    assert fake_cluster_backend == []


# ---------------------------------------------------------------------------
# (d) Cluster backend availability is never hidden as a nilearn absence
# ---------------------------------------------------------------------------


def test_cluster_backend_stays_available_when_nilearn_is_blocked(page03) -> None:
    from utils import group_cluster_analysis as gca

    with blocked_imports("nilearn"):
        assert page03._HAS_CLUSTER_UTILS is True
        assert callable(page03.run_tfce_cluster)
        assert callable(page03.run_grf_cluster)
        assert page03.run_tfce_cluster is gca.run_tfce_cluster
        assert page03.run_grf_cluster is gca.run_grf_cluster
        assert page03.ClusterResult is gca.ClusterResult


def test_cluster_button_invokes_only_the_fake_backend_when_clicked(
    page03, fake_cluster_backend, tmp_path
) -> None:
    """The button is wired: clicking it calls the (faked) backend exactly once."""
    _seed_fc_tree(tmp_path)
    with blocked_imports("nilearn"):
        at = _app_test(
            REPO_ROOT / "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py",
            tmp_path,
        )
        at.run()
        assert not at.exception, [str(e) for e in at.exception]
        assert fake_cluster_backend == []

        button = next(b for b in at.button if CLUSTER_BUTTON_LABEL in b.label)
        button.click().run()

        assert not at.exception, [str(e) for e in at.exception]
        assert len(fake_cluster_backend) == 1
        call = fake_cluster_backend[0]
        assert {"corrp_path", "tstat_path", "out_dir", "corrp_thr", "k"} <= set(call)


# ---------------------------------------------------------------------------
# (c) seed_viz + the Group Results Summary caller
# ---------------------------------------------------------------------------


def test_seed_preview_returns_none_when_nilearn_is_blocked() -> None:
    from utils import seed_viz

    with blocked_imports("nilearn"):
        assert seed_viz.make_seed_preview_png("sphere:0,0,0,r=6", str(REPO_ROOT)) is None


def test_token_conversion_is_independent_of_visualisation_dependencies() -> None:
    from utils import seed_viz

    with blocked_imports("nilearn", "nibabel", "matplotlib", "matplotlib.pyplot"):
        assert (
            seed_viz.cli_token_to_seed_dir_name("sphere:-46,16,32,r=6,name=dlpfc_l")
            == "sphere--46_16_32_r6"
        )
        assert (
            seed_viz.cli_token_to_seed_dir_name("atlas-4S256Parcels:RH_Cont_Par_1")
            == "atlas-4S256Parcels_parcel-RH_Cont_Par_1"
        )
        assert seed_viz.cli_token_to_seed_dir_name("nifti:/tmp/roi.nii.gz,name=my roi") == (
            "custom-my_roi"
        )


def test_seed_preview_returns_png_for_a_sphere_token_without_network() -> None:
    from utils import seed_viz

    with forbid_network() as attempted:
        result = seed_viz.make_seed_preview_png("sphere:0,0,0,r=6", str(REPO_ROOT))
    assert attempted == []
    assert isinstance(result, bytes)
    assert result[:8] == b"\x89PNG\r\n\x1a\n"


def test_group_results_summary_seed_preview_caller_degrades_gracefully(
    page04, monkeypatch, tmp_path
) -> None:
    """04's seed-ROI path must show its caption instead of raising."""
    out_dir = _seed_fc_tree(tmp_path)
    tstat = out_dir / "randomise_tstat1.nii.gz"
    row = pd.Series(
        {
            "type": "Seed FC",
            "label": SEED_DIR,
            "contrast_idx": 1,
            "contrast_label": "Group × Time interaction",
            "source": "randomise",
            "seed_dir": SEED_DIR,
            "measure": MEASURE,
            "pipeline": PIPELINE,
            "tstat_path": str(tstat),
            "corrp_path": str(out_dir / "randomise_tfce_corrp_tstat1.nii.gz"),
            "corrp_label": "TFCE",
            "out_dir": str(out_dir),
            "summary_json": str(out_dir.parent.parent / "stats_summary.json"),
            "_row_id": "row-1",
        }
    )

    captions: list[str] = []
    images: list[object] = []
    monkeypatch.setattr(page04.st, "caption", lambda body, **kw: captions.append(str(body)))
    monkeypatch.setattr(page04.st, "image", lambda data, **kw: images.append(data))

    with blocked_imports("nilearn"):
        assert page04._render_seed_roi_png(SEED_DIR, str(tmp_path)) is None
        # Must not raise: the card renders its explicit fallback caption.
        page04._render_result_card("row-1", row, tmp_path)

    assert "Could not render seed ROI." in captions
    assert images == []


# ---------------------------------------------------------------------------
# (e) Template resolution/fetch failure is optional visualisation degradation
# ---------------------------------------------------------------------------


def _raise_template_fetch_error(*_args, **_kwargs):
    """Model a template that nilearn would have to download and cannot reach."""
    raise URLError("MNI152 template fetch failed: [Errno 101] Network is unreachable")


def _raise_missing_template_file(*_args, **_kwargs):
    """Model a template volume that is absent or unreadable on disk."""
    raise FileNotFoundError("MNI152_T1_2mm.nii.gz: template volume not found")


def test_seed_preview_returns_none_when_template_resolution_fails(monkeypatch) -> None:
    """A failing MNI template load must return ``None``, never raise.

    The helper imports ``load_mni152_template`` at call time, so patching the
    real function on the real ``nilearn.datasets`` module is what the helper
    actually resolves.  Both realistic shapes are exercised: a fetch/network
    failure and a missing template volume.  ``forbid_network`` additionally
    proves the test itself attempts no connection while doing so.
    """
    from nilearn import datasets as nilearn_datasets

    from utils import seed_viz

    for failure in (_raise_template_fetch_error, _raise_missing_template_file):
        monkeypatch.setattr(
            nilearn_datasets, "load_mni152_template", failure, raising=True
        )
        with forbid_network() as attempted:
            result = seed_viz.make_seed_preview_png("sphere:0,0,0,r=6", str(REPO_ROOT))
        assert result is None, failure.__name__
        assert attempted == [], failure.__name__


def test_group_results_summary_seed_roi_degrades_when_template_fails(
    page04, monkeypatch, tmp_path
) -> None:
    """The 04 caller degrades to ``None`` under the same template failure.

    ``_render_seed_roi_png`` is ``st.cache_data``-wrapped, so a success cached
    by an earlier test in the same session could mask the degraded path; the
    cache is cleared explicitly before the failing call.  The card's caption
    fallback for a ``None`` return is covered by
    ``test_group_results_summary_seed_preview_caller_degrades_gracefully``.
    """
    from nilearn import datasets as nilearn_datasets

    page04._render_seed_roi_png.clear()
    monkeypatch.setattr(
        nilearn_datasets,
        "load_mni152_template",
        _raise_template_fetch_error,
        raising=True,
    )

    with forbid_network() as attempted:
        assert page04._render_seed_roi_png(SEED_DIR, str(tmp_path)) is None
    assert attempted == []
