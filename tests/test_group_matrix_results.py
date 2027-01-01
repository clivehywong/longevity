"""Stage B graph/network integration — canonical NETWORK group-matrix results.

Scope: the pure helper ``neuconn_app/utils/group_matrix_results.py`` and the
third "Matrix Results" tab added to
``neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py``.

Everything here is synthetic.  No real subject data, no HPC, no submission.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "script"))

from utils.group_matrix_results import (  # noqa: E402
    DEFAULT_ALPHA,
    MatrixRunError,
    REPORT_METADATA_WHITELIST,
    SUPPORTED_CONTRASTS,
    canonical_run_relpath,
    discover_runs,
    filter_significant_edges,
    filtered_edges_csv,
    load_run,
    masked_tstat_matrix,
    public_report_metadata,
    read_report_json,
    resolve_report_alpha,
    resolve_run_dir,
    tstat_color_range,
    validate_path_component,
)
from utils.matrix_renderer import plot_correlation_heatmap  # noqa: E402

PAGE = "neuconn_app/pages_connectivity/03_Group_Seed_Connectivity.py"

PIPELINE = "fc"
ATLAS = "4S256Parcels"
MEASURE = "pearson"
CONTRAST = "ses-02_minus_ses-01"
METHOD = "nbs"

LABELS = ["LH_Vis_1", "LH_Vis_2", "LH_SomMot_1", "LH_DMN_1"]


# ---------------------------------------------------------------------------
# Synthetic run builder
# ---------------------------------------------------------------------------


def _write_matrix(path: Path, values: np.ndarray, labels: list[str]) -> None:
    pd.DataFrame(values, index=labels, columns=labels).to_csv(path, sep="\t")


def _make_run(
    bids_root: Path,
    *,
    pipeline: str = PIPELINE,
    atlas: str = ATLAS,
    measure: str = MEASURE,
    contrast: str = CONTRAST,
    method: str = METHOD,
    labels: list[str] | None = None,
    tstat: np.ndarray | None = None,
    pcorr: np.ndarray | None = None,
    sig: list[bool] | None = None,
    with_pcorr: bool = True,
    with_report: bool = True,
    with_components: bool = False,
    with_edges: bool = True,
    with_tstat: bool = True,
) -> Path:
    labels = list(labels or LABELS)
    n = len(labels)
    if tstat is None:
        tstat = np.zeros((n, n), dtype=float)
        tstat[0, 1] = tstat[1, 0] = 4.0
        tstat[0, 2] = tstat[2, 0] = -3.0
    if pcorr is None:
        pcorr = np.ones((n, n), dtype=float)
        pcorr[0, 1] = pcorr[1, 0] = 0.001
        pcorr[0, 2] = pcorr[2, 0] = 0.010

    run_dir = resolve_run_dir(bids_root, pipeline, atlas, measure, contrast, method)
    run_dir.mkdir(parents=True, exist_ok=True)

    if with_tstat:
        _write_matrix(run_dir / "tstat.tsv", tstat, labels)
    if with_pcorr:
        _write_matrix(run_dir / "pcorr.tsv", pcorr, labels)

    if with_edges:
        rows = []
        for i in range(n):
            for j in range(i + 1, n):
                rows.append(
                    {
                        "parcel_i": labels[i],
                        "parcel_j": labels[j],
                        "t": float(tstat[i, j]),
                        "p_corr": float(pcorr[i, j]),
                    }
                )
        edges = pd.DataFrame(rows)
        if sig is not None:
            edges["sig"] = sig
        edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    if with_report:
        (run_dir / "report.json").write_text(
            json.dumps(
                {
                    "method": method,
                    "contrast": contrast,
                    "measure": measure,
                    "kind": "network",
                    "atlas": atlas,
                    "n_subjects": 12,
                    "n_parcels": n,
                    "alpha": 0.05,
                }
            ),
            encoding="utf-8",
        )

    if with_components:
        pd.DataFrame(
            [{"component_id": 0, "size": 2, "p": 0.004, "member_edges": "[(0, 1)]"}]
        ).to_csv(run_dir / "components.tsv", sep="\t", index=False)

    return run_dir


# ---------------------------------------------------------------------------
# Canonical paths
# ---------------------------------------------------------------------------


def test_canonical_default_run_path_layout() -> None:
    assert canonical_run_relpath(PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD) == (
        "derivatives/connectivity/fc/group/network/atlas-4S256Parcels/"
        "measure-pearson/ses-02_minus_ses-01/nbs/"
    )


def test_same_parameters_identify_the_same_run() -> None:
    assert canonical_run_relpath(PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD) == (
        canonical_run_relpath(PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD)
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pipeline": "fc_gsr"},
        {"atlas": "Schaefer400"},
        {"measure": "spearman"},
        {"contrast": "other_contrast"},
        {"method": "tfnbs"},
    ],
)
def test_different_parameter_combinations_are_distinct(kwargs) -> None:
    base = {"pipeline": PIPELINE, "atlas": ATLAS, "measure": MEASURE,
            "contrast": CONTRAST, "method": METHOD}
    other = dict(base)
    other.update(kwargs)
    assert canonical_run_relpath(**base) != canonical_run_relpath(**other)


def test_resolve_run_dir_is_under_bids_root(tmp_path: Path) -> None:
    run_dir = resolve_run_dir(tmp_path, PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD)
    assert run_dir == tmp_path / canonical_run_relpath(
        PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD
    )


# ---------------------------------------------------------------------------
# Canonical location (Stage B reviewer correction: no custom network roots)
# ---------------------------------------------------------------------------


def test_no_custom_output_root_resolution_api_exists() -> None:
    """Network runs always use the canonical location; no custom-root helper."""
    import utils.group_matrix_results as gmr

    for removed in (
        "resolve_run_dir_for_out_root",
        "connectivity_base_for_out_root",
        "is_legacy_default_out_root",
        "normalize_out_root",
        "LEGACY_DEFAULT_OUT_ROOT",
    ):
        assert not hasattr(gmr, removed), removed


def test_canonical_location_is_beneath_the_project() -> None:
    rel = canonical_run_relpath(PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD)
    assert rel.startswith("derivatives/connectivity/")
    assert not rel.startswith("/")
    assert ".." not in rel


def test_discovery_sees_exactly_the_canonical_location(tmp_path: Path) -> None:
    """A run written at the canonical location is what the viewer discovers."""
    run_dir = _make_run(tmp_path)
    runs = discover_runs(tmp_path, PIPELINE)
    assert len(runs) == 1
    assert runs[0].run_dir == run_dir
    assert runs[0].rel_key == canonical_run_relpath(
        PIPELINE, ATLAS, MEASURE, CONTRAST, METHOD
    ).rstrip("/")


def test_discovery_is_not_broadened_to_arbitrary_custom_roots(tmp_path: Path) -> None:
    """A run under a custom root must not be discovered."""
    _make_run(tmp_path / "custom_base")
    assert discover_runs(tmp_path, PIPELINE) == []


# ---------------------------------------------------------------------------
# Component validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["..", ".", "../etc", "a/b", "a\\b", "", "   ", " x", "x ", "a\x00b"],
)
def test_traversal_and_separators_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_path_component(bad, "atlas")


def test_rejected_component_propagates_through_the_run_path() -> None:
    with pytest.raises(ValueError):
        canonical_run_relpath(PIPELINE, "../escape", MEASURE, CONTRAST, METHOD)
    with pytest.raises(ValueError):
        canonical_run_relpath(PIPELINE, "a/b", MEASURE, CONTRAST, METHOD)


def test_valid_component_is_returned_unchanged() -> None:
    assert validate_path_component("4S256Parcels", "atlas") == "4S256Parcels"


def test_backend_supported_contrast_is_declared() -> None:
    assert SUPPORTED_CONTRASTS == (
        "ses-02_minus_ses-01",
        "walking_minus_control_delta",
    )


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discovery_is_empty_before_any_output_exists(tmp_path: Path) -> None:
    assert discover_runs(tmp_path, PIPELINE) == []


def test_discovery_finds_a_complete_run(tmp_path: Path) -> None:
    _make_run(tmp_path)
    runs = discover_runs(tmp_path, PIPELINE)
    assert len(runs) == 1
    run = runs[0]
    assert run.atlas == ATLAS
    assert run.measure == MEASURE
    assert run.contrast == CONTRAST
    assert run.method == METHOD
    assert run.is_complete
    assert run.missing_files() == []


def test_discovery_keeps_multiple_runs_distinct(tmp_path: Path) -> None:
    _make_run(tmp_path)
    _make_run(tmp_path, atlas="Schaefer400")
    _make_run(tmp_path, method="tfnbs")
    runs = discover_runs(tmp_path, PIPELINE)
    assert len(runs) == 3
    assert len({r.rel_key for r in runs}) == 3


def test_discovery_flags_an_incomplete_run(tmp_path: Path) -> None:
    _make_run(tmp_path, with_report=False, with_tstat=False)
    runs = discover_runs(tmp_path, PIPELINE)
    assert len(runs) == 1
    assert not runs[0].is_complete
    assert set(runs[0].missing_files()) == {"tstat.tsv", "report.json"}


def test_discovery_ignores_other_pipelines(tmp_path: Path) -> None:
    _make_run(tmp_path)
    assert discover_runs(tmp_path, "ec") == []


# ---------------------------------------------------------------------------
# Loading and validation
# ---------------------------------------------------------------------------


def test_load_run_returns_labels_matrix_and_edges(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    result = load_run(run_dir)
    assert result.labels == LABELS
    assert result.tstat.shape == (len(LABELS), len(LABELS))
    assert result.pcorr is not None
    assert list(result.edges.columns[:4]) == ["parcel_i", "parcel_j", "t", "p_corr"]
    assert result.report is not None
    assert result.report["method"] == METHOD


def test_label_mismatch_between_rows_and_columns_is_rejected(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.zeros((4, 4)), index=LABELS, columns=["a", "b", "c", "d"]
    ).to_csv(run_dir / "tstat.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="labels do not match"):
        load_run(run_dir)


def test_pcorr_label_mismatch_is_rejected(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.ones((4, 4)), index=LABELS, columns=["a", "b", "c", "d"]
    ).to_csv(run_dir / "pcorr.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="labels do not match"):
        load_run(run_dir)


def test_non_square_matrix_is_rejected_as_not_a_network_matrix(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.zeros((1, 4)), index=["seed"], columns=LABELS
    ).to_csv(run_dir / "tstat.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="not square"):
        load_run(run_dir)


def test_missing_tstat_is_reported(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path, with_tstat=False)
    with pytest.raises(MatrixRunError, match="tstat.tsv is missing"):
        load_run(run_dir)


def test_missing_significant_edges_is_reported(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path, with_edges=False)
    with pytest.raises(MatrixRunError, match="significant_edges.tsv is missing"):
        load_run(run_dir)


def test_malformed_report_json_is_reported(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    (run_dir / "report.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(MatrixRunError, match="not valid JSON"):
        read_report_json(run_dir)


def test_edges_referencing_unknown_parcels_are_rejected(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges.loc[0, "parcel_i"] = "NOT_A_PARCEL"
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)
    with pytest.raises(MatrixRunError, match="absent from"):
        load_run(run_dir)


def test_malformed_sig_column_is_rejected_not_silently_downgraded(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = ["maybe"] * len(edges)
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)
    result = load_run(run_dir)
    with pytest.raises(MatrixRunError, match="unparseable"):
        filter_significant_edges(result.edges)


# ---------------------------------------------------------------------------
# Backend-significance filtering (never a recorrection)
# ---------------------------------------------------------------------------


def test_backend_sig_column_drives_the_filter(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = [True, False, False, False, False, False][: len(edges)]
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    result = load_run(run_dir)
    filtered, source = filter_significant_edges(result.edges)
    assert source == "backend_sig"
    assert len(filtered) == 1
    # The p_corr values are copied verbatim; nothing is recomputed.
    assert filtered.iloc[0]["p_corr"] == pytest.approx(edges.iloc[0]["p_corr"])


def test_alpha_fallback_is_used_only_when_sig_is_absent(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    result = load_run(run_dir)
    assert "sig" not in result.edges.columns
    filtered, source = filter_significant_edges(result.edges, alpha=0.05)
    assert source == "p_corr_alpha"
    assert (filtered["p_corr"] < 0.05).all()
    # No FDR / NBS / any correction was applied: rows are a plain subset.
    assert len(filtered) == int((result.edges["p_corr"] < 0.05).sum())


def test_alpha_fallback_is_strict_and_matches_the_backend(tmp_path: Path) -> None:
    """The backend decides with ``p_corr < alpha``; ``<=`` would be wrong."""
    edges = pd.DataFrame(
        {
            "parcel_i": ["a", "a", "a"],
            "parcel_j": ["b", "c", "d"],
            "t": [3.0, 2.0, 1.0],
            "p_corr": [0.049, 0.05, 0.051],
        }
    )
    filtered, source = filter_significant_edges(edges, alpha=0.05)
    assert source == "p_corr_alpha"
    # Exactly 0.05 is NOT significant (strict comparison).
    assert list(filtered["p_corr"]) == [0.049]


def test_alpha_boundary_is_excluded_for_every_alpha(tmp_path: Path) -> None:
    edges = pd.DataFrame(
        {
            "parcel_i": ["a", "a"],
            "parcel_j": ["b", "c"],
            "t": [1.0, 1.0],
            "p_corr": [0.01, 0.02],
        }
    )
    assert len(filter_significant_edges(edges, alpha=0.01)[0]) == 0
    assert len(filter_significant_edges(edges, alpha=0.02)[0]) == 1


def test_alpha_fallback_does_not_change_backend_p_values(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    result = load_run(run_dir)
    before = result.edges["p_corr"].to_numpy().copy()
    filter_significant_edges(result.edges, alpha=0.5)
    assert np.array_equal(result.edges["p_corr"].to_numpy(), before)


@pytest.mark.parametrize(
    "values",
    [["True", "False"], ["true", "false"], [1, 0], ["yes", "no"]],
)
def test_sig_column_parsing_is_robust(tmp_path: Path, values) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = (values * len(edges))[: len(edges)]
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)
    result = load_run(run_dir)
    filtered, source = filter_significant_edges(result.edges)
    assert source == "backend_sig"
    assert len(filtered) == int(sum(1 for v in (values * len(edges))[: len(edges)]
                                   if str(v).strip().lower() in
                                   {"true", "1", "yes"}))


def test_zero_significant_edges_is_supported(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = [False] * len(edges)
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    result = load_run(run_dir)
    filtered, source = filter_significant_edges(result.edges)
    assert source == "backend_sig"
    assert filtered.empty

    masked, labels = masked_tstat_matrix(result, filtered)
    assert labels == LABELS
    assert np.all(np.isnan(masked[0, 1]))
    # The diagonal is not an edge and stays finite.
    assert np.isfinite(masked[0, 0])


def test_duplicate_row_labels_are_rejected(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.zeros((4, 4)),
        index=["A", "A", "C", "D"],
        columns=["A", "B", "C", "D"],
    ).to_csv(run_dir / "tstat.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="duplicate row label"):
        load_run(run_dir)


def test_duplicate_column_labels_are_rejected(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.zeros((4, 4)),
        index=["A", "B", "C", "D"],
        columns=["A", "B", "B", "D"],
    ).to_csv(run_dir / "tstat.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="duplicate column label"):
        load_run(run_dir)


def test_duplicate_labels_are_rejected_before_any_index_mapping(tmp_path: Path) -> None:
    """A duplicated label would make masking depend on visit order."""
    run_dir = _make_run(tmp_path)
    pd.DataFrame(
        np.zeros((4, 4)),
        index=["A", "B", "C", "D"],
        columns=["A", "B", "C", "C"],
    ).to_csv(run_dir / "tstat.tsv", sep="\t")
    with pytest.raises(MatrixRunError, match="duplicate column label") as excinfo:
        load_run(run_dir)
    # The message names the offending label, not a generic shape error.
    assert "C" in str(excinfo.value)


def test_masked_matrix_stays_symmetric(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = [True, True] + [False] * (len(edges) - 2)
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    result = load_run(run_dir)
    filtered, _ = filter_significant_edges(result.edges)
    masked, _labels = masked_tstat_matrix(result, filtered)

    finite = np.isfinite(masked)
    assert np.array_equal(finite, finite.T)
    for i in range(masked.shape[0]):
        for j in range(masked.shape[1]):
            if finite[i, j]:
                assert masked[i, j] == pytest.approx(masked[j, i])


def test_nbs_components_are_optional(tmp_path: Path) -> None:
    without = load_run(_make_run(tmp_path / "a"))
    assert without.components is None

    with_components = load_run(_make_run(tmp_path / "b", with_components=True))
    assert with_components.components is not None
    assert "component_id" in with_components.components.columns


# ---------------------------------------------------------------------------
# Presentation helpers
# ---------------------------------------------------------------------------


def test_masked_matrix_hides_non_significant_edges_only(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = [True] + [False] * (len(edges) - 1)
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    result = load_run(run_dir)
    filtered, _ = filter_significant_edges(result.edges)
    masked, labels = masked_tstat_matrix(result, filtered)

    assert labels == LABELS
    # (0, 1) is the significant edge; both directions are kept.
    assert masked[0, 1] == pytest.approx(result.tstat[0, 1])
    assert masked[1, 0] == pytest.approx(result.tstat[1, 0])
    # Every other off-diagonal cell is masked.
    assert np.isnan(masked[0, 2])
    assert np.isnan(masked[2, 3])


def test_tstat_colour_range_is_signed_and_symmetric() -> None:
    matrix = np.array([[0.0, 4.0], [4.0, 0.0]])
    low, high = tstat_color_range(matrix)
    assert low == -high
    assert high == pytest.approx(4.0)


def test_degenerate_tstat_colour_range_falls_back_safely() -> None:
    for matrix in (np.full((2, 2), np.nan), np.zeros((2, 2))):
        low, high = tstat_color_range(matrix)
        assert low < high
        assert (low, high) == (-1.0, 1.0)


def test_masked_tstat_figure_uses_the_t_statistic_label_and_scale(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    edges = pd.read_csv(run_dir / "significant_edges.tsv", sep="\t")
    edges["sig"] = [True] + [False] * (len(edges) - 1)
    edges.to_csv(run_dir / "significant_edges.tsv", sep="\t", index=False)

    result = load_run(run_dir)
    filtered, _ = filter_significant_edges(result.edges)
    masked, labels = masked_tstat_matrix(result, filtered)

    fig = plot_correlation_heatmap(
        masked,
        roi_labels=labels,
        title="t",
        value_label="t-statistic",
        diverging=True,
        auto_scale=True,
        color_range=tstat_color_range(masked),
    )
    assert fig.data[0].colorbar.title.text == "t-statistic"
    hover = fig.data[0].hovertext[0][1]
    assert "t-statistic =" in hover
    assert "r =" not in hover
    assert fig.data[0].zmin == -fig.data[0].zmax
    # The non-significant edge really is masked in the plotted values.
    assert np.isnan(np.asarray(fig.data[0].z, dtype=float)[0, 2])


def test_filtered_edges_csv_export_round_trips(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    result = load_run(run_dir)
    filtered, _ = filter_significant_edges(result.edges)
    csv = filtered_edges_csv(filtered)
    assert "parcel_i" in csv.splitlines()[0]
    assert len(csv.strip().splitlines()) == len(filtered) + 1


# ---------------------------------------------------------------------------
# Alpha resolution and metadata privacy (Stage B reviewer corrections)
# ---------------------------------------------------------------------------


def test_report_alpha_is_taken_from_report_json() -> None:
    alpha, source = resolve_report_alpha({"alpha": 0.01})
    assert alpha == pytest.approx(0.01)
    assert source == "report_json"


@pytest.mark.parametrize("report", [None, {}, {"alpha": None}, {"alpha": "x"},
                                    {"alpha": True}, {"alpha": 0.0}, {"alpha": 1.0},
                                    {"alpha": 2.5}])
def test_report_alpha_falls_back_explicitly(report) -> None:
    alpha, source = resolve_report_alpha(report)
    assert alpha == pytest.approx(DEFAULT_ALPHA)
    assert source == "default"


def test_alpha_caption_never_calls_the_fallback_a_backend_alpha() -> None:
    text = _page_text()
    assert "backend alpha" not in text
    assert "explicit 0.05 fallback" in text
    assert "recorded in report.json" in text
    # The actual numeric alpha is interpolated, not hard-coded.
    assert "p_corr < {alpha:g}" in text


def test_metadata_whitelist_drops_paths_and_unknown_keys() -> None:
    report = {
        "method": "nbs",
        "contrast": "ses-02_minus_ses-01",
        "base_contrast": "ses-02_minus_ses-01",
        "covariates": ["age", "fd", "sex"],
        "df": 7,
        "measure": "pearson",
        "kind": "network",
        "atlas": "4S256Parcels",
        "n_subjects": 12,
        "n_walking": 6,
        "n_control": 6,
        "n_parcels": 4,
        "n_edges": 6,
        "n_significant": 2,
        "threshold_t": 3.1,
        "n_permutations": 5000,
        "fwer_min_p": 0.002,
        "alpha": 0.05,
        "rng_seed": 42,
        "runtime_s": 1.23,
        # Not whitelisted / path-like / secrets-like (all synthetic values):
        "bids_root": "/srv/synthetic/project",
        "group_csv": "/srv/synthetic/project/bids/participants.tsv",
        "out": "/srv/synthetic/project/derivatives/connectivity/fc",
        "subjects": ["sub-901", "sub-902"],
        "api_token": "sk-synthetic-secret-value",
        "remote_base": "user@cluster:/remote/base",
    }
    public = public_report_metadata(report)

    assert set(public) == set(REPORT_METADATA_WHITELIST)
    assert public["covariates"] == "age, fd, sex"
    # Non-list covariates string must also be token-filtered.
    assert public_report_metadata({"covariates": "age, /etc/passwd, sub-901"})["covariates"] == "age"
    for forbidden in (
        "bids_root", "group_csv", "out", "subjects", "api_token", "remote_base",
    ):
        assert forbidden not in public
    rendered = json.dumps(public)
    assert "/srv/synthetic" not in rendered
    assert "sk-synthetic-secret-value" not in rendered
    assert "sub-901" not in rendered


def test_metadata_whitelist_drops_path_like_values_even_for_whitelisted_keys() -> None:
    public = public_report_metadata(
        {"method": "nbs", "atlas": "/abs/path/atlas", "measure": "pearson"}
    )
    assert "atlas" not in public
    assert public["method"] == "nbs"
    assert public["measure"] == "pearson"


def test_metadata_display_never_dumps_the_raw_report() -> None:
    text = _page_text()
    assert "st.json(result.report)" not in text
    assert "st.json(public_meta)" in text


def test_report_json_on_disk_is_not_modified(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    before = (run_dir / "report.json").read_bytes()
    result = load_run(run_dir)
    public_report_metadata(result.report)
    assert (run_dir / "report.json").read_bytes() == before


def test_metadata_privacy_holds_for_a_malformed_report() -> None:
    assert public_report_metadata(None) == {}
    assert public_report_metadata("not a dict") == {}


# ---------------------------------------------------------------------------
# Page integration
# ---------------------------------------------------------------------------


def _page_text() -> str:
    return (REPO_ROOT / PAGE).read_text(encoding="utf-8")


def _matrix_fn(tree: ast.Module) -> ast.FunctionDef:
    return next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_render_matrix_results"
    )


def test_page_exposes_render_and_a_third_tab() -> None:
    text = _page_text()
    assert "def render() -> None:" in text
    assert '"🔢 Matrix Results"' in text
    assert "_render_matrix_results(bids_root, pipeline)" in text


def test_page_does_not_call_set_page_config() -> None:
    assert "set_page_config" not in _page_text()


def test_matrix_tab_uses_plotly_chart_only_and_no_iframe() -> None:
    tree = ast.parse(_page_text())
    fn = _matrix_fn(tree)
    calls = {
        node.func.attr
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "plotly_chart" in calls
    assert "components" not in calls
    assert "html" not in calls
    assert "iframe" not in _page_text()


def test_matrix_tab_never_recomputes_statistics() -> None:
    text = _page_text()
    for forbidden in ("fdrcorrection", "statsmodels", "multipletests", "ttest"):
        assert forbidden not in text


def test_matrix_tab_controls_carry_canonical_help() -> None:
    import ui_help_registry as registry
    from utils import ui_help

    controls = {
        c.label: c
        for c in registry.discover_controls(REPO_ROOT)
        if c.source == PAGE
    }
    assert "Matrix run" in controls, sorted(controls)
    assert controls["Matrix run"].attached_canonical_key == "control.select_analysis_item"
    assert ui_help.has("control.select_analysis_item")

    csv_control = next(
        c for label, c in controls.items() if "significant edges (CSV)" in label
    )
    assert csv_control.attached_canonical_key == "side_effect.download_to_local"
    assert ui_help.has("side_effect.download_to_local")
    # A high-risk browser download also carries always-visible inline guidance.
    assert csv_control.guidance_caption_key == "side_effect.download_to_local"


def test_page_render_runs_end_to_end(tmp_path: Path) -> None:
    """render() must execute without raising in bare-mode Streamlit."""
    import importlib

    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    page.render()


def test_matrix_tab_renders_a_synthetic_canonical_run(tmp_path: Path) -> None:
    """The tab must render a real synthetic run: metadata, figure, edges, CSV."""
    import importlib

    _make_run(tmp_path)
    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    page._render_matrix_results(tmp_path, PIPELINE)


def test_matrix_tab_renders_an_incomplete_run_without_raising(tmp_path: Path) -> None:
    import importlib

    _make_run(tmp_path, with_report=False, with_tstat=False)
    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    page._render_matrix_results(tmp_path, PIPELINE)


def test_matrix_tab_renders_a_malformed_run_without_raising(tmp_path: Path) -> None:
    import importlib

    run_dir = _make_run(tmp_path)
    (run_dir / "report.json").write_text("{not json", encoding="utf-8")
    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    page._render_matrix_results(tmp_path, PIPELINE)


def test_matrix_tab_shows_an_empty_state_before_outputs_exist(tmp_path: Path) -> None:
    import importlib

    page = importlib.import_module("pages_connectivity.03_Group_Seed_Connectivity")
    # No derivatives tree at all: the tab must render its empty state.
    page._render_matrix_results(tmp_path, PIPELINE)


def test_matrix_tab_does_not_touch_group_stats_ui() -> None:
    text = _page_text()
    assert "group_stats_ui" not in text
