"""Fixtures for DICOM ingest tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.projects import get_project  # noqa: E402


# ---------------------------------------------------------------------------
# Opt-in real-data gate
# ---------------------------------------------------------------------------
# No test in this package may default to a real study path, a real subject ID,
# or a developer home directory. Real-data integration tests are strictly
# opt-in: they skip unless the operator points them at a data root explicitly.
#
#   NEUCONN_TEST_REAL_DATA_ROOT       project root that contains bids/ and dicom/
#   NEUCONN_TEST_REAL_SAMPLE_SUBJECT  BIDS label of the sample subject, e.g. "sub-XXX"
#   NEUCONN_TEST_REAL_SAMPLE_SESSION  session label of the sample session (default "ses-01")
#   NEUCONN_TEST_REAL_SAMPLE_DICOM_DIR  DICOM session directory, relative to the root
#   NEUCONN_TEST_FSL_DIR              FSL installation used by real-data comparisons
#   NEUCONN_TEST_ELASTIX_PYTHON       ITK-Elastix interpreter used by real-data comparisons
REAL_DATA_ROOT_ENV = "NEUCONN_TEST_REAL_DATA_ROOT"
REAL_SAMPLE_SUBJECT_ENV = "NEUCONN_TEST_REAL_SAMPLE_SUBJECT"
REAL_SAMPLE_SESSION_ENV = "NEUCONN_TEST_REAL_SAMPLE_SESSION"
REAL_SAMPLE_DICOM_DIR_ENV = "NEUCONN_TEST_REAL_SAMPLE_DICOM_DIR"
REAL_OTHER_SUBJECT_ENV = "NEUCONN_TEST_REAL_OTHER_SUBJECT"
REAL_OTHER_SESSION_ENV = "NEUCONN_TEST_REAL_OTHER_SESSION"
REAL_FSL_DIR_ENV = "NEUCONN_TEST_FSL_DIR"
REAL_ELASTIX_PYTHON_ENV = "NEUCONN_TEST_ELASTIX_PYTHON"


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def require_real_data_root() -> Path:
    """Return the opt-in real-data root, or skip when real data is disabled."""

    value = _env(REAL_DATA_ROOT_ENV)
    if not value:
        pytest.skip(
            "real-data integration tests are opt-in; set "
            f"{REAL_DATA_ROOT_ENV} to enable them"
        )
    root = Path(value).expanduser()
    if not root.is_dir():
        pytest.skip(f"{REAL_DATA_ROOT_ENV} does not point at a directory: {root}")
    return root


def require_real_sample() -> tuple[Path, str, str, Path]:
    """Return ``(root, subject, session, dicom_dir)`` for the opt-in sample."""

    root = require_real_data_root()
    subject = _env(REAL_SAMPLE_SUBJECT_ENV)
    if not subject:
        pytest.skip(
            "real-data sample subject is not configured; set "
            f"{REAL_SAMPLE_SUBJECT_ENV}"
        )
    session = _env(REAL_SAMPLE_SESSION_ENV) or "ses-01"
    relative = _env(REAL_SAMPLE_DICOM_DIR_ENV)
    if not relative:
        pytest.skip(
            "real-data sample DICOM directory is not configured; set "
            f"{REAL_SAMPLE_DICOM_DIR_ENV}"
        )
    return root, subject, session, root / relative


def require_real_t1_pair() -> tuple[Path, str, str, str, str]:
    """Return ``(bids_root, same_subject, first_session, second_session, other_subject)``.

    Opt-in only. Every label comes from the environment so that no real study
    identifier is committed to this file.
    """

    root = require_real_data_root()
    same_subject = _env(REAL_SAMPLE_SUBJECT_ENV)
    other_subject = _env(REAL_OTHER_SUBJECT_ENV)
    if not same_subject or not other_subject:
        pytest.skip(
            "real-data T1 pair is not configured; set "
            f"{REAL_SAMPLE_SUBJECT_ENV} and {REAL_OTHER_SUBJECT_ENV}"
        )
    first_session = _env(REAL_SAMPLE_SESSION_ENV) or "ses-01"
    second_session = _env(REAL_OTHER_SESSION_ENV) or "ses-02"
    return root / "bids", same_subject, first_session, second_session, other_subject


def require_real_fsl_dir() -> str:
    value = _env(REAL_FSL_DIR_ENV)
    if not value:
        pytest.skip(f"real-data FSL root is not configured; set {REAL_FSL_DIR_ENV}")
    return value


def require_real_elastix_python() -> str:
    value = _env(REAL_ELASTIX_PYTHON_ENV)
    if not value:
        pytest.skip(
            f"real-data ITK-Elastix interpreter is not configured; set {REAL_ELASTIX_PYTHON_ENV}"
        )
    return value


@pytest.fixture
def temp_project(tmp_path, monkeypatch):
    """Create an isolated project, config, and registry."""

    root = tmp_path / "project"
    (root / "bids").mkdir(parents=True)
    (root / "dicom").mkdir()
    (root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-902\nsub-903\nsub-933\nsub-961\nsub-962\n",
        encoding="utf-8",
    )
    config = tmp_path / "test_config.yaml"
    config.write_text(
        f"""project_root: "{root}"
project:
  name: "Ingest Test"
paths:
  bids_dir: "{root}/bids"
  derivatives_dir: "{root}/derivatives"
  qc_dir: "{root}/derivatives/qc"
  excluded_dir: "{root}/bids_excluded"
  atlases_dir: "{REPO_ROOT}/atlases"
  atlas_resources_dir: "{REPO_ROOT}/neuconn_app/resources"
  roi_config_path: "{REPO_ROOT}/neuconn_app/roi_config.json"
  atlas_label_file: "{REPO_ROOT}/neuconn_app/resources/Schaefer2018_200Parcels_7Networks_order_Tian_Subcortex_S2_label.txt"
external_tools:
  dcm2niix: "{root}/tools/fsl/bin/dcm2niix"
  fsl_dir: "{root}/tools/fsl"
ingest:
  t1_identity:
    pass_threshold: 1.12
    warn_threshold: 1.08
    timeout_seconds: 300
    bins: 64
    mask_percentile: 50
    downsample_mm: 2.0
""",
        encoding="utf-8",
    )
    registry = tmp_path / "projects.yaml"
    registry.write_text(
        f"""projects:
  longevity:
    label: "Ingest Test"
    root: "{root}"
    config: "{config}"
    bids_dir: "{root}/bids"
    dicom_dir: "{root}/dicom"
    ingest_dir: "{root}/.neuconn/ingest"
    archive_dir: "{root}/.neuconn/dicom_archive"
    rules: "{REPO_ROOT}/neuconn_app/config/ingest_rules_longevity.yaml"
    roles: ["admin", "ra_longevity"]
    expected_sessions: ["ses-01", "ses-02"]
auth:
  users_file: "{root}/.neuconn/auth/users.yaml"
  session_hours: 8
  max_failed_attempts: 5
  lockout_minutes: 15
  min_password_length: 10
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(registry))
    project = get_project("longevity")
    project.ensure_layout()
    return project


@pytest.fixture
def sample_dicom_ses01():
    """Opt-in real DICOM session; skipped unless the real-data env vars are set."""

    _root, _subject, _session, path = require_real_sample()
    if not path.exists():
        pytest.skip("sample DICOM data is not available under the opt-in root")
    return path


@pytest.fixture
def fake_nifti(tmp_path):
    path = tmp_path / "fake.nii.gz"
    data = np.arange(4 * 5 * 6, dtype=np.float32).reshape(4, 5, 6)
    nib.save(nib.Nifti1Image(data, np.eye(4)), str(path))
    return path
