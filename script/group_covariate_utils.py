"""Shared, privacy-safe covariate loading and ANCOVA design-matrix utilities.

Pure helper (no Streamlit, no HPC) imported by both
``neuconn_app/scripts/group_delta_stats.py`` and ``script/group_matrix_stats.py``
(and re-exported by ``neuconn_app/utils/group_covariates.py``) so UI design
previews and statistical backends share identical math and privacy guarantees.

Privacy guarantee
-----------------
``participants.tsv`` may carry a ``Name`` column (or other PHI columns).
:func:`load_participants_covariates` inspects the header first and passes an
explicit ``usecols`` allowlist containing ONLY ``participant_id`` /
``subject_id``, ``group``, ``age``, and ``gender`` / ``sex`` (case-insensitive).
Unlisted columns are never loaded into memory, logged, or returned.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import numpy as np
import pandas as pd

SUPPORTED_COVARIATES: tuple[str, ...] = ("fd", "age", "sex")

COVARIATE_LABELS: dict[str, str] = {
    "fd": "Mean FD (ses-01 & ses-02 average)",
    "age": "Age (years, demeaned)",
    "sex": "Sex / Gender (demeaned)",
}


def parse_covariates(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    """Validate and return canonically sorted covariate tokens.

    Accepts ``None``, a comma-separated string (e.g. ``"fd,age,sex"``), or a
    sequence of tokens.  Raises ``ValueError`` for any unknown token.
    """
    if raw is None:
        return ()
    if isinstance(raw, str):
        tokens = [t.strip().lower() for t in raw.split(",") if t.strip()]
    else:
        tokens = [str(t).strip().lower() for t in raw if str(t).strip()]
    unknown = sorted({t for t in tokens if t not in SUPPORTED_COVARIATES})
    if unknown:
        raise ValueError(
            f"Unsupported covariate(s): {unknown}. "
            f"Supported: {list(SUPPORTED_COVARIATES)}"
        )
    return tuple(sorted(set(tokens)))


def canonical_covariate_slug(raw: str | Sequence[str] | None) -> str:
    """Return ``""`` when unadjusted, or ``"cov-<sorted-tokens>"``."""
    covs = parse_covariates(raw)
    if not covs:
        return ""
    return "cov-" + "-".join(covs)


def format_subject_id(value: Any) -> str:
    """Normalize participant identifiers to ``sub-XXX``."""
    subject = str(value).strip()
    if subject.startswith("sub-"):
        return subject
    digits = "".join(ch for ch in subject if ch.isdigit())
    if digits:
        return f"sub-{int(digits):03d}"
    return subject


def _detect_separator(path: Path) -> str:
    if path.suffix.lower() == ".tsv":
        return "\t"
    if path.suffix.lower() == ".csv":
        return ","
    first_line = path.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
    if first_line and "\t" in first_line[0]:
        return "\t"
    return ","


def _read_header(path: Path, sep: str) -> list[str]:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh, delimiter=sep)
        return next(reader, [])


def load_participants_covariates(path: Path) -> pd.DataFrame:
    """Load strictly non-PHI participant columns needed for group models.

    Returns a DataFrame with normalized columns drawn from:
    ``subject_id``, and (when present in the file) ``group``, ``age``, ``sex``.
    All other columns (including ``Name``) are NEVER read into memory.
    """
    table_path = Path(path)
    if not table_path.is_file():
        raise FileNotFoundError(f"Participants table not found: {table_path}")

    sep = _detect_separator(table_path)
    header = _read_header(table_path, sep)
    if not header:
        raise ValueError(f"Participants table is empty: {table_path}")

    lower_to_orig = {col.strip().lower(): col for col in header}
    id_col = lower_to_orig.get("participant_id") or lower_to_orig.get("subject_id")
    if id_col is None:
        raise ValueError(
            f"Participants table missing 'participant_id'/'subject_id': {table_path}"
        )

    usecols = [id_col]
    group_col = lower_to_orig.get("group")
    age_col = lower_to_orig.get("age")
    sex_col = lower_to_orig.get("gender") or lower_to_orig.get("sex")
    for col in (group_col, age_col, sex_col):
        if col is not None and col not in usecols:
            usecols.append(col)

    df = pd.read_csv(
        table_path,
        sep=sep,
        usecols=usecols,
        dtype={id_col: str},
        keep_default_na=True,
    )
    out = pd.DataFrame()
    out["subject_id"] = df[id_col].map(
        lambda v: format_subject_id(v) if pd.notna(v) and str(v).strip() else None
    )
    out = out.dropna(subset=["subject_id"]).copy()
    idx = out.index

    if group_col is not None:
        out["group"] = (
            df.loc[idx, group_col]
            .astype(str)
            .str.strip()
            .str.lower()
            .replace({"nan": np.nan, "": np.nan})
        )
    if age_col is not None:
        out["age"] = pd.to_numeric(df.loc[idx, age_col], errors="coerce")
    if sex_col is not None:
        out["sex"] = df.loc[idx, sex_col].map(_encode_sex)

    return out.drop_duplicates(subset=["subject_id"], keep="first").reset_index(drop=True)


def _encode_sex(value: Any) -> float:
    """Encode biological sex / gender as ``+0.5`` (female) / ``-0.5`` (male)."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return np.nan
    token = str(value).strip().upper()
    if not token or token in {"NA", "N/A", "NAN", "NONE", "NULL"}:
        return np.nan
    if token in {"F", "FEMALE", "1"}:
        return 0.5
    if token in {"M", "MALE", "0"}:
        return -0.5
    raise ValueError(f"Unrecognized sex/gender encoding value: {value!r}")


def _read_session_mean_fd(motion_tsv: Path) -> float:
    """Compute mean framewise displacement from an XCP-D ``*_motion.tsv``."""
    df = pd.read_csv(motion_tsv, sep="\t", usecols=lambda c: c == "framewise_displacement")
    if "framewise_displacement" not in df.columns:
        return np.nan
    vals = pd.to_numeric(df["framewise_displacement"], errors="coerce").dropna()
    if vals.empty:
        return np.nan
    return float(vals.mean())


def compute_subject_mean_fd(
    bids_root: Path,
    pipeline: str,
    subjects: Iterable[str],
    sessions: Sequence[str] = ("ses-01", "ses-02"),
) -> dict[str, float]:
    """Compute average mean FD across *sessions* for each subject from XCP-D motion TSVs.

    Returns ``{subject_id: mean_fd}``.  A subject missing any requested session's
    motion TSV or FD values is mapped to ``np.nan`` (fail-closed downstream).
    """
    xcpd_root = Path(bids_root) / "derivatives" / "preprocessing" / "xcpd" / pipeline
    result: dict[str, float] = {}
    for raw_sub in subjects:
        sub = format_subject_id(raw_sub)
        ses_fds: list[float] = []
        complete = True
        for ses in sessions:
            func_dir = xcpd_root / sub / ses / "func"
            if not func_dir.is_dir():
                complete = False
                break
            hits = sorted(func_dir.glob("*_task-rest_motion.tsv"))
            if not hits:
                hits = sorted(func_dir.glob("*_motion.tsv"))
            if not hits:
                complete = False
                break
            if len(hits) > 1:
                raise ValueError(
                    f"Ambiguous motion TSV files for {sub}/{ses}: {[p.name for p in hits]}"
                )
            fd_val = _read_session_mean_fd(hits[0])
            if not np.isfinite(fd_val):
                complete = False
                break
            ses_fds.append(fd_val)
        result[sub] = float(np.mean(ses_fds)) if (complete and len(ses_fds) == len(sessions)) else np.nan
    return result


@dataclass(frozen=True)
class AncovaDesign:
    """Validated covariate-adjusted GLM design for longitudinal delta models."""

    subjects: list[str]
    groups: list[str]
    covariates: tuple[str, ...]
    design_columns: list[str]
    design_matrix: np.ndarray
    contrast_matrix: np.ndarray
    n_walking: int
    n_control: int
    residual_df: int
    excluded_missing_covariates: list[dict[str, Any]]
    covariate_table: pd.DataFrame


def build_delta_ancova_design(
    *,
    subjects: Sequence[str],
    groups: Optional[Sequence[str]],
    covariates: str | Sequence[str] | None,
    bids_root: Path,
    pipeline: str,
    participants_tsv: Optional[Path] = None,
    two_group: bool = True,
    sessions: Sequence[str] = ("ses-01", "ses-02"),
    min_per_group: int = 2,
    min_residual_df: int = 3,
    fd_by_subject: Optional[dict[str, float]] = None,
) -> AncovaDesign:
    """Build a rank-checked ANCOVA design on per-subject ``Post - Pre`` deltas.

    For ``two_group=True`` (Walking vs Control):
        * Col 0: ``Walking`` indicator (``1`` walking, ``0`` control)
        * Col 1: ``Control`` indicator (``1`` control, ``0`` walking)
        * Cols 2..: demeaned covariates in canonical sorted order (``age``, ``fd``, ``sex``)
        * Contrasts: ``[1, -1, 0, ...]`` (Walking > Control) and ``[-1, 1, 0, ...]`` (Control > Walking)

    For ``two_group=False`` (one-sample paired delta with optional covariates):
        * Col 0: ``Intercept`` (``1`` for all subjects)
        * Cols 1..: demeaned covariates in canonical sorted order
        * Contrast: ``[1, 0, ...]`` (ses-02 > ses-01 adjusted at covariate mean)
    """
    covs = parse_covariates(covariates)
    norm_subjects = [format_subject_id(s) for s in subjects]
    if len(set(norm_subjects)) != len(norm_subjects):
        raise ValueError("Duplicate subject IDs passed to build_delta_ancova_design.")

    # Resolve participant demographics only when needed for groups, age, or sex.
    demo_df: Optional[pd.DataFrame] = None
    need_demo = ("age" in covs) or ("sex" in covs) or (groups is None and two_group)
    if need_demo:
        if participants_tsv is None:
            cand_tsv = Path(bids_root) / "bids" / "participants.tsv"
            cand_csv = Path(bids_root) / "group.csv"
            participants_tsv = cand_tsv if cand_tsv.exists() else cand_csv
        demo_df = load_participants_covariates(Path(participants_tsv))

    if groups is None:
        if not two_group:
            norm_groups = [""] * len(norm_subjects)
        else:
            if demo_df is None or "group" not in demo_df.columns:
                raise ValueError("Group assignments unavailable; provide participants.tsv with 'group'.")
            grp_lookup = dict(zip(demo_df["subject_id"], demo_df["group"]))
            norm_groups = [str(grp_lookup.get(s, "")).strip().lower() for s in norm_subjects]
    else:
        if len(groups) != len(norm_subjects):
            raise ValueError("Length mismatch between subjects and groups.")
        norm_groups = [str(g).strip().lower() for g in groups]

    # Preload optional covariate lookups.
    age_lookup: dict[str, float] = {}
    sex_lookup: dict[str, float] = {}
    if demo_df is not None:
        if "age" in covs:
            if "age" not in demo_df.columns:
                raise ValueError("Requested covariate 'age' not found in participants table.")
            age_lookup = dict(zip(demo_df["subject_id"], demo_df["age"]))
        if "sex" in covs:
            if "sex" not in demo_df.columns:
                raise ValueError("Requested covariate 'sex' ('Gender'/'sex') not found in participants table.")
            sex_lookup = dict(zip(demo_df["subject_id"], demo_df["sex"]))

    fd_lookup: dict[str, float] = {}
    if "fd" in covs:
        if fd_by_subject is not None:
            fd_lookup = {format_subject_id(k): float(v) for k, v in fd_by_subject.items()}
        else:
            fd_lookup = compute_subject_mean_fd(
                Path(bids_root), pipeline, norm_subjects, sessions=sessions
            )

    # Filter subjects and record missing covariates without any PHI.
    kept_rows: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for sub, grp in zip(norm_subjects, norm_groups):
        if two_group and grp not in {"walking", "control"}:
            continue
        missing: list[str] = []
        row: dict[str, Any] = {"subject_id": sub, "group": grp}
        if "age" in covs:
            val = age_lookup.get(sub, np.nan)
            if not np.isfinite(val):
                missing.append("age")
            else:
                row["age"] = float(val)
        if "fd" in covs:
            val = fd_lookup.get(sub, np.nan)
            if not np.isfinite(val):
                missing.append("fd")
            else:
                row["fd"] = float(val)
        if "sex" in covs:
            val = sex_lookup.get(sub, np.nan)
            if not np.isfinite(val):
                missing.append("sex")
            else:
                row["sex"] = float(val)
        if missing:
            excluded.append({"subject_id": sub, "missing": missing})
        else:
            kept_rows.append(row)

    if not kept_rows:
        raise ValueError("No eligible subjects remain after covariate filtering.")

    cov_df = pd.DataFrame(kept_rows)
    if two_group:
        # Canonical ordering: walking sorted, then control sorted.
        cov_df["_grp_ord"] = cov_df["group"].map({"walking": 0, "control": 1})
        cov_df = cov_df.sort_values(["_grp_ord", "subject_id"]).drop(columns=["_grp_ord"]).reset_index(drop=True)
        n_walking = int((cov_df["group"] == "walking").sum())
        n_control = int((cov_df["group"] == "control").sum())
        if n_walking < min_per_group or n_control < min_per_group:
            raise ValueError(
                f"Need at least {min_per_group} subjects per group after covariate filtering; "
                f"got {n_walking} walking and {n_control} control."
            )
        cols = [
            (cov_df["group"] == "walking").to_numpy(dtype=np.float64),
            (cov_df["group"] == "control").to_numpy(dtype=np.float64),
        ]
        design_columns = ["Walking", "Control"]
    else:
        cov_df = cov_df.sort_values("subject_id").reset_index(drop=True)
        n_walking = 0
        n_control = 0
        cols = [np.ones(len(cov_df), dtype=np.float64)]
        design_columns = ["Intercept"]

    for cov in covs:
        vals = cov_df[cov].to_numpy(dtype=np.float64)
        centered = vals - np.mean(vals)
        cov_df[f"{cov}_centered"] = centered
        cols.append(centered)
        design_columns.append(cov)

    design_mat = np.column_stack(cols)
    n_obs, n_params = design_mat.shape
    residual_df = n_obs - n_params
    if residual_df < min_residual_df:
        raise ValueError(
            f"Insufficient residual degrees of freedom ({residual_df} = {n_obs} - {n_params}; "
            f"minimum required: {min_residual_df})."
        )
    rank = int(np.linalg.matrix_rank(design_mat))
    if rank < n_params:
        raise ValueError(
            f"Design matrix is rank-deficient (rank={rank} < columns={n_params}) "
            f"for columns {design_columns}. Remove a constant/collinear covariate."
        )

    if two_group:
        con = np.zeros((2, n_params), dtype=np.float64)
        con[0, 0], con[0, 1] = 1.0, -1.0  # Walking > Control
        con[1, 0], con[1, 1] = -1.0, 1.0  # Control > Walking
    else:
        con = np.zeros((1, n_params), dtype=np.float64)
        con[0, 0] = 1.0

    return AncovaDesign(
        subjects=cov_df["subject_id"].tolist(),
        groups=cov_df["group"].tolist(),
        covariates=covs,
        design_columns=design_columns,
        design_matrix=design_mat,
        contrast_matrix=con,
        n_walking=n_walking,
        n_control=n_control,
        residual_df=residual_df,
        excluded_missing_covariates=excluded,
        covariate_table=cov_df,
    )


def write_fsl_vest_file(path: Path, matrix: np.ndarray, header_key: str) -> None:
    """Write an FSL ASCII VEST matrix file (``design.mat`` / ``design.con``)."""
    arr = np.atleast_2d(np.asarray(matrix, dtype=np.float64))
    lines = [
        f"/NumWaves {arr.shape[1]}",
        f"/{header_key} {arr.shape[0]}",
        "/Matrix",
    ]
    for row in arr:
        lines.append(" ".join(f"{val:.6f}" for val in row))
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
