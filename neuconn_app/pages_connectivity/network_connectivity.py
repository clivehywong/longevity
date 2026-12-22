"""Network connectivity viewer — reads from XCP-D + derivatives/connectivity/.

Shows the full parcel × parcel relmat as a heatmap, optional network
aggregation, top-edges table, and a Pearson sanity panel.
Pipeline selector persists via ``viewer_pipeline_net_conn`` session-state key.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent.parent))

from utils import ui_help

from utils.connectivity_viewer import (
    KNOWN_MEASURES,
    CORRELATION_TYPE,
    pipeline_picker,
    subject_session_pickers,
    list_available_atlases_network,
    list_available_measures,
    load_relmat,
    network_dir,
    resolve_project_root,
)

PAGE_KEY = "net_conn"


# ============================================================================
# Cached loaders
# ============================================================================


@st.cache_data(ttl=60)
def _list_atlases(
    bids_root_str: str, pipeline: str, subject: str, session: str
) -> list[str]:
    return list_available_atlases_network(
        Path(bids_root_str), pipeline, subject, session
    )


@st.cache_data(ttl=60)
def _list_measures(
    bids_root_str: str, pipeline: str, subject: str, session: str, atlas: str
) -> list[str]:
    return list_available_measures(
        Path(bids_root_str), pipeline, subject, session, atlas
    )


# ============================================================================
# Network aggregation helper
# ============================================================================


def _infer_network_labels(atlas: str, labels: list[str]) -> list[Optional[str]]:
    """Return per-parcel network names using SeedCatalog logic, or None.

    The import deliberately does **not** swallow failures. A missing or broken
    ``utils.seed_catalog`` must surface as an error, not as "this atlas has no
    network labels" — the page would otherwise report a legitimate-looking
    message for what is really a broken dependency, and the aggregation
    expander would silently disappear.

    ``_infer_network`` itself returns ``None`` per label for atlases whose
    labels carry no network (for example Glasser); that genuine result is
    handled by the caller, which reports it explicitly.
    """
    from utils.seed_catalog import _infer_network

    return [_infer_network(atlas, lbl) for lbl in labels]


def _aggregate_to_networks(
    mat: np.ndarray, labels: list[str], net_labels: list[Optional[str]]
) -> tuple[np.ndarray, list[str]]:
    """Aggregate parcel matrix to network × network by mean within blocks."""
    networks: dict[str, list[int]] = {}
    for i, net in enumerate(net_labels):
        key = net if net is not None else "Unknown"
        networks.setdefault(key, []).append(i)

    net_names = sorted(networks.keys())
    n = len(net_names)
    agg = np.zeros((n, n))
    for i, net_i in enumerate(net_names):
        for j, net_j in enumerate(net_names):
            idx_i = networks[net_i]
            idx_j = networks[net_j]
            sub = mat[np.ix_(idx_i, idx_j)]
            if i == j:
                # Within-network: exclude diagonal
                mask = ~np.eye(len(idx_i), dtype=bool)
                vals = sub[mask] if len(idx_i) > 1 else sub.flatten()
            else:
                vals = sub.flatten()
            agg[i, j] = float(np.nanmean(vals)) if vals.size > 0 else np.nan
    return agg, net_names


# ============================================================================
# Heatmap renderer
# ============================================================================


def _plot_heatmap(mat: np.ndarray, labels: list[str], title: str, measure: str) -> None:
    try:
        import plotly.express as px
    except ImportError:
        st.warning("plotly not available — cannot render heatmap.")
        return

    is_corr = measure in CORRELATION_TYPE
    abs_max = float(np.nanpercentile(np.abs(mat), 99)) if is_corr else None
    zmin = -abs_max if is_corr else None
    zmax = abs_max if is_corr else None
    colorscale = "RdBu_r" if is_corr else "Viridis"

    n = len(labels)
    fig = px.imshow(
        mat,
        x=labels,
        y=labels,
        color_continuous_scale=colorscale,
        zmin=zmin,
        zmax=zmax,
        title=title,
        aspect="equal" if n <= 100 else "auto",
    )
    fig.update_layout(
        height=max(500, min(900, n * 4)),
        margin=dict(l=10, r=10, t=40, b=10),
        coloraxis_colorbar=dict(title=measure),
    )
    if n > 50:
        fig.update_xaxes(showticklabels=False)
        fig.update_yaxes(showticklabels=False)
    st.plotly_chart(fig, use_container_width=True)


# ============================================================================
# Top-edges table
# ============================================================================


def _render_top_edges(
    mat: np.ndarray,
    labels: list[str],
    net_labels: list[Optional[str]],
    top_n: int = 30,
) -> None:
    n = len(labels)
    rows = []
    for i in range(n):
        for j in range(i + 1, n):
            rows.append(
                {
                    "parcel_i": labels[i],
                    "parcel_j": labels[j],
                    "value": mat[i, j],
                    "network_i": net_labels[i] or "",
                    "network_j": net_labels[j] or "",
                }
            )
    if not rows:
        return
    df = pd.DataFrame(rows)
    df = df.reindex(df["value"].abs().nlargest(top_n).index)
    df["value"] = df["value"].round(4)
    st.dataframe(df.reset_index(drop=True), use_container_width=True)


def _render_graph_presentation(
    mat: np.ndarray,
    labels: list[str],
    net_labels: list[Optional[str]],
    atlas: str,
    measure: str,
    pipeline: str,
    subject: str,
    session: str,
) -> None:
    """Optional graph presentation of the already-loaded matrix.

    Uses the page's own atlas-aware aggregation (``_aggregate_to_networks``);
    it deliberately does not call ``utils.matrix_renderer.aggregate_to_networks``,
    whose substring-based Yeo guess would mislabel this atlas.

    Rendering is ``st.plotly_chart`` only: no iframe and no external request.
    """
    from utils.matrix_renderer import plot_network_graph

    is_corr = measure in CORRELATION_TYPE
    value_label = measure if is_corr else _measure_value_label(measure)

    col_level, col_thr, col_cap, col_layout = st.columns([2, 2, 2, 2])

    with col_level:
        level = st.selectbox(
            "Graph level",
            options=["Parcel", "Network"],
            key=f"net_graph_level_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.select_graph_presentation"),
        )

    # The plotted matrix depends on the level, so it is resolved before the
    # remaining controls: the threshold slider's maximum comes from the same
    # measure-aware colour range the graph is drawn with.
    if level == "Network":
        if all(n is None for n in net_labels):
            st.info(
                f"Atlas **{atlas}** has no network labels — cannot draw a "
                "network-level graph."
            )
            return
        graph_mat, graph_labels = _aggregate_to_networks(mat, labels, net_labels)
        graph_title = f"Network graph ({atlas} — {measure})"
    else:
        graph_mat, graph_labels = mat, labels
        graph_title = f"Parcel graph ({atlas} — {measure})"

    color_range, abs_max = _graph_color_range(graph_mat, measure)

    # Floor the slider maximum at the preserved default so the control stays
    # valid when the observed range is narrower than 0.3.
    thr_max = max(abs_max, 0.3)

    # Clamp any previously stored threshold into the current range. Switching
    # from a wide measure range to a narrower one would otherwise leave an
    # out-of-range value in session state, which Streamlit rejects when the
    # slider is created. The 0.3 default is preserved when nothing is stored.
    thr_key = f"net_graph_thr_{PAGE_KEY}_{pipeline}"
    stored = st.session_state.get(thr_key, 0.3)
    try:
        stored_value = float(stored)
    except (TypeError, ValueError):
        stored_value = 0.3
    if not np.isfinite(stored_value):
        stored_value = 0.3
    clamped = min(max(stored_value, 0.0), float(thr_max))
    if clamped != stored_value:
        st.session_state[thr_key] = clamped

    with col_thr:
        threshold = st.slider(
            "Graph edge threshold",
            min_value=0.0,
            max_value=float(thr_max),
            value=clamped,
            step=0.05,
            key=thr_key,
            help=ui_help.resolve_tooltip("control.set_graph_edge_threshold"),
        )
    with col_cap:
        max_edges = st.number_input(
            "Graph edge cap",
            min_value=1,
            max_value=5000,
            value=200,
            step=10,
            key=f"net_graph_cap_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.set_graph_edge_cap"),
        )
    with col_layout:
        layout_type = st.selectbox(
            "Graph layout",
            options=["spring", "circular", "kamada_kawai"],
            key=f"net_graph_layout_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.select_graph_layout"),
        )

    try:
        fig, report = plot_network_graph(
            graph_mat,
            roi_labels=graph_labels,
            title=graph_title,
            threshold=float(threshold),
            layout_type=layout_type,
            show_labels=len(graph_labels) <= 60,
            value_label=value_label,
            diverging=is_corr,
            color_range=color_range,
            max_edges=int(max_edges),
            return_report=True,
        )
    except ValueError as exc:
        st.warning(f"Graph unavailable: {exc}")
        return

    st.plotly_chart(fig, use_container_width=True)

    disclosure = (
        f"{report['drawn']} edge(s) drawn of {report['above_threshold']} above "
        f"threshold"
    )
    if report["omitted_by_cap"]:
        disclosure += f"; **{report['omitted_by_cap']} omitted by the edge cap**"
    if report["nan_masked"]:
        disclosure += f"; {report['nan_masked']} non-finite value(s) masked"
    disclosure += f"; {report['self_edges_excluded']} self-edge(s) excluded"
    st.caption(disclosure)


def _graph_color_range(
    mat: np.ndarray, measure: str
) -> tuple[tuple[float, float], float]:
    """Measure-aware colour range for the graph, matching the heatmap.

    Signed correlation measures get a symmetric ``(-abs_max, +abs_max)`` range;
    unsigned / non-correlation measures get ``(0, abs_max)``. ``abs_max`` is the
    99th percentile of the finite absolute values, exactly as the heatmap uses,
    so a matrix whose values exceed 1 is not squeezed into a ``[-1, 1]`` scale
    where everything above 1 would collapse to one colour.

    A degenerate range (no finite value, or a non-positive maximum) falls back to
    a safe positive 1.0 rather than producing an invalid colour scale.

    Returns:
        ``((vmin, vmax), abs_max)``
    """
    finite = np.abs(mat[np.isfinite(mat)])
    abs_max = float(np.percentile(finite, 99)) if finite.size else 0.0
    if not np.isfinite(abs_max) or abs_max <= 0.0:
        abs_max = 1.0

    if measure in CORRELATION_TYPE:
        return (-abs_max, abs_max), abs_max
    return (0.0, abs_max), abs_max


def _measure_value_label(measure: str) -> str:
    """Human label for a non-correlation measure, never a raw-r claim."""
    return {
        "partial_correlation": "partial r",
        "plv": "PLV",
        "wpli": "wPLI",
        "coherence": "coherence",
        "amplitude_envelope_correlation": "AEC",
        "mutual_information": "mutual information",
    }.get(measure, measure)


# ============================================================================
# Main render
# ============================================================================


def render() -> None:
    with st.expander("About this page", expanded=False):
        st.caption(ui_help.resolve_documentation("page.analysis"))

    """Main page render function."""
    st.header("🧩 Network Connectivity")

    # Every helper below resolves ``<root>/derivatives/...``, so this must be
    # the project root. ``paths.bids_dir`` is the BIDS subdirectory and has no
    # derivatives of its own; the repository-parent fallback would read an
    # unrelated tree. ``resolve_project_root`` is the single canonical source.
    bids_root = resolve_project_root(st.session_state.get("config"))

    # ── Top selector row ──────────────────────────────────────────────────
    pipeline = pipeline_picker(PAGE_KEY)
    subject, session = subject_session_pickers(bids_root, pipeline, PAGE_KEY)
    if subject is None or session is None:
        return

    # ── Atlas + measure selectors ─────────────────────────────────────────
    atlases = _list_atlases(str(bids_root), pipeline, subject, session)
    if not atlases:
        st.info(
            "No network connectivity outputs found.  "
            "Run the connectivity pipeline first."
        )
        return

    col_atlas, col_measure, col_topn = st.columns([2, 2, 1])
    with col_atlas:
        atlas = st.selectbox(
            "Atlas",
            options=atlases,
            key=f"net_atlas_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.select_analysis_item"),
        )
    measures = _list_measures(str(bids_root), pipeline, subject, session, atlas)
    if not measures:
        measures = KNOWN_MEASURES  # fallback to full list
    with col_measure:
        measure = st.selectbox(
            "Measure",
            options=measures,
            key=f"net_measure_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.select_analysis_item"),
        )
    with col_topn:
        top_n = st.number_input(
            "Top edges",
            min_value=5,
            max_value=500,
            value=30,
            key=f"net_topn_{PAGE_KEY}_{pipeline}",
            help=ui_help.resolve_tooltip("control.set_display_option"),
        )

    # ── Load matrix ──────────────────────────────────────────────────────
    mat, labels = load_relmat(str(bids_root), pipeline, subject, session, atlas, measure)
    if mat is None or labels is None:
        st.warning(
            f"Relmat file not found for {subject}/{session}/{pipeline} — "
            f"atlas={atlas}, measure={measure}."
        )
        return

    net_labels = _infer_network_labels(atlas, labels)

    st.caption(
        f"Pipeline: **{pipeline}** | {subject} / {session} | "
        f"Atlas: **{atlas}** | Measure: **{measure}** | "
        f"Shape: {mat.shape[0]} × {mat.shape[1]}"
    )

    # ── Main heatmap ──────────────────────────────────────────────────────
    _plot_heatmap(mat, labels, f"{atlas} — {measure}", measure)

    # ── Network aggregation ───────────────────────────────────────────────
    with st.expander("🔗 Network aggregation"):
        if all(n is None for n in net_labels):
            st.info(f"Atlas **{atlas}** has no network labels — cannot aggregate.")
        else:
            agg_mat, net_names = _aggregate_to_networks(mat, labels, net_labels)
            _plot_heatmap(
                agg_mat, net_names,
                f"Network × Network ({atlas} — {measure})", measure
            )

    # ── Optional graph presentation ──────────────────────────────────────
    with st.expander("🕸️ Graph presentation"):
        _render_graph_presentation(
            mat, labels, net_labels, atlas, measure, pipeline, subject, session
        )

    # ── Top edges ─────────────────────────────────────────────────────────
    with st.expander(f"📋 Top {top_n} edges by |value|"):
        _render_top_edges(mat, labels, net_labels, int(top_n))

    # ── Compare-with-Pearson ─────────────────────────────────────────────
    if measure != "pearson":
        pearson_mat, _ = load_relmat(
            str(bids_root), pipeline, subject, session, atlas, "pearson"
        )
        if pearson_mat is not None:
            with st.expander("📈 Sanity: scatter vs Pearson"):
                try:
                    import plotly.express as px
                    n_labels = len(labels)
                    idx = np.triu_indices(n_labels, k=1)
                    vals_current = mat[idx]
                    vals_pearson = pearson_mat[idx]
                    scatter_df = pd.DataFrame(
                        {"pearson": vals_pearson, measure: vals_current}
                    )
                    fig = px.scatter(
                        scatter_df.sample(min(5000, len(scatter_df)), random_state=0),
                        x="pearson",
                        y=measure,
                        opacity=0.3,
                        title=f"{measure} vs Pearson (upper triangle, up to 5000 pts)",
                        trendline="ols",
                    )
                    st.plotly_chart(fig, use_container_width=True)
                except Exception as exc:
                    st.warning(f"Scatter plot unavailable: {exc}")


# ============================================================================
# Entry Point
# ============================================================================

if __name__ == "__main__":
    render()
