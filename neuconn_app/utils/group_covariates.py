"""Re-export shared privacy-safe covariate utilities for ``neuconn_app``."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parents[2] / "script"
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from group_covariate_utils import (  # noqa: E402,F401
    COVARIATE_LABELS,
    SUPPORTED_COVARIATES,
    AncovaDesign,
    build_delta_ancova_design,
    canonical_covariate_slug,
    compute_subject_mean_fd,
    format_subject_id,
    load_participants_covariates,
    parse_covariates,
    write_fsl_vest_file,
)

__all__ = [
    "COVARIATE_LABELS",
    "SUPPORTED_COVARIATES",
    "AncovaDesign",
    "build_delta_ancova_design",
    "canonical_covariate_slug",
    "compute_subject_mean_fd",
    "format_subject_id",
    "load_participants_covariates",
    "parse_covariates",
    "write_fsl_vest_file",
]
