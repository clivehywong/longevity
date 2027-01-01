#!/usr/bin/env python3
"""
Delta (Post−Pre) Group-Level Statistics Pipeline

Faster alternative to mixed-design ANOVA for Group×Time interaction.

**Workflow:**
1. Validate inputs (FSL tools, canonical CSV)
2. Load canonical subject order; drop unpaired subjects BEFORE computation
3. Collect ses-01 and ses-02 z-maps per subject
4. Compute per-subject delta maps: fslmaths ses02 -sub ses01 delta.nii.gz
5. Merge delta maps into 4D NIfTI (walking first, then control)
6. Generate two-sample t-test design files (NO -D flag)
7. Run FSL randomise WITHOUT -D, with -T (TFCE) or -c 2.3 (GRF)
8. Generate metadata.json with subject_order for visualization
9. Apply FDR if requested

**Usage:**
  python group_delta_stats.py \\
    --bids-root /path/to/project \\
    --seed atlas-4S256Parcels:RH_Cont_Par_1 \\
    --pipeline fc \\
    --measure pearson \\
    --n-perms 5000

**Dependencies:**
  - FSL (fslmaths, fslmerge, randomise must be in PATH)
  - Python: numpy, nibabel, pandas, subprocess
"""

import sys
import os
import argparse
import logging
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
import subprocess

import numpy as np
import pandas as pd
import nibabel as nib

sys.path.insert(0, str(Path(__file__).parent.parent))

from utils.group_stats_validation import SubjectDataValidator
from utils.seed_viz import cli_token_to_seed_dir_name
from utils.group_covariates import (
    build_delta_ancova_design,
    canonical_covariate_slug,
    parse_covariates,
    write_fsl_vest_file,
)


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared helpers (mirrors group_mixed_design_stats.py)
# ---------------------------------------------------------------------------

def _read_subject_table(path: Path) -> pd.DataFrame:
    """Read only non-PHI scheduling/group columns (never loads 'Name')."""
    sep = "\t" if path.suffix.lower() == ".tsv" else ","
    import csv as _csv

    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        header = next(_csv.reader(fh, delimiter=sep), [])
    allowed = {"row_index", "subject", "subject_id", "participant_id", "session", "group"}
    usecols = [c for c in header if c.strip().lower() in allowed]
    if not usecols:
        raise ValueError(f"Subject table missing required columns: {path}")
    return pd.read_csv(path, sep=sep, usecols=usecols)


def _format_participant_id(value: Any) -> str:
    subject = str(value).strip()
    if subject.startswith("sub-"):
        return subject
    digits = "".join(ch for ch in subject if ch.isdigit())
    if digits:
        return f"sub-{int(digits):03d}"
    return subject


def _format_session_id(value: Any) -> str:
    session = str(value).strip()
    if session.startswith("ses-"):
        return session
    digits = "".join(ch for ch in session if ch.isdigit())
    if digits:
        return f"ses-{int(digits):02d}"
    return session


def _to_canonical_order(df: pd.DataFrame) -> pd.DataFrame:
    canonical = df.copy()
    if "subject_id" in canonical.columns and "participant_id" not in canonical.columns:
        canonical = canonical.rename(columns={"subject_id": "participant_id"})

    required_cols = {"row_index", "subject", "session", "group"}
    if required_cols.issubset(canonical.columns):
        canonical["subject"] = canonical["subject"].apply(_format_participant_id)
        canonical["session"] = canonical["session"].apply(_format_session_id)
        canonical["group"] = canonical["group"].astype(str).str.strip().str.lower()
        return canonical

    if not {"participant_id", "group"}.issubset(canonical.columns):
        raise ValueError(
            "Canonical order file must contain either row_index/subject/session/group "
            "or participant_id/group columns."
        )

    rows = []
    for participant_id, group in canonical[["participant_id", "group"]].dropna(subset=["participant_id"]).itertuples(index=False):
        subject = _format_participant_id(participant_id)
        normalized_group = str(group).strip().lower()
        for session in ("ses-01", "ses-02"):
            rows.append(
                {
                    "row_index": len(rows),
                    "subject": subject,
                    "session": session,
                    "group": normalized_group,
                }
            )

    return pd.DataFrame(rows, columns=["row_index", "subject", "session", "group"])


def _find_alff_reho_maps(bids_root: Path, pipeline: str, canonical_df: pd.DataFrame, stat: str):
    """Find ALFF/ReHo maps for all subjects/sessions in canonical_df.

    Returns list of (subject, session, group, path_or_None) tuples.
    """
    results = []
    for _, row in canonical_df.iterrows():
        subject = row.get("subject", row.get("participant_id", ""))
        session = row.get("session", "ses-01")
        group = row.get("group", "")
        func_dir = (
            bids_root / "derivatives" / "preprocessing" / "xcpd"
            / pipeline / subject / session / "func"
        )
        pattern = f"*_space-MNI152NLin6Asym_res-2_stat-{stat}_boldmap.nii.gz"
        files = list(func_dir.glob(pattern)) if func_dir.exists() else []
        results.append((subject, session, group, str(files[0]) if files else None))
    return results


class DeltaStatsRunner:
    """Orchestrator for delta (Post−Pre) group-level statistics workflow.

    Computes per-subject Post−Pre difference maps, then runs a two-sample
    t-test (walking vs control) via FSL randomise. This is mathematically
    equivalent to the Group×Time interaction from a full mixed ANOVA, but
    dramatically faster (operates on N subjects rather than 2N sessions).
    """

    def __init__(
        self,
        bids_root: str,
        seed: Optional[str] = None,
        stat_map: Optional[str] = None,
        pipeline: str = "fc",
        measure: str = "pearson",
        output_dir: Optional[str] = None,
        n_perm: int = 5000,
        mask_path: Optional[str] = None,
        canonical_order_csv: Optional[str] = None,
        correction: str = "TFCE",
        covariates: Optional[str] = None,
        participants_tsv: Optional[str] = None,
        rng_seed: int = 42,
    ):
        if seed is None and stat_map is None:
            raise ValueError("Exactly one of seed or stat_map must be provided")
        if seed is not None and stat_map is not None:
            raise ValueError("Provide either seed or stat_map, not both")

        self.bids_root = Path(bids_root)
        self.seed = seed
        self.stat_map = stat_map
        self.pipeline = pipeline
        self.measure = measure
        self.n_perm = n_perm
        self.mask_path = Path(mask_path) if mask_path else None
        _corr = correction.upper()
        self.correction = "GRF" if _corr == "CLUSTER" else _corr
        self.covariates: tuple[str, ...] = parse_covariates(covariates)
        self.cov_slug: str = canonical_covariate_slug(self.covariates)
        self.participants_tsv: Optional[Path] = (
            Path(participants_tsv) if participants_tsv else None
        )
        self.rng_seed = int(rng_seed)

        if canonical_order_csv:
            self.canonical_order_csv = Path(canonical_order_csv)
        else:
            participants_default = self.bids_root / "bids" / "participants.tsv"
            legacy_group_csv = self.bids_root / "group.csv"
            self.canonical_order_csv = (
                participants_default if participants_default.exists() or not legacy_group_csv.exists()
                else legacy_group_csv
            )

        model_dir_name = f"delta_{self.cov_slug}" if self.cov_slug else "delta"
        if output_dir:
            self.output_dir = Path(output_dir)
        elif seed is not None:
            seed_dir_name = cli_token_to_seed_dir_name(seed)
            self.output_dir = (
                self.bids_root
                / "derivatives" / "connectivity"
                / pipeline / "group" / "seed"
                / seed_dir_name / f"measure-{measure}" / model_dir_name
            )
        else:
            self.output_dir = (
                self.bids_root / "derivatives" / "connectivity"
                / pipeline / "group" / stat_map / model_dir_name
            )

        # State populated during run
        self.canonical_order: Optional[pd.DataFrame] = None
        # paired_subjects: list of (subject, group, ses01_path, ses02_path)
        self.paired_subjects: Optional[List[Tuple[str, str, str, str]]] = None
        self.delta_paths: Optional[Dict[str, str]] = None  # subject → delta path
        self.walking_subjects: Optional[List[str]] = None
        self.control_subjects: Optional[List[str]] = None
        self.merged_nifti_path: Optional[Path] = None
        self.ancova_design = None
        self.excluded_missing_covariates: List[Dict[str, Any]] = []
        self.excluded_fslmaths_failed: List[str] = []
        self.used_mask_path: Optional[str] = None
        self.used_mask_sha256: Optional[str] = None
        self.mask_policy_compliant: bool = False

    # -----------------------------------------------------------------------
    # Main entry point
    # -----------------------------------------------------------------------

    def run(self) -> bool:
        """Execute full delta statistics pipeline."""
        try:
            logger.info("=" * 70)
            logger.info("Starting delta (Post−Pre) group statistics pipeline")
            if self.seed:
                logger.info(f"  Seed: {self.seed}")
            else:
                logger.info(f"  Stat map: {self.stat_map}")
            logger.info(f"  Pipeline: {self.pipeline}")
            logger.info(f"  Measure: {self.measure}")
            logger.info(f"  N permutations: {self.n_perm}")
            logger.info(f"  Correction: {self.correction}")
            if self.covariates:
                logger.info(f"  Covariates (demeaned): {', '.join(self.covariates)}")
            logger.info(f"  Output dir: {self.output_dir}")
            logger.info("=" * 70)

            if not self._step_validate_inputs():
                return False
            if not self._step_load_canonical_order():
                return False
            if not self._step_collect_zmap_pairs():
                return False
            if not self._step_filter_covariates():
                return False
            if not self._step_compute_deltas():
                return False
            if not self._step_merge_4d_nifti():
                return False
            if not self._step_generate_design_files():
                return False
            if not self._step_run_randomise():
                return False
            if not self._step_generate_report():
                return False

            logger.info("=" * 70)
            logger.info("Pipeline completed successfully!")
            logger.info(f"Results saved to: {self.output_dir}")
            logger.info("=" * 70)
            return True

        except Exception as e:
            logger.exception(f"Pipeline failed with exception: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 1: Validate inputs
    # -----------------------------------------------------------------------

    def _step_validate_inputs(self) -> bool:
        """Step 1: Validate inputs."""
        logger.info("\n[Step 1] Validating inputs...")

        if not self.bids_root.exists():
            logger.error(f"BIDS root not found: {self.bids_root}")
            return False

        if self.seed is not None and ":" not in self.seed:
            logger.error(f"Seed must be in format 'atlas:seed_name', got: {self.seed}")
            return False

        if self.stat_map is not None and self.stat_map not in ("alff", "reho"):
            logger.error(f"stat_map must be 'alff' or 'reho', got: {self.stat_map}")
            return False

        valid_pipelines = ["fc", "fc_gsr", "ec"]
        if self.pipeline not in valid_pipelines:
            logger.error(f"Pipeline must be one of {valid_pipelines}, got: {self.pipeline}")
            return False

        if not self.canonical_order_csv.exists():
            logger.error(f"Canonical order CSV not found: {self.canonical_order_csv}")
            return False

        # Check FSL tools
        for tool in ("fslmaths", "fslmerge", "randomise"):
            result = subprocess.run(["which", tool], capture_output=True, timeout=5)
            if result.returncode != 0:
                logger.error(f"{tool} not found in PATH. Please ensure FSL is installed.")
                return False

        logger.info("✓ All inputs validated")
        return True

    # -----------------------------------------------------------------------
    # Step 2: Load canonical order, drop unpaired subjects
    # -----------------------------------------------------------------------

    def _step_load_canonical_order(self) -> bool:
        """Step 2: Load canonical subject order; drop unpaired subjects."""
        logger.info("\n[Step 2] Loading canonical subject order...")

        try:
            self.canonical_order = _to_canonical_order(_read_subject_table(self.canonical_order_csv))

            if len(self.canonical_order) == 0:
                logger.error("Canonical order is empty — no subjects found")
                return False

            # Drop unpaired subjects BEFORE any computation
            subject_session_counts = self.canonical_order.groupby("subject")["session"].count()
            unpaired = subject_session_counts[subject_session_counts != 2]
            if len(unpaired) > 0:
                logger.warning(
                    f"{len(unpaired)} subjects lack both sessions; dropping: {list(unpaired.index)}"
                )
                complete = subject_session_counts[subject_session_counts == 2].index
                self.canonical_order = self.canonical_order[
                    self.canonical_order["subject"].isin(complete)
                ].reset_index(drop=True)
                self.canonical_order["row_index"] = range(len(self.canonical_order))

            if len(self.canonical_order) == 0:
                logger.error("No paired subjects remain after dropping unpaired")
                return False

            n_subjects = self.canonical_order["subject"].nunique()
            control_count = (self.canonical_order["group"] == "control").sum() // 2
            walking_count = (self.canonical_order["group"] == "walking").sum() // 2
            logger.info(
                f"✓ Canonical order loaded: {n_subjects} subjects "
                f"({control_count} control, {walking_count} walking)"
            )
            return True

        except Exception as e:
            logger.error(f"Failed to load canonical order: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 3: Collect ses-01 and ses-02 map pairs
    # -----------------------------------------------------------------------

    def _step_collect_zmap_pairs(self) -> bool:
        """Step 3: Find ses-01 and ses-02 maps for each subject."""
        logger.info("\n[Step 3] Collecting z-map pairs (ses-01 and ses-02)...")

        try:
            seed_filter = self.seed.split(":")[1] if self.seed and ":" in self.seed else None

            # Build per-subject, per-session path lookup
            subject_session_map: Dict[Tuple[str, str], Optional[str]] = {}

            if self.seed is not None:
                # Use SubjectDataValidator to find seed FC z-maps
                validator = SubjectDataValidator(
                    bids_root=str(self.bids_root),
                    canonical_order_csv=str(self.canonical_order_csv),
                    pipeline=self.pipeline,
                    measure=self.measure,
                )
                for _, row in self.canonical_order.iterrows():
                    key = (row["subject"], row["session"])
                    path = validator._find_zmap_file(row["subject"], row["session"], seed_filter)
                    subject_session_map[key] = str(path) if path else None
            else:
                # ALFF / ReHo maps
                map_entries = _find_alff_reho_maps(
                    self.bids_root, self.pipeline, self.canonical_order, self.stat_map
                )
                for subj, sess, _grp, path in map_entries:
                    subject_session_map[(subj, sess)] = path

            # Build paired list: each subject needs both sessions
            paired = []
            missing = []
            for subject in sorted(self.canonical_order["subject"].unique()):
                grp = self.canonical_order.loc[
                    self.canonical_order["subject"] == subject, "group"
                ].iloc[0]
                path01 = subject_session_map.get((subject, "ses-01"))
                path02 = subject_session_map.get((subject, "ses-02"))
                if path01 and path02:
                    paired.append((subject, grp, path01, path02))
                else:
                    missing.append(
                        f"{subject}: ses-01={'found' if path01 else 'MISSING'}, "
                        f"ses-02={'found' if path02 else 'MISSING'}"
                    )

            if missing:
                logger.warning(f"Dropping {len(missing)} subjects with incomplete maps:")
                for m in missing:
                    logger.warning(f"  {m}")

            if len(paired) == 0:
                logger.error("No subjects with both ses-01 and ses-02 maps found")
                return False

            # Check minimum per group
            n_walking = sum(1 for _, g, _, _ in paired if g == "walking")
            n_control = sum(1 for _, g, _, _ in paired if g == "control")
            if n_walking < 2 or n_control < 2:
                logger.error(
                    f"Need ≥2 subjects per group; got {n_walking} walking, {n_control} control"
                )
                return False

            self.paired_subjects = paired
            logger.info(f"✓ {len(paired)} subjects with paired maps ({n_walking} walking, {n_control} control)")
            return True

        except Exception as e:
            logger.error(f"Failed to collect z-map pairs: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 3b: Filter subjects with missing covariates (when requested)
    # -----------------------------------------------------------------------

    def _step_filter_covariates(self) -> bool:
        """Validate covariates and drop incomplete subjects before computing deltas."""
        if not self.covariates:
            self.excluded_missing_covariates = []
            return True

        logger.info("\n[Step 3b] Validating covariates (%s)...", ", ".join(self.covariates))
        try:
            demo_path = self.participants_tsv
            if demo_path is None:
                cand_tsv = self.bids_root / "bids" / "participants.tsv"
                demo_path = cand_tsv if cand_tsv.exists() else self.canonical_order_csv
            design = build_delta_ancova_design(
                subjects=[s for s, _, _, _ in self.paired_subjects],
                groups=[g for _, g, _, _ in self.paired_subjects],
                covariates=self.covariates,
                bids_root=self.bids_root,
                pipeline=self.pipeline,
                participants_tsv=demo_path,
                two_group=True,
            )
            keep = set(design.subjects)
            self.paired_subjects = [row for row in self.paired_subjects if row[0] in keep]
            self.excluded_missing_covariates = list(design.excluded_missing_covariates)
            self.ancova_design = design
            if self.excluded_missing_covariates:
                logger.warning(
                    "Excluded %d subject(s) missing covariate(s): %s",
                    len(self.excluded_missing_covariates),
                    self.excluded_missing_covariates,
                )
            logger.info(
                "✓ Covariate filter complete: %d subjects (%d walking, %d control, residual df=%d)",
                len(design.subjects),
                design.n_walking,
                design.n_control,
                design.residual_df,
            )
            return True
        except Exception as e:
            logger.error(f"Covariate validation failed: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 4: Compute per-subject delta maps
    # -----------------------------------------------------------------------

    def _step_compute_deltas(self) -> bool:
        """Step 4: Compute delta = ses-02 − ses-01 per subject via fslmaths."""
        logger.info("\n[Step 4] Computing delta maps (ses-02 − ses-01)...")

        try:
            delta_dir = self.output_dir / "delta_maps"
            delta_dir.mkdir(parents=True, exist_ok=True)

            self.delta_paths = {}
            errors = []

            for subject, group, ses01_path, ses02_path in self.paired_subjects:
                out_path = delta_dir / f"{subject}_delta.nii.gz"
                cmd = [
                    "fslmaths",
                    ses02_path,
                    "-sub", ses01_path,
                    str(out_path),
                ]
                logger.debug(f"  {subject}: fslmaths {Path(ses02_path).name} -sub {Path(ses01_path).name}")
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                if result.returncode != 0:
                    errors.append(f"{subject}: fslmaths failed: {result.stderr[:200]}")
                    continue
                if not out_path.exists():
                    errors.append(f"{subject}: output not created: {out_path}")
                    continue
                self.delta_paths[subject] = str(out_path)

            if errors:
                self.excluded_fslmaths_failed = [err.split(":", 1)[0] for err in errors]
                for err in errors:
                    logger.error(f"  {err}")
                if len(self.delta_paths) == 0:
                    return False
                logger.warning(f"Proceeding with {len(self.delta_paths)} successful delta maps")

            logger.info(f"✓ {len(self.delta_paths)} delta maps computed → {delta_dir.name}/")
            return True

        except Exception as e:
            logger.error(f"Failed to compute delta maps: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 5: Merge delta maps into 4D NIfTI
    # -----------------------------------------------------------------------

    def _step_merge_4d_nifti(self) -> bool:
        """Step 5: Merge delta maps → 4D NIfTI (walking first, then control)."""
        logger.info("\n[Step 5] Merging delta maps into 4D NIfTI...")

        try:
            # Sort: walking subjects (alphabetical), then control subjects (alphabetical)
            walking_pairs = sorted(
                [(s, g, d) for s, g, _, _ in self.paired_subjects
                 for d in [self.delta_paths.get(s)] if d and g == "walking"],
                key=lambda x: x[0],
            )
            control_pairs = sorted(
                [(s, g, d) for s, g, _, _ in self.paired_subjects
                 for d in [self.delta_paths.get(s)] if d and g == "control"],
                key=lambda x: x[0],
            )

            self.walking_subjects = [s for s, _, _ in walking_pairs]
            self.control_subjects = [s for s, _, _ in control_pairs]

            ordered_paths = [d for _, _, d in walking_pairs] + [d for _, _, d in control_pairs]

            if not ordered_paths:
                logger.error("No delta maps to merge")
                return False

            self.output_dir.mkdir(parents=True, exist_ok=True)
            self.merged_nifti_path = self.output_dir / "delta_4d.nii.gz"

            cmd = ["fslmerge", "-t", str(self.merged_nifti_path)] + ordered_paths
            logger.debug(f"Merging {len(ordered_paths)} delta maps...")
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

            if result.returncode != 0:
                logger.error(f"fslmerge failed: {result.stderr}")
                return False

            if not self.merged_nifti_path.exists():
                logger.error(f"Merged NIfTI not created: {self.merged_nifti_path}")
                return False

            img = nib.load(str(self.merged_nifti_path))
            n1 = len(self.walking_subjects)
            n2 = len(self.control_subjects)
            logger.info(
                f"✓ Merged 4D delta NIfTI shape {img.shape} "
                f"({n1} walking + {n2} control = {n1+n2} subjects)"
            )
            return True

        except Exception as e:
            logger.error(f"Failed to merge 4D NIfTI: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 6: Generate FSL design files (two-sample t-test)
    # -----------------------------------------------------------------------

    def _step_generate_design_files(self) -> bool:
        """Step 6: Generate FSL design files for two-sample t-test or ANCOVA.

        Design: ``[Walking, Control]`` plus optional demeaned covariates
        (``age``, ``fd``, ``sex``).  Contrasts: ``[1, -1, 0...]`` (walking > control)
        and ``[-1, 1, 0...]`` (control > walking).  NO ``-D`` flag, NO F-test file,
        NO exchangeability blocks; FSL ``randomise`` performs Freedman–Lane nuisance
        permutation natively.
        """
        logger.info("\n[Step 6] Generating FSL design files...")

        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            mat_path = self.output_dir / "design.mat"
            con_path = self.output_dir / "design.con"

            if self.covariates:
                merged_subjects = list(self.walking_subjects) + list(self.control_subjects)
                merged_groups = (
                    ["walking"] * len(self.walking_subjects)
                    + ["control"] * len(self.control_subjects)
                )
                demo_path = self.participants_tsv
                if demo_path is None:
                    cand_tsv = self.bids_root / "bids" / "participants.tsv"
                    demo_path = cand_tsv if cand_tsv.exists() else self.canonical_order_csv
                design = build_delta_ancova_design(
                    subjects=merged_subjects,
                    groups=merged_groups,
                    covariates=self.covariates,
                    bids_root=self.bids_root,
                    pipeline=self.pipeline,
                    participants_tsv=demo_path,
                    two_group=True,
                )
                if design.subjects != merged_subjects:
                    raise RuntimeError(
                        "Merged subject order does not match ANCOVA design subject order"
                    )
                self.ancova_design = design
                write_fsl_vest_file(mat_path, design.design_matrix, "NumPoints")
                write_fsl_vest_file(con_path, design.contrast_matrix, "NumContrasts")
                cov_cols = ["subject_id", "group"] + [
                    c for c in design.covariate_table.columns if c not in {"subject_id", "group"}
                ]
                design.covariate_table[cov_cols].to_csv(
                    self.output_dir / "covariates.tsv", sep="\t", index=False, float_format="%.6f"
                )
                logger.info(
                    "✓ ANCOVA design files generated (%d rows × %d cols: %s; residual df=%d)",
                    design.design_matrix.shape[0],
                    design.design_matrix.shape[1],
                    ", ".join(design.design_columns),
                    design.residual_df,
                )
            else:
                n1 = len(self.walking_subjects)
                n2 = len(self.control_subjects)
                n_total = n1 + n2
                if n1 < 2 or n2 < 2:
                    raise ValueError(
                        f"Need at least 2 subjects per group after merging; got {n1} walking, {n2} control"
                    )
                if n_total - 2 < 3:
                    raise ValueError(
                        f"Insufficient residual degrees of freedom ({n_total - 2} = {n_total} - 2; min 3)"
                    )

                mat_lines = [
                    "/NumWaves 2",
                    f"/NumPoints {n_total}",
                    "/Matrix",
                ]
                for _ in range(n1):
                    mat_lines.append("1 0")
                for _ in range(n2):
                    mat_lines.append("0 1")
                mat_path.write_text("\n".join(mat_lines) + "\n")

                con_lines = [
                    "/NumWaves 2",
                    "/NumContrasts 2",
                    "/Matrix",
                    "1 -1",   # walking > control (walking increased more)
                    "-1 1",   # control > walking
                ]
                con_path.write_text("\n".join(con_lines) + "\n")
                logger.info(f"✓ Design files generated (two-sample t-test, {n1} vs {n2})")

            self.design_files = {"design.mat": mat_path, "design.con": con_path}
            return True

        except Exception as e:
            logger.error(f"Failed to generate design files: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 7: Run FSL randomise (NO -D flag)
    # -----------------------------------------------------------------------

    def _step_run_randomise(self) -> bool:
        """Step 7: Run FSL randomise WITHOUT -D flag."""
        logger.info("\n[Step 7] Running FSL randomise (no -D, two-sample t-test)...")

        try:
            randomise_dir = self.output_dir / "randomise_outputs"
            randomise_dir.mkdir(parents=True, exist_ok=True)

            if self.mask_path and self.mask_path.exists():
                mask = str(self.mask_path)
                self.mask_policy_compliant = Path(mask).name == "MNI152_T1_2mm_brain_mask_dil.nii.gz"
            else:
                mask = self._get_standard_mask()
                if not mask:
                    logger.error("Could not determine dilated MNI brain mask path (AGENTS.md §6)")
                    return False
                self.mask_policy_compliant = Path(mask).name == "MNI152_T1_2mm_brain_mask_dil.nii.gz"

            import hashlib as _hashlib

            self.used_mask_path = mask
            self.used_mask_sha256 = _hashlib.sha256(Path(mask).read_bytes()).hexdigest()

            logger.debug(f"Using mask: {mask}")

            cmd = [
                "randomise",
                "-i", str(self.merged_nifti_path),
                "-o", str(randomise_dir / "delta"),
                "-d", str(self.design_files["design.mat"]),
                "-t", str(self.design_files["design.con"]),
                "-m", mask,
                "-n", str(self.n_perm),
                f"--seed={self.rng_seed}",
                # NO -D flag — the [1,0/0,1] design is already correct
                # NO -e (no exchangeability blocks)
                # NO -f (no F-test)
            ]

            if self.correction == "TFCE":
                cmd.append("-T")
            elif self.correction == "GRF":
                cmd.extend(["-c", "2.3"])

            logger.debug(f"Command: {' '.join(cmd)}")

            logs_dir = self.output_dir / "randomise_logs"
            logs_dir.mkdir(parents=True, exist_ok=True)

            stdout_log = logs_dir / "randomise_stdout.log"
            stderr_log = logs_dir / "randomise_stderr.log"

            with open(stdout_log, "w") as so, open(stderr_log, "w") as se:
                result = subprocess.run(cmd, stdout=so, stderr=se)

            if result.returncode != 0:
                logger.error(f"randomise failed with exit code {result.returncode}")
                try:
                    logger.error(f"stderr: {stderr_log.read_text()[:500]}")
                except Exception:
                    pass
                return False

            logger.debug(f"Logs saved to: {logs_dir}")
            logger.info(f"✓ randomise completed ({self.n_perm} permutations)")

            if self.correction == "FDR":
                self._step_apply_fdr(randomise_dir, mask)

            return True

        except Exception as e:
            logger.error(f"Failed to run randomise: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 8: Generate metadata report
    # -----------------------------------------------------------------------

    def _step_generate_report(self) -> bool:
        """Step 8: Generate metadata.json with subject_order."""
        logger.info("\n[Step 8] Generating metadata report...")

        try:
            n_walking = len(self.walking_subjects)
            n_control = len(self.control_subjects)
            n_total = n_walking + n_control
            design_cols = (
                list(self.ancova_design.design_columns)
                if self.ancova_design is not None
                else ["Walking", "Control"]
            )
            residual_df = (
                int(self.ancova_design.residual_df)
                if self.ancova_design is not None
                else n_total - 2
            )

            fsl_ver = None
            try:
                fsl_dir = os.environ.get("FSLDIR", "")
                if fsl_dir and (Path(fsl_dir) / "etc" / "fslversion").is_file():
                    fsl_ver = (Path(fsl_dir) / "etc" / "fslversion").read_text(encoding="utf-8").strip()
            except Exception:
                pass

            metadata = {
                "source": "delta_ancova" if self.covariates else "delta",
                "model_dir": self.output_dir.name,
                "pipeline": self.pipeline,
                "measure": self.measure,
                "correction": self.correction,
                "n_permutations": self.n_perm,
                "rng_seed": self.rng_seed,
                "mask_path": self.used_mask_path,
                "mask_sha256": self.used_mask_sha256,
                "mask_policy_compliant": self.mask_policy_compliant,
                "fsl_version": fsl_ver,
                "n_walking": n_walking,
                "n_control": n_control,
                "covariates": list(self.covariates),
                "design_columns": design_cols,
                "residual_df": residual_df,
                "excluded_missing_covariates": list(self.excluded_missing_covariates),
                "excluded_fslmaths_failed": list(self.excluded_fslmaths_failed),
                "permutation_method": (
                    "FSL randomise (Freedman-Lane nuisance permutation)"
                    if self.covariates
                    else "FSL randomise (two-sample permutation)"
                ),
                "contrasts": {
                    "tstat1": "Walking > Control (Post-Pre)",
                    "tstat2": "Control > Walking (Post-Pre)",
                },
                "subject_order": {
                    "walking": [f"{s} ses-01→ses-02" for s in self.walking_subjects],
                    "control": [f"{s} ses-01→ses-02" for s in self.control_subjects],
                },
                "note": (
                    "Tests Group×Time interaction (Post−Pre change: Walking vs Control) "
                    + (
                        f"adjusted for demeaned {', '.join(self.covariates)}. "
                        if self.covariates
                        else "(unadjusted). "
                    )
                    + "Two one-sided contrasts (tstat1/tstat2) are each corrected within-map at alpha=0.05 (two-sided FWER ≈ 0.10 unless corrp > 0.975). "
                    + "Associative, non-causal resting-state FC contrast."
                ),
            }

            if self.seed is not None:
                metadata["seed"] = self.seed
            else:
                metadata["stat_map"] = self.stat_map

            # Parse randomise outputs for statistics
            randomise_dir = self.output_dir / "randomise_outputs"
            metadata["statistics"] = self._parse_randomise_outputs(randomise_dir)

            metadata_path = self.output_dir / "metadata.json"
            with open(metadata_path, "w") as f:
                json.dump(metadata, f, indent=2)

            logger.debug(f"Metadata saved: {metadata_path}")
            logger.info(f"✓ Report generated: {metadata_path.name}")
            return True

        except Exception as e:
            logger.error(f"Failed to generate report: {e}")
            return False

    # -----------------------------------------------------------------------
    # Step 9 (optional): FDR correction
    # -----------------------------------------------------------------------

    def _step_apply_fdr(self, randomise_dir: Path, mask_path: str) -> None:
        """Apply Benjamini-Hochberg FDR to randomise vox_p maps."""
        from scipy.stats import rankdata  # noqa: PLC0415

        try:
            mask_img = nib.load(mask_path)
            mask_data = mask_img.get_fdata().astype(bool)
        except Exception as exc:
            logger.warning(f"Could not load mask for FDR; skipping: {exc}")
            return

        vox_p_files = sorted(randomise_dir.glob("delta_vox_p_tstat*.nii.gz"))
        if not vox_p_files:
            logger.warning("No delta_vox_p_tstat*.nii.gz found for FDR correction.")
            return

        for vox_p_path in vox_p_files:
            try:
                img = nib.load(str(vox_p_path))
                data = img.get_fdata()  # values = 1-p

                p_vals = 1.0 - data
                in_mask = mask_data & np.isfinite(p_vals)
                if self.merged_nifti_path and self.merged_nifti_path.is_file():
                    d4 = np.asarray(nib.load(str(self.merged_nifti_path)).dataobj)
                    in_mask &= np.var(d4, axis=3) > 0
                flat_p = p_vals[in_mask]

                n = len(flat_p)
                order = np.argsort(flat_p)
                ranks = rankdata(flat_p, method="ordinal")
                q_vals = np.minimum(1.0, flat_p * n / ranks)
                q_vals[order] = np.minimum.accumulate(q_vals[order[::-1]])[::-1]

                corrp = np.zeros_like(data)
                corrp[in_mask] = np.clip(1.0 - q_vals, 0.0, 1.0)

                out_name = vox_p_path.name.replace("_vox_p_tstat", "_fdr_corrp_tstat")
                out_path = randomise_dir / out_name
                nib.save(nib.Nifti1Image(corrp, img.affine, img.header), str(out_path))
                sig = (corrp > 0.95).sum()
                logger.info(f"FDR: {out_name} — {sig} voxels q<0.05")
            except Exception as exc:
                logger.warning(f"FDR correction failed for {vox_p_path.name}: {exc}")

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def _parse_randomise_outputs(self, randomise_dir: Path) -> Dict[str, Any]:
        """Parse randomise outputs for statistics."""
        stats: Dict[str, Any] = {"corrp_files": []}

        corrp_patterns = [
            "delta_tfce_corrp_*.nii.gz",
            "delta_clustere_corrp_*.nii.gz",
            "delta_fdr_corrp_*.nii.gz",
        ]
        try:
            for pattern in corrp_patterns:
                for fpath in sorted(randomise_dir.glob(pattern)):
                    try:
                        img = nib.load(str(fpath))
                        data = img.get_fdata()
                        voxels_sig = int((data > 0.95).sum())
                        stats["corrp_files"].append({
                            "filename": fpath.name,
                            "correction": (
                                "TFCE" if "tfce" in fpath.name
                                else "GRF" if "clustere" in fpath.name
                                else "FDR"
                            ),
                            "voxels_significant": voxels_sig,
                            "data_range": [float(np.min(data)), float(np.max(data))],
                        })
                    except Exception as e:
                        logger.debug(f"Failed to parse {fpath.name}: {e}")
        except Exception as e:
            logger.debug(f"Error parsing outputs: {e}")

        return stats

    def _get_standard_mask(self) -> Optional[str]:
        """Get standard space mask path.

        Priority per AGENTS.md §6: dilated MNI mask required for voxelwise analyses.
        Fails closed (returns None) rather than silently falling back to a non-dilated mask.
        """
        dil_mask = self.bids_root / "atlases" / "MNI152_T1_2mm_brain_mask_dil.nii.gz"
        if dil_mask.exists():
            logger.info(f"Using project dilated MNI mask: {dil_mask}")
            return str(dil_mask)
        logger.error(f"Required dilated MNI mask missing: {dil_mask}")
        return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def setup_logging(debug: bool = False) -> None:
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Delta (Post−Pre) group-level statistics pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--bids-root", required=True, help="Project root directory")
    parser.add_argument(
        "--seed", default=None,
        help="Seed CLI token (e.g., 'atlas-4S256Parcels:LH_Cont_PFCl_3') for seed FC",
    )
    parser.add_argument(
        "--stat-map", default=None, choices=["alff", "reho"],
        help="Stat map type for ALFF/ReHo analysis (alternative to --seed)",
    )
    parser.add_argument("--pipeline", default="fc", help="XCP-D pipeline (default: fc)")
    parser.add_argument("--measure", default="pearson", help="Connectivity measure (default: pearson)")
    parser.add_argument("--n-perms", type=int, default=5000, help="Number of permutations (default: 5000)")
    parser.add_argument(
        "--correction", default="TFCE", choices=["TFCE", "GRF", "FDR"],
        help="Correction method (default: TFCE)",
    )
    parser.add_argument("--mask", default=None, help="Brain mask path (optional)")
    parser.add_argument("--canonical-csv", default=None, help="Canonical subject order CSV/TSV (optional)")
    parser.add_argument(
        "--covariates",
        default="",
        help="Comma-separated optional demeaned ANCOVA covariates (subset of: fd,age,sex)",
    )
    parser.add_argument(
        "--participants-tsv",
        default=None,
        help="Optional participants TSV/CSV with Age/Gender columns for covariate adjustment",
    )
    parser.add_argument("--output-dir", default=None, help="Output directory (optional)")
    parser.add_argument("--rng-seed", type=int, default=42, help="Random seed passed to FSL randomise (default: 42)")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")

    args = parser.parse_args()
    setup_logging(args.debug)

    if args.seed is None and args.stat_map is None:
        parser.error("Provide either --seed or --stat-map")
    if args.seed is not None and args.stat_map is not None:
        parser.error("Provide either --seed or --stat-map, not both")

    runner = DeltaStatsRunner(
        bids_root=args.bids_root,
        seed=args.seed,
        stat_map=args.stat_map,
        pipeline=args.pipeline,
        measure=args.measure,
        n_perm=args.n_perms,
        mask_path=args.mask,
        canonical_order_csv=args.canonical_csv,
        output_dir=args.output_dir,
        correction=args.correction,
        covariates=args.covariates,
        participants_tsv=args.participants_tsv,
        rng_seed=args.rng_seed,
    )

    success = runner.run()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
