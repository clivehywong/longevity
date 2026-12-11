"""
Correlation Matrix Visualization Component

Interactive heatmap and network graph visualizations for correlation matrices
with Streamlit integration. Supports multiple colormaps, thresholding,
hierarchical clustering, and network layout algorithms.

Key Features:
- Interactive plotly heatmaps with hover and zoom/pan
- Network graph visualization with customizable layouts
- Threshold filtering and colormap selection
- Hierarchical clustering
- Export to PNG, SVG, or HTML
- Handles 256×256 DiFuMo and smaller network-level matrices
"""

import numpy as np
import pandas as pd
from typing import Any, Dict, List, Optional, Tuple, Union
from pathlib import Path
import warnings

import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
import networkx as nx
from scipy.cluster.hierarchy import dendrogram, linkage
from scipy.spatial.distance import pdist, squareform

from utils import ui_help


def validate_correlation_matrix(
    corr_matrix: np.ndarray,
    roi_labels: Optional[List[str]] = None
) -> Tuple[bool, str]:
    """
    Validate correlation matrix structure.

    Args:
        corr_matrix: (N, N) correlation matrix
        roi_labels: Optional list of N ROI labels

    Returns:
        (is_valid, error_message)
    """
    if not isinstance(corr_matrix, np.ndarray):
        return False, "Input must be numpy array"

    if len(corr_matrix.shape) != 2:
        return False, f"Expected 2D array, got {len(corr_matrix.shape)}D"

    n, m = corr_matrix.shape
    if n != m:
        return False, f"Matrix must be square, got {n}×{m}"

    # Check diagonal is ~1 (self-correlation)
    diag = np.diag(corr_matrix)
    if not np.allclose(diag, 1.0, atol=0.1):
        warnings.warn(f"Matrix diagonal not ~1.0 (range: {diag.min():.3f} to {diag.max():.3f})")

    # Check symmetry
    if not np.allclose(corr_matrix, corr_matrix.T, atol=1e-10):
        warnings.warn("Matrix not symmetric (may be directed connectivity)")

    if roi_labels is not None and len(roi_labels) != n:
        return False, f"ROI labels count ({len(roi_labels)}) != matrix size ({n})"

    return True, ""


def load_correlation_matrix(
    filepath: Union[str, Path]
) -> Tuple[np.ndarray, List[str]]:
    """
    Load correlation matrix from TSV or CSV file.

    Args:
        filepath: Path to TSV/CSV file with ROI labels as first column/row

    Returns:
        (correlation_matrix, roi_labels)
    """
    filepath = Path(filepath)

    if filepath.suffix == ".tsv":
        df = pd.read_csv(filepath, sep="\t", index_col=0)
    else:
        df = pd.read_csv(filepath, index_col=0)

    roi_labels = list(df.index)
    corr_matrix = df.values.astype(np.float32)

    return corr_matrix, roi_labels


def get_hierarchical_clustering_order(
    corr_matrix: np.ndarray
) -> List[int]:
    """
    Get hierarchical clustering order for reordering matrix rows/columns.

    Args:
        corr_matrix: (N, N) correlation matrix

    Returns:
        List of indices in clustered order
    """
    distance_matrix = 1 - np.abs(corr_matrix)
    condensed_dist = pdist(corr_matrix, metric="euclidean")
    linkage_matrix = linkage(condensed_dist, method="ward")

    dendro = dendrogram(linkage_matrix, no_plot=True)
    return dendro["leaves"]


def _resolve_color_range(
    matrix_display: np.ndarray,
    auto_scale: bool,
    color_range: Optional[Tuple[float, float]] = None,
) -> Tuple[float, float]:
    """Resolve the (vmin, vmax) pair for a matrix colour scale.

    An explicit ``color_range`` always wins. Otherwise ``auto_scale`` uses the
    observed finite data range, and the historical ``[-1, 1]`` default applies.
    An all-NaN or empty matrix falls back to ``(-1, 1)`` rather than raising, so
    a degenerate matrix still renders an axis.
    """
    if color_range is not None:
        low, high = float(color_range[0]), float(color_range[1])
        if not np.isfinite(low) or not np.isfinite(high) or low >= high:
            raise ValueError(
                f"color_range must be two finite values with min < max, got {color_range!r}"
            )
        return low, high

    if not auto_scale:
        return -1.0, 1.0

    finite = matrix_display[np.isfinite(matrix_display)]
    if finite.size == 0:
        return -1.0, 1.0
    vmin, vmax = float(np.min(finite)), float(np.max(finite))
    if vmin == vmax:
        # A constant matrix cannot define a range; widen symmetrically.
        return vmin - 1.0, vmax + 1.0
    return vmin, vmax


def _format_value(value: float, value_label: str) -> str:
    """Render one matrix value for hover text without assuming it is a raw r."""
    if value_label == "r":
        return f"r = {value:.3f}"
    return f"{value_label} = {value:.3f}"


def _report_nan(matrix: np.ndarray, label: str) -> int:
    """Warn about non-finite entries and return how many were masked."""
    masked = int(np.count_nonzero(~np.isfinite(matrix)))
    if masked:
        warnings.warn(
            f"{label}: {masked} non-finite value(s) masked and excluded from display"
        )
    return masked


def plot_correlation_heatmap(
    corr_matrix: np.ndarray,
    roi_labels: Optional[List[str]] = None,
    title: str = "Correlation Matrix",
    colormap: str = "RdBu",
    threshold: float = 0.0,
    sort_method: Optional[str] = None,
    figsize: Tuple[int, int] = (800, 800),
    auto_scale: bool = False,
    value_label: str = "r",
    diverging: bool = True,
    color_range: Optional[Tuple[float, float]] = None,
) -> go.Figure:
    """
    Create interactive correlation heatmap with plotly.

    Args:
        corr_matrix: (N, N) matrix of values to display
        roi_labels: List of N ROI labels (auto-generated if None)
        title: Figure title
        colormap: 'RdBu', 'coolwarm', 'viridis', 'icefire', 'Spectral'
        threshold: Hide values with |value| < threshold (set to NaN)
        sort_method: None, 'hierarchical', 'by_mean_connectivity'
        figsize: (width, height) in pixels
        auto_scale: If True, scale to actual data range; else use [-1, 1]
        value_label: Name used in hover text and the colour bar. Defaults to
            ``"r"`` for backward compatibility; Fisher-z or group t-statistic
            matrices must pass their own label so the figure never claims a raw
            correlation.
        diverging: If True, anchor the colour scale at zero (``zmid=0``).
        color_range: Explicit ``(vmin, vmax)``; overrides ``auto_scale``.

    Returns:
        plotly Figure object
    """
    is_valid, error_msg = validate_correlation_matrix(corr_matrix, roi_labels)
    if not is_valid:
        raise ValueError(error_msg)

    n = corr_matrix.shape[0]

    if roi_labels is None:
        roi_labels = [f"ROI-{i+1}" for i in range(n)]

    matrix_display = np.array(corr_matrix, dtype=float, copy=True)
    _report_nan(matrix_display, "Heatmap")

    if sort_method == "hierarchical":
        order = get_hierarchical_clustering_order(corr_matrix)
        matrix_display = matrix_display[np.ix_(order, order)]
        roi_labels = [roi_labels[i] for i in order]
    elif sort_method == "by_mean_connectivity":
        mean_conn = np.nanmean(np.abs(matrix_display), axis=1)
        mean_conn = np.nan_to_num(mean_conn, nan=0.0)
        order = np.argsort(-mean_conn, kind="stable")
        matrix_display = matrix_display[np.ix_(order, order)]
        roi_labels = [roi_labels[i] for i in order]

    mask = np.abs(matrix_display) < threshold
    matrix_display_masked = matrix_display.copy()
    matrix_display_masked[mask] = np.nan

    colorscale = {
        "RdBu": "RdBu",
        "coolwarm": "RdYlBu_r",
        "viridis": "Viridis",
        "icefire": "Icefire",
        "Spectral": "Spectral"
    }.get(colormap, "RdBu")

    vmin, vmax = _resolve_color_range(matrix_display_masked, auto_scale, color_range)

    hovertext = []
    for i, label_i in enumerate(roi_labels):
        row = []
        for j, label_j in enumerate(roi_labels):
            val = matrix_display[i, j]
            if not np.isfinite(val):
                status = "(not finite)"
            elif np.abs(val) < threshold:
                status = "(below threshold)"
            else:
                status = ""
            row.append(
                f"{label_i} → {label_j}<br>{_format_value(val, value_label)} {status}"
            )
        hovertext.append(row)

    fig = go.Figure(data=go.Heatmap(
        z=matrix_display_masked,
        x=roi_labels,
        y=roi_labels,
        colorscale=colorscale,
        zmid=0 if diverging else None,
        zmin=vmin,
        zmax=vmax,
        hovertext=hovertext,
        hoverinfo="text",
        colorbar=dict(title=value_label),
        showscale=True
    ))

    fig.update_layout(
        title=title,
        xaxis_title="ROI",
        yaxis_title="ROI",
        width=figsize[0],
        height=figsize[1],
        hovermode="closest",
        xaxis=dict(side="bottom"),
        yaxis=dict(autorange="reversed")
    )

    return fig


def select_graph_edges(
    corr_matrix: np.ndarray,
    threshold: float = 0.3,
    edge_mask: Optional[np.ndarray] = None,
    max_edges: Optional[int] = None,
) -> Tuple[List[Tuple[int, int, float]], Dict[str, int]]:
    """Select the edges a graph display should draw.

    Rules, in order:

    * the matrix must be square and **symmetric** — an asymmetric matrix has no
      undirected graph reading and is rejected;
    * the diagonal (self-edges) is always excluded;
    * non-finite values are masked and counted, never drawn;
    * only ``|value| > threshold`` survives;
    * an optional ``edge_mask`` (same shape) further restricts candidates;
    * ``max_edges`` keeps the strongest ``|value|`` edges, with a deterministic
      tie-break on ``(i, j)`` so the same matrix always yields the same set.

    Returns:
        ``(edges, report)`` where ``edges`` is a list of ``(i, j, value)`` with
        ``i < j``, and ``report`` carries the counts a caller must disclose:
        ``nan_masked``, ``self_edges_excluded``, ``above_threshold``,
        ``omitted_by_cap`` and ``drawn``.
    """
    if not isinstance(corr_matrix, np.ndarray):
        raise ValueError("Input must be numpy array")
    if corr_matrix.ndim != 2 or corr_matrix.shape[0] != corr_matrix.shape[1]:
        raise ValueError(f"Matrix must be square, got {corr_matrix.shape}")

    n = corr_matrix.shape[0]

    if not np.allclose(corr_matrix, corr_matrix.T, atol=1e-8, equal_nan=True):
        raise ValueError(
            "Asymmetric matrix cannot be displayed as an undirected graph; "
            "pass a symmetric matrix or use the heatmap presentation."
        )

    if edge_mask is not None:
        if edge_mask.shape != corr_matrix.shape:
            raise ValueError(
                f"edge_mask shape {edge_mask.shape} != matrix shape {corr_matrix.shape}"
            )
        mask_bool = np.asarray(edge_mask, dtype=bool)
        if not np.array_equal(mask_bool, mask_bool.T):
            raise ValueError(
                "edge_mask must be symmetric: an asymmetric mask would select "
                "only one direction of an undirected edge, so the graph would "
                "silently depend on which half of the pair happened to be "
                "visited first."
            )

    nan_masked = int(np.count_nonzero(~np.isfinite(corr_matrix)))
    self_edges_excluded = n

    candidates: List[Tuple[int, int, float]] = []
    for i in range(n):
        for j in range(i + 1, n):
            value = float(corr_matrix[i, j])
            if not np.isfinite(value):
                continue
            if edge_mask is not None and not bool(edge_mask[i, j]):
                continue
            if abs(value) > threshold:
                candidates.append((i, j, value))

    above_threshold = len(candidates)

    omitted_by_cap = 0
    if max_edges is not None:
        if max_edges < 0:
            raise ValueError(f"max_edges must be >= 0, got {max_edges}")
        if len(candidates) > max_edges:
            # Strongest absolute value first; deterministic tie-break on (i, j).
            ranked = sorted(candidates, key=lambda e: (-abs(e[2]), e[0], e[1]))
            kept = ranked[:max_edges]
            omitted_by_cap = len(candidates) - len(kept)
            # Restore the canonical (i, j) ordering for stable drawing.
            candidates = sorted(kept, key=lambda e: (e[0], e[1]))

    report = {
        "nan_masked": nan_masked,
        "self_edges_excluded": self_edges_excluded,
        "above_threshold": above_threshold,
        "omitted_by_cap": omitted_by_cap,
        "drawn": len(candidates),
    }
    return candidates, report


def plot_network_graph(
    corr_matrix: np.ndarray,
    roi_labels: Optional[List[str]] = None,
    title: str = "Network Graph",
    threshold: float = 0.3,
    node_size: int = 15,
    layout_type: str = "spring",
    figsize: Tuple[int, int] = (800, 800),
    show_labels: bool = True,
    edge_width_scale: float = 5.0,
    value_label: str = "r",
    diverging: bool = True,
    color_range: Optional[Tuple[float, float]] = None,
    edge_mask: Optional[np.ndarray] = None,
    max_edges: Optional[int] = None,
    return_report: bool = False,
):
    """
    Create network graph visualization with networkx + plotly.

    Args:
        corr_matrix: (N, N) symmetric matrix. An asymmetric matrix is rejected.
        roi_labels: List of N ROI labels (auto-generated if None)
        title: Figure title
        threshold: Only draw edges with |value| > threshold
        node_size: Node size in pixels
        layout_type: 'spring', 'circular', 'kamada_kawai'
        figsize: (width, height) in pixels
        show_labels: If True, show node labels
        edge_width_scale: Scale factor for edge width (width = |value| * scale)
        value_label: Name used in edge hover text. Defaults to ``"r"`` for
            backward compatibility; pass e.g. ``"Fisher z"`` or ``"t"`` so the
            figure never claims a raw correlation it does not hold.
        diverging: If True, centre the edge colour scale at zero.
        color_range: Explicit ``(vmin, vmax)`` for the edge colour scale.
        edge_mask: Optional boolean mask of the same shape; only ``True`` cells
            are eligible to become edges.
        max_edges: Keep at most this many edges, strongest ``|value|`` first.
        return_report: If True, return ``(figure, report)`` instead of just the
            figure. The report carries ``nan_masked``, ``self_edges_excluded``,
            ``above_threshold``, ``omitted_by_cap`` and ``drawn`` so a caller can
            disclose what was left out.

    Returns:
        plotly Figure object, or ``(figure, report)`` when ``return_report``.
    """
    is_valid, error_msg = validate_correlation_matrix(corr_matrix, roi_labels)
    if not is_valid:
        raise ValueError(error_msg)

    n = corr_matrix.shape[0]

    if roi_labels is None:
        roi_labels = [f"ROI-{i+1}" for i in range(n)]

    edges, report = select_graph_edges(
        corr_matrix,
        threshold=threshold,
        edge_mask=edge_mask,
        max_edges=max_edges,
    )

    if report["nan_masked"]:
        warnings.warn(
            f"Network graph: {report['nan_masked']} non-finite value(s) masked "
            "and excluded from the graph"
        )

    G = nx.Graph()
    for i in range(n):
        G.add_node(i, label=roi_labels[i])
    for i, j, value in edges:
        G.add_edge(i, j, weight=value, abs_weight=abs(value))

    if not edges:
        warnings.warn(
            f"No edges above threshold {threshold}. Consider lowering threshold."
        )

    # Deterministic layout: every layout is seeded or order-determined, so the
    # same matrix and edge set always produce the same figure.
    if layout_type == "spring":
        pos = nx.spring_layout(G, k=0.5, iterations=50, seed=42)
    elif layout_type == "circular":
        pos = nx.circular_layout(G)
    elif layout_type == "kamada_kawai":
        pos = nx.kamada_kawai_layout(G)
    else:
        pos = nx.spring_layout(G, k=0.5, iterations=50, seed=42)

    edge_traces = []
    import matplotlib.colors as mcolors
    from matplotlib import colormaps

    cmap = colormaps["RdBu"]

    vmin, vmax = _resolve_color_range(
        np.array([e[2] for e in edges], dtype=float) if edges else np.array([]),
        auto_scale=False,
        color_range=color_range,
    )
    norm = mcolors.Normalize(vmin=vmin, vmax=vmax)

    for i, j, value in edges:
        x0, y0 = pos[i]
        x1, y1 = pos[j]

        rgba = cmap(norm(value))
        color = f"rgba({int(rgba[0]*255)}, {int(rgba[1]*255)}, {int(rgba[2]*255)}, 0.8)"

        edge_trace = go.Scatter(
            x=[x0, x1],
            y=[y0, y1],
            mode="lines",
            line=dict(width=abs(value) * edge_width_scale, color=color),
            hoverinfo="text",
            text=_format_value(value, value_label),
            showlegend=False
        )
        edge_traces.append(edge_trace)

    edge_trace = edge_traces if edge_traces else [go.Scatter()]

    node_x, node_y, node_label = [], [], []
    for node in G.nodes():
        x, y = pos[node]
        node_x.append(x)
        node_y.append(y)
        node_label.append(roi_labels[node])

    node_trace = go.Scatter(
        x=node_x,
        y=node_y,
        mode="markers+text" if show_labels else "markers",
        text=node_label if show_labels else None,
        textposition="top center",
        hoverinfo="text",
        hovertext=node_label,
        marker=dict(
            size=node_size,
            color="lightblue",
            line=dict(width=1, color="steelblue"),
        ),
        showlegend=False
    )

    fig = go.Figure(data=edge_trace + [node_trace])

    caption = f"{value_label} · {report['drawn']} edge(s) drawn"
    if report["omitted_by_cap"]:
        caption += f" · {report['omitted_by_cap']} omitted by the edge cap"
    if report["nan_masked"]:
        caption += f" · {report['nan_masked']} non-finite value(s) masked"

    fig.update_layout(
        title=f"{title}<br><sup>{caption}</sup>",
        showlegend=False,
        hovermode="closest",
        margin=dict(b=0, l=0, r=0, t=60),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
        width=figsize[0],
        height=figsize[1],
        plot_bgcolor="white"
    )

    if return_report:
        return fig, report
    return fig


def plot_network_and_heatmap_side_by_side(
    corr_matrix: np.ndarray,
    roi_labels: Optional[List[str]] = None,
    title: str = "Network Connectivity",
    threshold: float = 0.2,
    colormap: str = "RdBu",
    figsize: Tuple[int, int] = (1600, 700),
    value_label: str = "r",
    diverging: bool = True,
    color_range: Optional[Tuple[float, float]] = None,
    edge_mask: Optional[np.ndarray] = None,
    max_edges: Optional[int] = None,
    return_report: bool = False,
):
    """
    Create side-by-side heatmap and network graph visualization.

    Args:
        corr_matrix: (N, N) symmetric matrix. An asymmetric matrix is rejected
            for the graph half.
        roi_labels: List of N ROI labels
        title: Figure title
        threshold: Threshold for both heatmap and network
        colormap: Colormap for heatmap
        figsize: (width, height) in pixels
        value_label: Name used in hover text and the colour bar.
        diverging: If True, anchor both colour scales at zero.
        color_range: Explicit ``(vmin, vmax)`` for both colour scales.
        edge_mask: Optional boolean mask restricting graph edges.
        max_edges: Keep at most this many graph edges, strongest first.
        return_report: If True, return ``(figure, report)``.

    Returns:
        plotly Figure with subplots, or ``(figure, report)``.
    """
    is_valid, error_msg = validate_correlation_matrix(corr_matrix, roi_labels)
    if not is_valid:
        raise ValueError(error_msg)

    n = corr_matrix.shape[0]
    if roi_labels is None:
        roi_labels = [f"ROI-{i+1}" for i in range(n)]

    fig = make_subplots(
        rows=1, cols=2,
        subplot_titles=("Heatmap", "Network Graph"),
        specs=[[{"type": "heatmap"}, {"type": "scatter"}]]
    )

    matrix_display = np.array(corr_matrix, dtype=float, copy=True)
    _report_nan(matrix_display, "Side-by-side heatmap")
    mask = np.abs(matrix_display) < threshold
    matrix_display[mask] = np.nan

    colorscale_map = {
        "RdBu": "RdBu",
        "coolwarm": "RdYlBu_r",
        "viridis": "Viridis",
    }.get(colormap, "RdBu")

    vmin, vmax = _resolve_color_range(matrix_display, False, color_range)

    fig.add_trace(go.Heatmap(
        z=matrix_display,
        x=roi_labels,
        y=roi_labels,
        colorscale=colorscale_map,
        zmid=0 if diverging else None,
        zmin=vmin,
        zmax=vmax,
        showscale=True,
        colorbar=dict(title=value_label, x=0.46)
    ), row=1, col=1)

    edges, report = select_graph_edges(
        corr_matrix,
        threshold=threshold,
        edge_mask=edge_mask,
        max_edges=max_edges,
    )

    G = nx.Graph()
    for i in range(n):
        G.add_node(i, label=roi_labels[i])
    for i, j, value in edges:
        G.add_edge(i, j, weight=value)

    pos = nx.spring_layout(G, k=0.5, iterations=50, seed=42)

    import matplotlib.colors as mcolors
    from matplotlib import colormaps

    cmap = colormaps["RdBu"]
    norm = mcolors.Normalize(vmin=vmin, vmax=vmax)

    for i, j, value in edges:
        x0, y0 = pos[i]
        x1, y1 = pos[j]

        rgba = cmap(norm(value))
        color = f"rgba({int(rgba[0]*255)}, {int(rgba[1]*255)}, {int(rgba[2]*255)}, 0.8)"

        fig.add_trace(go.Scatter(
            x=[x0, x1],
            y=[y0, y1],
            mode="lines",
            line=dict(width=2, color=color),
            hoverinfo="text",
            text=_format_value(value, value_label),
            showlegend=False
        ), row=1, col=2)

    node_x, node_y, node_label = [], [], []
    for node in G.nodes():
        x, y = pos[node]
        node_x.append(x)
        node_y.append(y)
        node_label.append(roi_labels[node])

    fig.add_trace(go.Scatter(
        x=node_x,
        y=node_y,
        mode="markers+text",
        text=node_label,
        textposition="top center",
        hoverinfo="text",
        hovertext=node_label,
        marker=dict(size=12, color="lightblue", line=dict(width=1, color="steelblue")),
        showlegend=False
    ), row=1, col=2)

    fig.update_xaxes(title_text="ROI", row=1, col=1)
    fig.update_yaxes(title_text="ROI", row=1, col=1)
    fig.update_xaxes(showgrid=False, zeroline=False, showticklabels=False, row=1, col=2)
    fig.update_yaxes(showgrid=False, zeroline=False, showticklabels=False, row=1, col=2)

    caption = f"{value_label} · {report['drawn']} edge(s) drawn"
    if report["omitted_by_cap"]:
        caption += f" · {report['omitted_by_cap']} omitted by the edge cap"
    if report["nan_masked"]:
        caption += f" · {report['nan_masked']} non-finite value(s) masked"

    fig.update_layout(
        title_text=f"{title}<br><sup>{caption}</sup>",
        height=figsize[1],
        width=figsize[0],
        showlegend=False,
        hovermode="closest"
    )

    if return_report:
        return fig, report
    return fig


def aggregate_to_networks(
    corr_matrix: np.ndarray,
    roi_labels: List[str],
    network_mapping: Optional[dict] = None
) -> Tuple[np.ndarray, List[str]]:
    """
    Aggregate 256×256 DiFuMo matrix to 7 Yeo networks or custom mapping.

    Args:
        corr_matrix: (N, N) correlation matrix
        roi_labels: List of N ROI labels
        network_mapping: Dict mapping {roi_label: network_name} or None for auto-Yeo

    Returns:
        (aggregated_matrix, network_names)
    """
    if network_mapping is None:
        yeo_networks = {
            "Visual": 0,
            "Somatomotor": 1,
            "Dorsal Attention": 2,
            "Salience/Ventral Attention": 3,
            "Limbic": 4,
            "Temporal Parietal": 5,
            "Default Mode": 6
        }

        network_mapping = {}
        for label in roi_labels:
            if "Vis" in label:
                network_mapping[label] = "Visual"
            elif "SomMot" in label:
                network_mapping[label] = "Somatomotor"
            elif "DorsAttn" in label:
                network_mapping[label] = "Dorsal Attention"
            elif "SalVentAttn" in label or "Salience" in label:
                network_mapping[label] = "Salience/Ventral Attention"
            elif "Limbic" in label:
                network_mapping[label] = "Limbic"
            elif "TempPar" in label:
                network_mapping[label] = "Temporal Parietal"
            elif "DMN" in label or "Default" in label:
                network_mapping[label] = "Default Mode"
            else:
                network_mapping[label] = "Unknown"

    networks = list(set(network_mapping.values()))
    networks.sort()
    n_networks = len(networks)

    aggregated = np.zeros((n_networks, n_networks))

    for i, net_i in enumerate(networks):
        for j, net_j in enumerate(networks):
            indices_i = [idx for idx, label in enumerate(roi_labels)
                        if network_mapping.get(label) == net_i]
            indices_j = [idx for idx, label in enumerate(roi_labels)
                        if network_mapping.get(label) == net_j]

            if indices_i and indices_j:
                aggregated[i, j] = corr_matrix[np.ix_(indices_i, indices_j)].mean()

    return aggregated, networks


# ============================================================================
# Streamlit Integration
# ============================================================================

def render_correlation_matrix_streamlit(
    corr_matrix: np.ndarray,
    roi_labels: Optional[List[str]] = None,
    analysis_type: str = "network_connectivity",
    subject_id: Optional[str] = None,
    session: Optional[str] = None
):
    with st.expander("About this helper", expanded=False):
        st.caption(ui_help.resolve_documentation("page.shared_helper"))

    """
    Streamlit-native widget wrapper for correlation matrix visualization.

    Creates two columns: left for heatmap, right for network graph.
    Bottom section contains controls (threshold, colormap, sort, layout, export).

    Args:
        corr_matrix: (N, N) correlation matrix
        roi_labels: List of N ROI labels
        analysis_type: 'network_connectivity', 'effective_connectivity', 'within_between'
        subject_id: Subject identifier for title
        session: Session identifier for title

    Returns:
        None (renders to streamlit app)
    """
    try:
        import streamlit as st
    except ImportError:
        raise ImportError("streamlit not installed. Install with: pip install streamlit")

    is_valid, error_msg = validate_correlation_matrix(corr_matrix, roi_labels)
    if not is_valid:
        st.error(f"Invalid correlation matrix: {error_msg}")
        return

    n = corr_matrix.shape[0]

    if roi_labels is None:
        roi_labels = [f"ROI-{i+1}" for i in range(n)]

    title = f"Correlation Matrix - {analysis_type.replace('_', ' ').title()}"
    if subject_id:
        title += f" (Sub-{subject_id}"
        if session:
            title += f", Ses-{session}"
        title += ")"

    st.subheader(title)

    st.markdown("---")

    col_left, col_right = st.columns([0.5, 0.5])

    with st.sidebar:
        st.markdown("### Visualization Controls")

        threshold = st.slider(
            "Correlation Threshold",
            min_value=0.0,
            max_value=1.0,
            value=0.2,
            step=0.05,
            help=ui_help.resolve_tooltip("control.enter_number")
        )

        colormap = st.selectbox(
            "Heatmap Colormap",
            options=["RdBu", "coolwarm", "viridis", "icefire", "Spectral"],
            help=ui_help.resolve_tooltip("control.set_display_option")
        )

        sort_method = st.radio(
            "Heatmap Sorting",
            options=[None, "hierarchical", "by_mean_connectivity"],
            format_func=lambda x: {
                None: "No sorting",
                "hierarchical": "Hierarchical clustering",
                "by_mean_connectivity": "By mean connectivity"
            }.get(x, str(x)),
            help=ui_help.resolve_tooltip("control.set_display_option"),
        )

        layout_type = st.selectbox(
            "Network Graph Layout",
            options=["spring", "circular", "kamada_kawai"],
            format_func=lambda x: {
                "spring": "Spring (force-directed)",
                "circular": "Circular",
                "kamada_kawai": "Kamada-Kawai"
            }.get(x, x),
            help=ui_help.resolve_tooltip("control.set_display_option"),
        )

        show_labels = st.checkbox("Show node labels", value=True, help=ui_help.resolve_tooltip("control.set_display_option"))

        auto_scale = st.checkbox(
            "Auto-scale color range",
            value=False,
            help=ui_help.resolve_tooltip("control.set_display_option")
        )

        st.markdown("---")
        st.markdown("### Export")

        export_format = st.selectbox(
            "Export Format",
            options=["PNG", "SVG", "HTML"],
            help=ui_help.resolve_tooltip("control.set_display_option"),
        )

        st.caption(ui_help.inline_guidance("side_effect.download_to_local"))
        if st.button("📥 Download Visualization", help=ui_help.resolve_tooltip("side_effect.download_to_local")):
            fig = plot_correlation_heatmap(
                corr_matrix,
                roi_labels=roi_labels,
                title=title,
                colormap=colormap,
                threshold=threshold,
                sort_method=sort_method,
                auto_scale=auto_scale
            )

            if export_format == "PNG":
                img_bytes = fig.to_image(format="png")
                st.download_button(
                    label="Download PNG",
                    data=img_bytes,
                    file_name=f"correlation_matrix.png",
                    mime="image/png",
                    help=ui_help.resolve_tooltip("side_effect.download_to_local"),
                )
            elif export_format == "SVG":
                img_bytes = fig.to_image(format="svg")
                st.download_button(
                    label="Download SVG",
                    data=img_bytes,
                    file_name=f"correlation_matrix.svg",
                    mime="image/svg+xml",
                    help=ui_help.resolve_tooltip("side_effect.download_to_local"),
                )
            elif export_format == "HTML":
                html = fig.to_html()
                st.download_button(
                    label="Download HTML",
                    data=html,
                    file_name=f"correlation_matrix.html",
                    mime="text/html",
                    help=ui_help.resolve_tooltip("side_effect.download_to_local"),
                )

    with col_left:
        st.markdown("**Heatmap**")
        fig_heatmap = plot_correlation_heatmap(
            corr_matrix,
            roi_labels=roi_labels,
            title="Correlation Heatmap",
            colormap=colormap,
            threshold=threshold,
            sort_method=sort_method,
            figsize=(700, 700),
            auto_scale=auto_scale
        )
        st.plotly_chart(fig_heatmap, use_container_width=True)

    with col_right:
        st.markdown("**Network Graph**")
        fig_network = plot_network_graph(
            corr_matrix,
            roi_labels=roi_labels,
            title="Network Graph",
            threshold=threshold,
            layout_type=layout_type,
            figsize=(700, 700),
            show_labels=show_labels
        )
        st.plotly_chart(fig_network, use_container_width=True)

    st.markdown("---")
    st.markdown("### Statistics")

    col_stats1, col_stats2, col_stats3 = st.columns(3)

    with col_stats1:
        n_above_threshold = np.sum(np.abs(corr_matrix) > threshold) - n
        st.metric("Connections Above Threshold", n_above_threshold // 2)

    with col_stats2:
        mean_corr = np.mean(corr_matrix[np.triu_indices_from(corr_matrix, k=1)])
        st.metric("Mean Correlation", f"{mean_corr:.3f}")

    with col_stats3:
        max_corr = np.max(corr_matrix[np.triu_indices_from(corr_matrix, k=1)])
        st.metric("Max Correlation", f"{max_corr:.3f}")
