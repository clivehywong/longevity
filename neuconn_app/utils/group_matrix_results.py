"""Canonical NETWORK group-matrix run paths, discovery, loading and filtering.

This is a **pure** shared helper for the group-level *network* matrix results
written by ``script/group_matrix_stats.py``.  It performs no Streamlit calls, no
HPC access and no statistical computation: it only resolves the canonical run
directory, discovers runs on disk, loads the backend output files with
validation, and filters edges using the **backend's own** significance decision.

Canonical run directory (fixed backend filenames inside it)::

    derivatives/connectivity/<pipeline>/group/network/atlas-<atlas>/
        measure-<measure>/<contrast>/<method>/
            tstat.tsv               parcel x parcel t-statistic matrix
            pcorr.tsv               corrected p-value matrix (same shape)
            significant_edges.tsv   ALL tested edges: parcel_i, parcel_j, t, p_corr, sig
            components.tsv          [NBS only] component_id, size, p, member_edges
            report.json             method params, N, runtime, RNG seed
            report.html             summary + embedded -log10(p) heatmap

Scope is deliberately limited to **network** group matrices.  Seed / 1xN
matrices are not part of this layout and are rejected by :func:`load_run`; no
seed-matrix layout is invented here.

Nothing in this module recomputes p-values, FDR, NBS or any correction.  Edge
significance is taken from the backend ``sig`` column; only when that column is
absent does the caller-supplied ``alpha`` get compared against the backend
``p_corr`` column.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

__all__ = [
    "MatrixRunError",
    "MatrixRun",
    "MatrixRunResult",
    "TSTAT_FILE",
    "PCORR_FILE",
    "SIG_EDGES_FILE",
    "COMPONENTS_FILE",
    "REPORT_JSON_FILE",
    "REPORT_HTML_FILE",
    "RUN_MARKER_FILES",
    "REQUIRED_EDGE_COLUMNS",
    "SUPPORTED_CONTRASTS",
    "DEFAULT_ALPHA",
    "REPORT_METADATA_WHITELIST",
    "validate_path_component",
    "canonical_run_relpath",
    "resolve_run_dir",
    "discover_runs",
    "read_report_json",
    "resolve_report_alpha",
    "public_report_metadata",
    "load_run",
    "filter_significant_edges",
    "masked_tstat_matrix",
    "tstat_color_range",
    "filtered_edges_csv",
]


class MatrixRunError(RuntimeError):
    """A canonical group-matrix run is missing, incomplete or malformed."""


# ---------------------------------------------------------------------------
# Fixed backend filenames
# ---------------------------------------------------------------------------

TSTAT_FILE = "tstat.tsv"
PCORR_FILE = "pcorr.tsv"
SIG_EDGES_FILE = "significant_edges.tsv"
COMPONENTS_FILE = "components.tsv"
REPORT_JSON_FILE = "report.json"
REPORT_HTML_FILE = "report.html"

#: Any one of these marks a directory as a backend run directory.
RUN_MARKER_FILES: Tuple[str, ...] = (
    TSTAT_FILE,
    PCORR_FILE,
    SIG_EDGES_FILE,
    COMPONENTS_FILE,
    REPORT_JSON_FILE,
    REPORT_HTML_FILE,
)

#: Columns ``significant_edges.tsv`` must carry.  ``sig`` is optional and its
#: absence switches filtering to the backend ``p_corr`` column.
REQUIRED_EDGE_COLUMNS: Tuple[str, ...] = ("parcel_i", "parcel_j", "t", "p_corr")

#: Contrasts the ``group_matrix_stats.py`` backend actually supports.
SUPPORTED_CONTRASTS: Tuple[str, ...] = (
    "ses-02_minus_ses-01",
    "walking_minus_control_delta",
)

#: Allowed covariate tokens in canonical run path suffixes and report metadata.
ALLOWED_COVARIATE_TOKENS: frozenset[str] = frozenset({"age", "fd", "sex"})

#: Explicit fallback alpha, used only when the backend ``sig`` column is absent
#: **and** ``report.json`` does not record an alpha of its own.
DEFAULT_ALPHA = 0.05

#: Conservative **whitelist** of non-path statistical / run parameters that may
#: be shown in the UI.  Everything else in ``report.json`` — including
#: ``bids_root``, ``group_csv``, ``out``, any absolute path and the subject
#: identifier list — is deliberately omitted.  A blacklist would silently leak
#: whatever new key the backend starts writing.
REPORT_METADATA_WHITELIST: Tuple[str, ...] = (
    "method",
    "contrast",
    "base_contrast",
    "covariates",
    "df",
    "measure",
    "kind",
    "atlas",
    "n_subjects",
    "n_walking",
    "n_control",
    "n_parcels",
    "n_edges",
    "n_significant",
    "threshold_t",
    "n_permutations",
    "fwer_min_p",
    "alpha",
    "rng_seed",
    "runtime_s",
)

_TRUE_TOKENS = frozenset({"true", "t", "yes", "y", "1", "1.0"})
_FALSE_TOKENS = frozenset({"false", "f", "no", "n", "0", "0.0"})


# ---------------------------------------------------------------------------
# Path-component validation and canonical run paths
# ---------------------------------------------------------------------------

def validate_path_component(name: Any, field_name: str) -> str:
    """Return *name* as a safe single path component, or raise.

    Rejects empty / whitespace-only values, ``.`` and ``..`` traversal, any
    path separator (``/`` and ``\\`` on every platform), NUL bytes and values
    with leading or trailing whitespace.
    """
    if name is None:
        raise ValueError(f"{field_name} must not be None")
    text = str(name)
    if not text or not text.strip():
        raise ValueError(f"{field_name} must be a non-empty path component")
    if text != text.strip():
        raise ValueError(
            f"{field_name} must not have leading or trailing whitespace: {name!r}"
        )
    if "\x00" in text:
        raise ValueError(f"{field_name} must not contain a NUL byte: {name!r}")
    if "/" in text or "\\" in text:
        raise ValueError(f"{field_name} must not contain a path separator: {name!r}")
    if text in (".", ".."):
        raise ValueError(f"{field_name} must not be a traversal component: {name!r}")
    # Belt and braces: a component must survive Path() as a single name.
    if Path(text).name != text or len(Path(text).parts) != 1:
        raise ValueError(f"{field_name} must be a single path component: {name!r}")
    return text


def canonical_run_relpath(
    pipeline: str,
    atlas: str,
    measure: str,
    contrast: str,
    method: str,
    covariates: Sequence[str] = (),
) -> str:
    """Return the canonical run directory as a POSIX path **relative to the
    project root**, ending in a trailing slash.

    ``derivatives/connectivity/<pipeline>/group/network/atlas-<atlas>/
    measure-<measure>/<contrast[_cov-...]>/<method>/``
    """
    cov_tokens = sorted(
        {str(c).strip().lower() for c in (covariates or ()) if str(c).strip()}
    )
    unknown_covs = [c for c in cov_tokens if c not in ALLOWED_COVARIATE_TOKENS]
    if unknown_covs:
        raise ValueError(f"Unsupported covariate token(s): {unknown_covs}")
    contrast_dir = f"{contrast}_cov-{'-'.join(cov_tokens)}" if cov_tokens else contrast
    parts = [
        validate_path_component(pipeline, "pipeline"),
        validate_path_component(atlas, "atlas"),
        validate_path_component(measure, "measure"),
        validate_path_component(contrast_dir, "contrast"),
        validate_path_component(method, "method"),
    ]
    pipeline_, atlas, measure, contrast_dir, method = parts
    return (
        "derivatives/connectivity/"
        f"{pipeline_}/group/network/atlas-{atlas}/measure-{measure}/"
        f"{contrast_dir}/{method}/"
    )


def resolve_run_dir(
    bids_root: Any,
    pipeline: str,
    atlas: str,
    measure: str,
    contrast: str,
    method: str,
    covariates: Sequence[str] = (),
) -> Path:
    """Resolve the canonical run directory under *bids_root*."""
    return Path(bids_root) / canonical_run_relpath(
        pipeline, atlas, measure, contrast, method, covariates=covariates
    )


# NOTE (Stage B reviewer correction): network matrix submissions ALWAYS use the
# canonical location ``derivatives/connectivity/<pipeline>/group/network/...``
# beneath the project, regardless of the generic "Output root" field.  There is
# deliberately no custom-root resolution helper here: the generic output root
# applies to voxel and seed-matrix outputs only, and discovery is never widened
# to arbitrary custom roots.


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MatrixRun:
    """One discovered canonical network run directory."""

    run_dir: Path
    rel_key: str
    pipeline: str
    atlas: str
    measure: str
    contrast: str
    method: str
    has_tstat: bool
    has_pcorr: bool
    has_edges: bool
    has_report_json: bool
    has_report_html: bool
    has_components: bool

    @property
    def is_complete(self) -> bool:
        """A run is complete when the backend wrote its core outputs."""
        return bool(self.has_tstat and self.has_edges and self.has_report_json)

    @property
    def label(self) -> str:
        return f"{self.atlas} · {self.measure} · {self.contrast} · {self.method}"

    def missing_files(self) -> List[str]:
        missing = []
        if not self.has_tstat:
            missing.append(TSTAT_FILE)
        if not self.has_edges:
            missing.append(SIG_EDGES_FILE)
        if not self.has_report_json:
            missing.append(REPORT_JSON_FILE)
        return missing


def discover_runs(bids_root: Any, pipeline: str) -> List[MatrixRun]:
    """Discover canonical network runs for *pipeline*.

    Walks exactly the canonical depth
    ``group/network/atlas-*/measure-*/<contrast>/<method>`` and records every
    directory that holds at least one backend marker file.  A missing base
    directory yields an empty list rather than raising, so an empty project
    renders an explicit empty state.
    """
    try:
        pipeline = validate_path_component(pipeline, "pipeline")
    except ValueError:
        return []

    base = Path(bids_root) / "derivatives" / "connectivity" / pipeline / "group" / "network"
    if not base.is_dir():
        return []

    runs: List[MatrixRun] = []
    for atlas_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        if not atlas_dir.name.startswith("atlas-"):
            continue
        atlas = atlas_dir.name[len("atlas-"):]
        if not atlas:
            continue
        for measure_dir in sorted(p for p in atlas_dir.iterdir() if p.is_dir()):
            if not measure_dir.name.startswith("measure-"):
                continue
            measure = measure_dir.name[len("measure-"):]
            if not measure:
                continue
            for contrast_dir in sorted(p for p in measure_dir.iterdir() if p.is_dir()):
                for method_dir in sorted(p for p in contrast_dir.iterdir() if p.is_dir()):
                    present = {name for name in RUN_MARKER_FILES if (method_dir / name).is_file()}
                    if not present:
                        continue
                    try:
                        rel_key = method_dir.relative_to(Path(bids_root)).as_posix()
                    except ValueError:  # pragma: no cover - defensive
                        rel_key = method_dir.as_posix()
                    runs.append(
                        MatrixRun(
                            run_dir=method_dir,
                            rel_key=rel_key,
                            pipeline=pipeline,
                            atlas=atlas,
                            measure=measure,
                            contrast=contrast_dir.name,
                            method=method_dir.name,
                            has_tstat=TSTAT_FILE in present,
                            has_pcorr=PCORR_FILE in present,
                            has_edges=SIG_EDGES_FILE in present,
                            has_report_json=REPORT_JSON_FILE in present,
                            has_report_html=REPORT_HTML_FILE in present,
                            has_components=COMPONENTS_FILE in present,
                        )
                    )
    runs.sort(key=lambda r: r.rel_key)
    return runs


# ---------------------------------------------------------------------------
# Loading and validation
# ---------------------------------------------------------------------------

@dataclass
class MatrixRunResult:
    """A loaded, validated canonical network run."""

    run_dir: Path
    labels: List[str]
    tstat: np.ndarray
    pcorr: Optional[np.ndarray]
    edges: pd.DataFrame
    report: Optional[Dict[str, Any]] = None
    components: Optional[pd.DataFrame] = None
    warnings: List[str] = field(default_factory=list)


def _duplicate_labels(labels: List[str]) -> List[str]:
    """Return the duplicated entries of *labels*, preserving first-seen order."""
    seen: set = set()
    dupes: List[str] = []
    for label in labels:
        if label in seen and label not in dupes:
            dupes.append(label)
        seen.add(label)
    return dupes


def _raw_header_columns(path: Path) -> List[str]:
    """Return the raw TSV header column names (excluding the index field).

    ``pandas.read_csv`` silently mangles duplicate column names (``B`` becomes
    ``B.1``), so the duplicates have to be read from the file itself.
    """
    try:
        with path.open("r", encoding="utf-8") as handle:
            first = handle.readline().rstrip("\r\n")
    except OSError as exc:  # pragma: no cover - defensive
        raise MatrixRunError(f"could not read the header of {path.name}: {exc}") from exc
    if not first:
        return []
    fields = first.split("\t")
    return [field for field in fields[1:]] if len(fields) > 1 else []


def _read_matrix(path: Path, what: str) -> Tuple[np.ndarray, List[str], List[str]]:
    """Read a square labelled TSV matrix; return (values, row labels, col labels).

    Duplicate row labels and duplicate column labels are rejected **before** any
    label-to-index mapping is built, because a duplicated label would make the
    masking / index lookup silently depend on which occurrence was visited
    first.  Column duplicates are detected from the raw header, since pandas
    would otherwise rename them.
    """
    try:
        df = pd.read_csv(path, sep="\t", index_col=0)
    except Exception as exc:  # noqa: BLE001 - surfaced as a run error
        raise MatrixRunError(f"{what} could not be read ({path.name}): {exc}") from exc

    if df.empty:
        raise MatrixRunError(f"{what} is empty ({path.name})")
    if df.shape[0] != df.shape[1]:
        raise MatrixRunError(
            f"{what} is not square ({df.shape[0]}x{df.shape[1]} in {path.name}); "
            "seed / 1xN matrices are not part of this viewer."
        )
    row_labels = [str(v) for v in df.index]
    col_labels = [str(v) for v in df.columns]

    dup_rows = _duplicate_labels(row_labels)
    if dup_rows:
        raise MatrixRunError(
            f"{what} has duplicate row label(s) in {path.name}: "
            f"{', '.join(dup_rows[:5])}"
        )
    raw_columns = _raw_header_columns(path)
    dup_cols = _duplicate_labels([str(name) for name in raw_columns]) or (
        _duplicate_labels(col_labels)
    )
    if dup_cols:
        raise MatrixRunError(
            f"{what} has duplicate column label(s) in {path.name}: "
            f"{', '.join(dup_cols[:5])}"
        )
    if row_labels != col_labels:
        raise MatrixRunError(
            f"{what} row and column labels do not match ({path.name})"
        )
    try:
        values = df.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise MatrixRunError(f"{what} holds non-numeric values ({path.name}): {exc}") from exc
    return values, row_labels, col_labels


def resolve_report_alpha(report: Optional[Dict[str, Any]]) -> Tuple[float, str]:
    """Return ``(alpha, source)`` for the ``p_corr`` fallback comparison.

    ``source`` is ``"report_json"`` when ``report.json`` records a usable alpha,
    otherwise ``"default"`` (the explicit :data:`DEFAULT_ALPHA` fallback).  The
    fallback is never described as a backend alpha.
    """
    if isinstance(report, dict):
        raw = report.get("alpha")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            value = float(raw)
            if 0.0 < value < 1.0:
                return value, "report_json"
    return DEFAULT_ALPHA, "default"


def _looks_path_like(value: str) -> bool:
    """True when a string value looks like a filesystem path."""
    text = value.strip()
    if not text:
        return False
    if text.startswith(("/", "\\", "~")):
        return True
    if "/" in text or "\\" in text:
        return True
    # Windows drive-letter form, e.g. C:\\data
    return len(text) > 2 and text[1] == ":" and text[2] in ("/", "\\")


def public_report_metadata(report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the conservative, non-path subset of ``report.json`` safe to show.

    An explicit **whitelist** of statistical / run parameters is used.  Keys
    outside it (``bids_root``, ``group_csv``, ``out``, subject identifier lists,
    and anything a future backend version starts writing) are dropped, and a
    whitelisted key is still dropped when its value is not a plain scalar or
    looks path-like.  ``report.json`` itself is never modified on disk.
    """
    if not isinstance(report, dict):
        return {}
    public: Dict[str, Any] = {}
    for key in REPORT_METADATA_WHITELIST:
        if key not in report:
            continue
        value = report[key]
        if value is None or isinstance(value, bool):
            public[key] = value
            continue
        if isinstance(value, (int, float)):
            public[key] = value
            continue
        if key == "covariates":
            if isinstance(value, list):
                safe_covs = [
                    str(item).strip().lower()
                    for item in value
                    if isinstance(item, str)
                    and str(item).strip().lower() in ALLOWED_COVARIATE_TOKENS
                ]
                public[key] = ", ".join(sorted(set(safe_covs))) if safe_covs else "none"
            elif isinstance(value, str):
                safe_covs = [
                    tok.strip().lower()
                    for tok in value.split(",")
                    if tok.strip().lower() in ALLOWED_COVARIATE_TOKENS
                ]
                public[key] = ", ".join(sorted(set(safe_covs))) if safe_covs else "none"
            continue
        if isinstance(value, str):
            if _looks_path_like(value):
                continue
            public[key] = value
            continue
        # Other lists / dicts (e.g. subject identifier lists) are never shown.
    return public


def read_report_json(run_dir: Any) -> Optional[Dict[str, Any]]:
    """Return the parsed ``report.json``, or ``None`` when it does not exist.

    A malformed ``report.json`` raises :class:`MatrixRunError` so the page can
    report it rather than silently showing nothing.
    """
    path = Path(run_dir) / REPORT_JSON_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise MatrixRunError(f"{REPORT_JSON_FILE} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise MatrixRunError(f"{REPORT_JSON_FILE} must contain a JSON object")
    return data


def _read_edges(path: Path) -> pd.DataFrame:
    try:
        edges = pd.read_csv(path, sep="\t")
    except Exception as exc:  # noqa: BLE001
        raise MatrixRunError(
            f"{SIG_EDGES_FILE} could not be read: {exc}"
        ) from exc
    missing = [c for c in REQUIRED_EDGE_COLUMNS if c not in edges.columns]
    if missing:
        raise MatrixRunError(
            f"{SIG_EDGES_FILE} is missing required column(s): {', '.join(missing)}"
        )
    return edges


def load_run(run_dir: Any) -> MatrixRunResult:
    """Load and validate one canonical network run directory.

    Raises :class:`MatrixRunError` for a missing / incomplete / malformed run.
    Never recomputes any statistic.
    """
    run_path = Path(run_dir)
    if not run_path.is_dir():
        raise MatrixRunError(f"run directory does not exist: {run_path}")

    tstat_path = run_path / TSTAT_FILE
    edges_path = run_path / SIG_EDGES_FILE
    if not tstat_path.is_file():
        raise MatrixRunError(f"{TSTAT_FILE} is missing in {run_path.name}")
    if not edges_path.is_file():
        raise MatrixRunError(f"{SIG_EDGES_FILE} is missing in {run_path.name}")

    tstat, labels, _cols = _read_matrix(tstat_path, "t-statistic matrix")

    pcorr: Optional[np.ndarray] = None
    pcorr_path = run_path / PCORR_FILE
    if pcorr_path.is_file():
        pcorr, pcorr_labels, _ = _read_matrix(pcorr_path, "corrected p-value matrix")
        if pcorr_labels != labels:
            raise MatrixRunError(
                f"{PCORR_FILE} labels do not match {TSTAT_FILE} labels"
            )

    edges = _read_edges(edges_path)

    known = set(labels)
    unknown = {
        str(v)
        for col in ("parcel_i", "parcel_j")
        for v in edges[col].tolist()
        if str(v) not in known
    }
    if unknown:
        sample = ", ".join(sorted(unknown)[:5])
        raise MatrixRunError(
            f"{SIG_EDGES_FILE} references parcel label(s) absent from {TSTAT_FILE}: {sample}"
        )

    report = read_report_json(run_path)

    components: Optional[pd.DataFrame] = None
    components_path = run_path / COMPONENTS_FILE
    if components_path.is_file():
        try:
            components = pd.read_csv(components_path, sep="\t")
        except Exception as exc:  # noqa: BLE001
            raise MatrixRunError(f"{COMPONENTS_FILE} could not be read: {exc}") from exc

    warnings: List[str] = []
    if pcorr is None:
        warnings.append(f"{PCORR_FILE} is absent; the corrected p-value matrix is not shown.")

    return MatrixRunResult(
        run_dir=run_path,
        labels=labels,
        tstat=tstat,
        pcorr=pcorr,
        edges=edges,
        report=report,
        components=components,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Backend-significance filtering (no recorrection)
# ---------------------------------------------------------------------------

def _parse_bool_series(series: pd.Series) -> np.ndarray:
    """Parse a backend ``sig`` column robustly into a boolean array.

    Accepts real booleans, 0/1 numerics and the usual textual spellings.
    Anything else raises :class:`MatrixRunError` rather than silently
    degrading to an alpha comparison.
    """
    if pd.api.types.is_bool_dtype(series):
        return series.to_numpy(dtype=bool)

    if pd.api.types.is_numeric_dtype(series):
        values = series.to_numpy(dtype=float)
        if np.isnan(values).any():
            raise MatrixRunError(f"{SIG_EDGES_FILE} 'sig' column holds missing values")
        if not np.isin(values, (0.0, 1.0)).all():
            raise MatrixRunError(
                f"{SIG_EDGES_FILE} 'sig' column holds values that are not 0/1"
            )
        return values.astype(bool)

    out = np.zeros(len(series), dtype=bool)
    for idx, raw in enumerate(series.tolist()):
        if isinstance(raw, (bool, np.bool_)):
            out[idx] = bool(raw)
            continue
        if raw is None or (isinstance(raw, float) and np.isnan(raw)):
            raise MatrixRunError(f"{SIG_EDGES_FILE} 'sig' column holds missing values")
        token = str(raw).strip().lower()
        if token in _TRUE_TOKENS:
            out[idx] = True
        elif token in _FALSE_TOKENS:
            out[idx] = False
        else:
            raise MatrixRunError(
                f"{SIG_EDGES_FILE} 'sig' column holds an unparseable value: {raw!r}"
            )
    return out


def filter_significant_edges(
    edges: pd.DataFrame,
    alpha: float = 0.05,
) -> Tuple[pd.DataFrame, str]:
    """Return ``(significant_edges, filter_source)``.

    ``significant_edges.tsv`` holds **all** tested edges.  Filtering uses the
    backend ``sig`` column when present; only when ``sig`` is absent is
    ``p_corr < alpha`` used, matching the backend's own ``p_corr < alpha``
    decision (strict, not ``<=``).  No p-value, FDR, NBS or any other
    correction is recomputed here.
    """
    if "sig" in edges.columns:
        mask = _parse_bool_series(edges["sig"])
        source = "backend_sig"
    else:
        if "p_corr" not in edges.columns:
            raise MatrixRunError(
                f"{SIG_EDGES_FILE} has neither a 'sig' nor a 'p_corr' column"
            )
        try:
            p_corr = edges["p_corr"].to_numpy(dtype=float)
        except (TypeError, ValueError) as exc:
            raise MatrixRunError(
                f"{SIG_EDGES_FILE} 'p_corr' column is not numeric: {exc}"
            ) from exc
        if np.isnan(p_corr).any():
            raise MatrixRunError(f"{SIG_EDGES_FILE} 'p_corr' column holds missing values")
        mask = p_corr < float(alpha)
        source = "p_corr_alpha"

    filtered = edges.loc[mask].reset_index(drop=True)
    return filtered, source


# ---------------------------------------------------------------------------
# Presentation helpers (pure)
# ---------------------------------------------------------------------------

def masked_tstat_matrix(
    result: MatrixRunResult,
    significant_edges: pd.DataFrame,
) -> Tuple[np.ndarray, List[str]]:
    """Return ``(matrix, labels)`` with every non-significant edge masked to NaN.

    The diagonal is preserved (it is not an edge).  No value is rescaled or
    recomputed; only masking happens.
    """
    labels = list(result.labels)
    index = {label: i for i, label in enumerate(labels)}
    n = len(labels)
    keep = np.zeros((n, n), dtype=bool)
    np.fill_diagonal(keep, True)

    for parcel_i, parcel_j in zip(
        significant_edges["parcel_i"].tolist(),
        significant_edges["parcel_j"].tolist(),
    ):
        i = index.get(str(parcel_i))
        j = index.get(str(parcel_j))
        if i is None or j is None or i == j:
            continue
        keep[i, j] = True
        keep[j, i] = True

    masked = np.array(result.tstat, dtype=float, copy=True)
    masked[~keep] = np.nan
    return masked, labels


def tstat_color_range(matrix: np.ndarray) -> Tuple[float, float]:
    """Return a **signed** symmetric ``(-abs_max, +abs_max)`` colour range.

    A t-statistic matrix is signed, so the scale must be zero-anchored and
    symmetric.  A degenerate matrix (no finite value, or a non-positive
    maximum) falls back to ``(-1.0, 1.0)`` rather than producing an invalid
    scale.
    """
    finite = np.asarray(matrix, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return -1.0, 1.0
    abs_max = float(np.max(np.abs(finite)))
    if not np.isfinite(abs_max) or abs_max <= 0.0:
        return -1.0, 1.0
    return -abs_max, abs_max


def filtered_edges_csv(significant_edges: pd.DataFrame) -> str:
    """Serialise the filtered significant edges for browser CSV export."""
    return significant_edges.to_csv(index=False)
