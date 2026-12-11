"""Stage A graph/network integration contract, focused tests.

Scope is ``neuconn_app/utils/matrix_renderer.py`` and
``neuconn_app/pages_connectivity/network_connectivity.py`` only.

Covers the contract points that must not regress: asymmetric rejection,
diagonal exclusion, NaN/empty handling, edge-cap disclosure, deterministic
layout, measure labels/scales, backward compatibility, and stability of the
existing Network Viewer widget keys.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils.matrix_renderer import (  # noqa: E402
    plot_correlation_heatmap,
    plot_network_and_heatmap_side_by_side,
    plot_network_graph,
    select_graph_edges,
)

PAGE = "neuconn_app/pages_connectivity/network_connectivity.py"
RENDERER = "neuconn_app/utils/matrix_renderer.py"

#: Widget keys that existed before Stage A and must not change.
EXISTING_WIDGET_KEYS = {
    "net_atlas_",
    "net_measure_",
    "net_topn_",
}

#: New Stage A widget keys, which must not collide with the existing ones.
NEW_WIDGET_KEYS = {
    "net_graph_level_",
    "net_graph_thr_",
    "net_graph_cap_",
    "net_graph_layout_",
}

NEW_HELP_KEYS = {
    "Graph level": "control.select_graph_presentation",
    "Graph edge threshold": "control.set_graph_edge_threshold",
    "Graph edge cap": "control.set_graph_edge_cap",
    "Graph layout": "control.select_graph_layout",
}


def _sym(n: int = 4, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    a = rng.random((n, n))
    m = (a + a.T) / 2.0
    np.fill_diagonal(m, 1.0)
    return m


# ---------------------------------------------------------------------------
# Asymmetric rejection
# ---------------------------------------------------------------------------


def test_asymmetric_matrix_is_rejected_for_graph_display() -> None:
    asymmetric = np.array([[1.0, 0.5], [0.2, 1.0]])
    with pytest.raises(ValueError, match="Asymmetric matrix"):
        select_graph_edges(asymmetric)
    with pytest.raises(ValueError, match="Asymmetric matrix"):
        plot_network_graph(asymmetric)


def test_asymmetric_matrix_is_still_allowed_for_the_heatmap() -> None:
    """Only the graph reading requires symmetry."""
    asymmetric = np.array([[1.0, 0.5], [0.2, 1.0]])
    fig = plot_correlation_heatmap(asymmetric)
    assert fig is not None


def test_non_square_matrix_is_rejected() -> None:
    with pytest.raises(ValueError, match="square"):
        select_graph_edges(np.ones((2, 3)))


# ---------------------------------------------------------------------------
# Diagonal / self-edge exclusion
# ---------------------------------------------------------------------------


def test_diagonal_self_edges_are_always_excluded() -> None:
    m = _sym(5)
    edges, report = select_graph_edges(m, threshold=0.0)
    assert report["self_edges_excluded"] == 5
    for i, j, _value in edges:
        assert i < j, "self-edges and duplicate directions must not be emitted"


def test_diagonal_values_never_become_edges() -> None:
    m = np.eye(4)
    edges, report = select_graph_edges(m, threshold=0.0)
    assert edges == []
    assert report["above_threshold"] == 0


# ---------------------------------------------------------------------------
# NaN masking / empty / all-NaN
# ---------------------------------------------------------------------------


def test_non_finite_values_are_masked_and_counted() -> None:
    m = _sym(4)
    m[0, 1] = np.nan
    m[1, 0] = np.nan
    edges, report = select_graph_edges(m, threshold=0.0)
    assert report["nan_masked"] == 2
    assert all(np.isfinite(v) for _i, _j, v in edges)
    assert not any((i, j) == (0, 1) for i, j, _v in edges)


def test_all_nan_matrix_yields_no_edges_and_is_reported() -> None:
    m = np.full((3, 3), np.nan)
    np.fill_diagonal(m, 1.0)
    edges, report = select_graph_edges(m, threshold=0.0)
    assert edges == []
    assert report["drawn"] == 0
    assert report["nan_masked"] == 6


def test_empty_matrix_does_not_raise() -> None:
    m = np.zeros((0, 0))
    edges, report = select_graph_edges(m, threshold=0.0)
    assert edges == []
    assert report["drawn"] == 0


def test_no_edges_above_threshold_warns_but_returns_a_figure() -> None:
    m = np.eye(3)
    with pytest.warns(UserWarning, match="No edges above threshold"):
        fig = plot_network_graph(m, threshold=0.9)
    assert fig is not None


# ---------------------------------------------------------------------------
# Edge cap and disclosure
# ---------------------------------------------------------------------------


def test_edge_cap_keeps_strongest_absolute_values() -> None:
    m = np.array(
        [
            [1.0, 0.9, 0.1],
            [0.9, 1.0, 0.5],
            [0.1, 0.5, 1.0],
        ]
    )
    edges, report = select_graph_edges(m, threshold=0.05, max_edges=1)
    assert len(edges) == 1
    assert edges[0][2] == pytest.approx(0.9)
    # Three off-diagonal pairs exceed 0.05: (0,1)=0.9, (0,2)=0.1, (1,2)=0.5.
    assert report["above_threshold"] == 3
    assert report["omitted_by_cap"] == 2
    assert report["drawn"] == 1


def test_edge_cap_tie_break_is_deterministic() -> None:
    m = np.array(
        [
            [1.0, 0.5, 0.5, 0.5],
            [0.5, 1.0, 0.5, 0.5],
            [0.5, 0.5, 1.0, 0.5],
            [0.5, 0.5, 0.5, 1.0],
        ]
    )
    first, _ = select_graph_edges(m, threshold=0.05, max_edges=2)
    second, _ = select_graph_edges(m, threshold=0.05, max_edges=2)
    assert first == second
    # Ties resolve on (i, j), so the lowest index pair wins.
    assert [e[:2] for e in first] == [(0, 1), (0, 2)]


def test_edge_cap_omission_is_disclosed_on_the_figure() -> None:
    m = _sym(6)
    fig, report = plot_network_graph(m, threshold=0.0, max_edges=1, return_report=True)
    assert report["omitted_by_cap"] > 0
    assert "omitted by the edge cap" in fig.layout.title.text


def test_negative_edge_cap_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_edges"):
        select_graph_edges(_sym(3), max_edges=-1)


# ---------------------------------------------------------------------------
# Deterministic layout
# ---------------------------------------------------------------------------


def test_layout_is_deterministic_for_the_same_input() -> None:
    m = _sym(6)
    a = plot_network_graph(m, threshold=0.0, layout_type="spring")
    b = plot_network_graph(m, threshold=0.0, layout_type="spring")
    assert [list(t.x) for t in a.data] == [list(t.x) for t in b.data]
    assert [list(t.y) for t in a.data] == [list(t.y) for t in b.data]


@pytest.mark.parametrize("layout", ["spring", "circular", "kamada_kawai"])
def test_every_supported_layout_renders(layout: str) -> None:
    fig = plot_network_graph(_sym(5), threshold=0.0, layout_type=layout)
    assert fig is not None


# ---------------------------------------------------------------------------
# Measure labels and scales
# ---------------------------------------------------------------------------


def test_value_label_replaces_the_raw_r_wording() -> None:
    m = _sym(3)
    fig = plot_correlation_heatmap(m, value_label="Fisher z")
    assert fig.data[0].colorbar.title.text == "Fisher z"
    hover = fig.data[0].hovertext[0][1]
    assert "Fisher z =" in hover
    assert "r =" not in hover


def test_group_t_statistic_label_never_claims_a_correlation() -> None:
    fig = plot_correlation_heatmap(_sym(3), value_label="t", diverging=True)
    hover = fig.data[0].hovertext[0][1]
    assert "t =" in hover
    assert "r =" not in hover


def test_diverging_flag_controls_the_zero_anchor() -> None:
    m = _sym(3)
    assert plot_correlation_heatmap(m, diverging=True).data[0].zmid == 0
    assert plot_correlation_heatmap(m, diverging=False).data[0].zmid is None


def test_explicit_color_range_overrides_auto_scale() -> None:
    fig = plot_correlation_heatmap(_sym(3), color_range=(-2.0, 3.0))
    assert fig.data[0].zmin == -2.0
    assert fig.data[0].zmax == 3.0


def test_invalid_color_range_is_rejected() -> None:
    with pytest.raises(ValueError, match="color_range"):
        plot_correlation_heatmap(_sym(3), color_range=(1.0, 1.0))


def test_all_nan_matrix_falls_back_to_a_usable_colour_range() -> None:
    """A matrix with no finite value at all cannot define a range."""
    m = np.full((3, 3), np.nan)
    fig = plot_correlation_heatmap(m, auto_scale=True)
    assert fig.data[0].zmin == -1.0
    assert fig.data[0].zmax == 1.0


def test_constant_matrix_widens_the_colour_range_instead_of_collapsing() -> None:
    m = np.full((3, 3), 0.5)
    fig = plot_correlation_heatmap(m, auto_scale=True)
    assert fig.data[0].zmin == pytest.approx(-0.5)
    assert fig.data[0].zmax == pytest.approx(1.5)


def test_graph_edge_hover_uses_the_supplied_label() -> None:
    fig = plot_network_graph(_sym(4), threshold=0.0, value_label="Fisher z")
    texts = [t.text for t in fig.data if isinstance(getattr(t, "text", None), str)]
    assert texts, "expected at least one edge hover text"
    assert any("Fisher z =" in t for t in texts)
    assert not any(t.startswith("r =") for t in texts)


# ---------------------------------------------------------------------------
# edge_mask
# ---------------------------------------------------------------------------


def test_edge_mask_restricts_candidates() -> None:
    m = _sym(4)
    mask = np.zeros_like(m, dtype=bool)
    mask[0, 1] = mask[1, 0] = True
    edges, report = select_graph_edges(m, threshold=0.0, edge_mask=mask)
    assert [(i, j) for i, j, _v in edges] == [(0, 1)]
    assert report["drawn"] == 1


def test_edge_mask_shape_is_validated() -> None:
    with pytest.raises(ValueError, match="edge_mask shape"):
        select_graph_edges(_sym(4), edge_mask=np.zeros((2, 2), dtype=bool))


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------


def test_existing_call_signatures_still_work() -> None:
    m = _sym(4)
    assert plot_correlation_heatmap(m) is not None
    assert plot_network_graph(m) is not None
    assert plot_network_and_heatmap_side_by_side(m) is not None
    assert plot_correlation_heatmap(m, roi_labels=["a", "b", "c", "d"]) is not None


def test_default_value_label_remains_r() -> None:
    fig = plot_correlation_heatmap(_sym(3))
    assert fig.data[0].colorbar.title.text == "r"


def test_no_deprecated_matplotlib_get_cmap_remains() -> None:
    text = (REPO_ROOT / RENDERER).read_text(encoding="utf-8")
    assert "matplotlib.cm" not in text
    assert "get_cmap" not in text
    assert "colormaps[" in text


# ---------------------------------------------------------------------------
# Network Viewer: import fix and widget-key stability
# ---------------------------------------------------------------------------


def _page_text() -> str:
    return (REPO_ROOT / PAGE).read_text(encoding="utf-8")


def test_network_inference_imports_utils_seed_catalog() -> None:
    text = _page_text()
    assert "from utils.seed_catalog import _infer_network" in text
    assert "from neuconn_app.utils.seed_catalog import" not in text


def test_import_failure_is_not_swallowed_into_no_network_labels() -> None:
    """A broken dependency must surface, not masquerade as a label-less atlas."""
    tree = ast.parse(_page_text())
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_infer_network_labels"
    )
    handlers = [
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.ExceptHandler)
    ]
    assert handlers == [], (
        "_infer_network_labels must not catch exceptions: an import failure "
        "would otherwise be reported as 'no network labels'"
    )


def test_import_works_in_both_run_modes() -> None:
    import importlib

    sys.path.insert(0, str(REPO_ROOT))
    module = importlib.import_module("neuconn_app.utils.seed_catalog")
    assert module._infer_network("4S256Parcels", "LH_Vis_3") == "Vis"


def test_existing_widget_keys_are_unchanged() -> None:
    text = _page_text()
    for key in EXISTING_WIDGET_KEYS:
        assert f'key=f"{key}{{PAGE_KEY}}' in text, key


def test_new_widget_keys_do_not_collide_with_existing_ones() -> None:
    text = _page_text()
    for key in NEW_WIDGET_KEYS:
        # The threshold key is bound to a local ``thr_key`` so it can be clamped
        # before the widget is created; the other three remain inline.
        assert f'f"{key}{{PAGE_KEY}}' in text, key
    assert not (NEW_WIDGET_KEYS & EXISTING_WIDGET_KEYS)


def test_new_widget_keys_are_all_wired_to_a_widget() -> None:
    text = _page_text()
    for key in NEW_WIDGET_KEYS:
        if key == "net_graph_thr_":
            assert "key=thr_key" in text
        else:
            assert f'key=f"{key}{{PAGE_KEY}}' in text, key


def test_graph_controls_carry_their_own_canonical_keys() -> None:
    import ui_help_registry as registry
    from utils import ui_help

    controls = {
        c.label: c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source == PAGE and c.label in NEW_HELP_KEYS
    }
    assert set(controls) == set(NEW_HELP_KEYS), sorted(controls)
    for label, key in NEW_HELP_KEYS.items():
        assert controls[label].attached_canonical_key == key, label
        assert ui_help.has(key), key


def test_graph_presentation_uses_the_page_aggregation_not_the_substring_helper() -> None:
    text = _page_text()
    assert "_aggregate_to_networks(" in text
    assert "matrix_renderer import plot_network_graph" in text
    assert "matrix_renderer import aggregate_to_networks" not in text
    assert "from utils.matrix_renderer import aggregate_to_networks" not in text


def test_graph_presentation_uses_plotly_chart_only() -> None:
    tree = ast.parse(_page_text())
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_render_graph_presentation"
    )
    calls = {
        node.func.attr
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "plotly_chart" in calls
    assert "components" not in calls
    assert "iframe" not in calls


# ---------------------------------------------------------------------------
# Stage A reviewer fixes
# ---------------------------------------------------------------------------


def test_asymmetric_edge_mask_is_rejected() -> None:
    """An asymmetric mask would make the undirected graph depend on visit order."""
    m = np.array([[1.0, 0.5], [0.5, 1.0]])
    asymmetric = np.array([[True, True], [False, True]])
    with pytest.raises(ValueError, match="edge_mask must be symmetric"):
        select_graph_edges(m, threshold=0.0, edge_mask=asymmetric)


def test_symmetric_edge_mask_is_accepted() -> None:
    m = np.array([[1.0, 0.5], [0.5, 1.0]])
    symmetric = np.array([[True, True], [True, True]])
    edges, report = select_graph_edges(m, threshold=0.0, edge_mask=symmetric)
    assert [(i, j) for i, j, _v in edges] == [(0, 1)]
    assert report["drawn"] == 1


def test_asymmetric_edge_mask_is_rejected_through_the_graph_helper() -> None:
    m = np.array([[1.0, 0.5], [0.5, 1.0]])
    asymmetric = np.array([[True, True], [False, True]])
    with pytest.raises(ValueError, match="edge_mask must be symmetric"):
        plot_network_graph(m, threshold=0.0, edge_mask=asymmetric)


def test_values_above_one_do_not_collapse_into_one_colour() -> None:
    """A data-derived range must not squeeze >1 values into a [-1, 1] scale."""
    import importlib

    page = importlib.import_module("pages_connectivity.network_connectivity")
    m = np.array([[1.0, 2.5], [2.5, 1.0]])
    color_range, abs_max = page._graph_color_range(m, "pearson")
    assert abs_max == pytest.approx(2.5)
    assert color_range == (-2.5, 2.5)
    # A value of 2.5 must not be clipped to the top of a [-1, 1] scale.
    assert color_range[1] > 1.0


def test_unsigned_measures_use_a_zero_based_colour_range() -> None:
    import importlib

    page = importlib.import_module("pages_connectivity.network_connectivity")
    m = np.array([[1.0, 2.5], [2.5, 1.0]])
    color_range, abs_max = page._graph_color_range(m, "plv")
    assert abs_max == pytest.approx(2.5)
    assert color_range == (0.0, 2.5)


def test_signed_measures_use_a_symmetric_colour_range() -> None:
    import importlib

    page = importlib.import_module("pages_connectivity.network_connectivity")
    m = np.array([[1.0, 0.8], [0.8, 1.0]])
    color_range, _abs_max = page._graph_color_range(m, "spearman")
    assert color_range[0] == -color_range[1]


def test_degenerate_range_uses_a_safe_positive_fallback() -> None:
    import importlib

    page = importlib.import_module("pages_connectivity.network_connectivity")
    for mat in (np.full((2, 2), np.nan), np.zeros((2, 2))):
        color_range, abs_max = page._graph_color_range(mat, "pearson")
        assert abs_max == 1.0
        assert color_range[0] < color_range[1]
        assert color_range[1] > 0


def test_graph_threshold_slider_maximum_is_data_derived() -> None:
    """The slider maximum must come from the range, not a fixed 1.0."""
    text = (REPO_ROOT / PAGE).read_text(encoding="utf-8")
    assert "max_value=float(thr_max)" in text
    assert "max_value=1.0" not in text
    assert "thr_max = max(abs_max, 0.3)" in text


def test_graph_threshold_slider_keeps_default_min_step_and_key() -> None:
    text = (REPO_ROOT / PAGE).read_text(encoding="utf-8")
    block = text.split('"Graph edge threshold"', 1)[1][:400]
    assert "min_value=0.0" in block
    assert "step=0.05" in block
    # The default is preserved as the fallback when nothing is stored yet.
    assert 'st.session_state.get(thr_key, 0.3)' in text
    assert "key=thr_key" in block


def test_stored_threshold_is_clamped_before_the_slider_is_created() -> None:
    """A range shrink must not leave an out-of-range stored value behind."""
    text = (REPO_ROOT / PAGE).read_text(encoding="utf-8")
    assert 'thr_key = f"net_graph_thr_{PAGE_KEY}_{pipeline}"' in text
    assert "stored = st.session_state.get(thr_key, 0.3)" in text
    assert "clamped = min(max(stored_value, 0.0), float(thr_max))" in text
    # The clamped value is written back before the widget exists, so Streamlit
    # never sees an out-of-range session-state value for this key.
    assert "if clamped != stored_value:" in text
    assert "st.session_state[thr_key] = clamped" in text
    # The clamp must precede the slider creation.
    clamp_at = text.index("st.session_state[thr_key] = clamped")
    slider_at = text.index('"Graph edge threshold"')
    assert clamp_at < slider_at


def test_clamp_preserves_the_default_when_nothing_is_stored() -> None:
    text = (REPO_ROOT / PAGE).read_text(encoding="utf-8")
    assert "st.session_state.get(thr_key, 0.3)" in text
    # A non-numeric or non-finite stored value also falls back to the default.
    assert "stored_value = 0.3" in text
    assert "if not np.isfinite(stored_value):" in text


def test_clamp_shrinks_a_wide_stored_value_into_a_narrow_range() -> None:
    """The documented scenario: wide range first, narrower range afterwards."""
    import importlib

    page = importlib.import_module("pages_connectivity.network_connectivity")
    wide = np.array([[1.0, 2.5], [2.5, 1.0]])
    narrow = np.array([[1.0, 0.4], [0.4, 1.0]])

    _wide_range, wide_max = page._graph_color_range(wide, "pearson")
    _narrow_range, narrow_max = page._graph_color_range(narrow, "pearson")
    assert wide_max > narrow_max

    # A threshold chosen under the wide range exceeds the narrow maximum.
    stored_value = float(wide_max)
    thr_max = max(narrow_max, 0.3)
    clamped = min(max(stored_value, 0.0), float(thr_max))
    assert clamped == pytest.approx(thr_max)
    assert clamped < stored_value


def test_graph_passes_the_measure_aware_colour_range() -> None:
    text = (REPO_ROOT / PAGE).read_text(encoding="utf-8")
    assert "color_range=color_range" in text
    assert "_graph_color_range(graph_mat, measure)" in text
