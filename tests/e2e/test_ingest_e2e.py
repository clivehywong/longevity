"""End-to-end DICOM ingest test through the Streamlit UI.

This test starts its own app server with an isolated project root and auth DB.
It never touches the real longevity BIDS dataset.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))

from utils.auth import create_user  # noqa: E402
from utils.projects import auth_settings  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base_url: str, timeout: int = 45) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/_stcore/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("Streamlit did not become healthy")


def _make_fake_tools(tmp_path: Path) -> Path:
    """Create deterministic fake external tools under the synthetic root.

    The active lane must never reference a real converter/registration binary or
    a real user path.  These stubs give the project config synthetic tool
    locations.  Tests that genuinely require a real converter or registration
    engine are quarantined (see ``QUARANTINED_TESTS`` in tests/e2e/conftest.py).
    """
    tools = tmp_path / "tools"
    (tools / "bin").mkdir(parents=True, exist_ok=True)
    (tools / "fsl").mkdir(parents=True, exist_ok=True)
    fake = tools / "bin" / "dcm2niix"
    fake.write_text(
        "#!/bin/sh\n"
        "# Deterministic fake dcm2niix for the synthetic E2E lane.\n"
        "echo 'fake dcm2niix: not a real converter' >&2\n"
        "exit 97\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return tools


def _make_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "bids").mkdir(parents=True)
    (root / "dicom").mkdir()
    (root / "bids" / "participants.tsv").write_text(
        "participant_id\nsub-900\n", encoding="utf-8"
    )
    tools = _make_fake_tools(tmp_path)
    config = tmp_path / "test_config.yaml"
    config.write_text(
        f"""project_root: "{root}"
project:
  name: "Ingest E2E"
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
  dcm2niix: "{tools}/bin/dcm2niix"
  fsl_dir: "{tools}/fsl"
  deepbet_cli: "{os.environ.get('DEEPBET_CLI', '')}"
  elastix_python: "{os.environ.get('ELASTIX_PYTHON', '')}"
ingest:
  t1_identity:
    registration_engine: "{os.environ.get('NEUCONN_REGISTRATION_ENGINE', 'flirt')}"
    pass_threshold: 1.12
    warn_threshold: 1.08
    timeout_seconds: 300
    bins: 64
    mask_percentile: 50
    downsample_mm: "{os.environ.get('NEUCONN_DOWNSAMPLE_MM', '2.0')}"
""",
        encoding="utf-8",
    )
    registry = tmp_path / "projects.yaml"
    isolated_rules = tmp_path / "ingest_rules_longevity.yaml"
    isolated_rules.write_text(
        (REPO_ROOT / "neuconn_app/config/ingest_rules_longevity.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    registry.write_text(
        f"""projects:
  longevity:
    label: "Ingest E2E"
    root: "{root}"
    config: "{config}"
    bids_dir: "{root}/bids"
    dicom_dir: "{root}/dicom"
    ingest_dir: "{root}/.neuconn/ingest"
    archive_dir: "{root}/.neuconn/dicom_archive"
    rules: "{isolated_rules}"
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
    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    os.environ["NEUCONN_ACTIVE_PROJECT"] = "longevity"
    auth = auth_settings()
    create_user(auth, "ra1", "test-password-123", role="ra", projects=["longevity"])
    create_user(auth, "admin", "admin-password-123", role="admin", projects=["longevity"])
    return root


def _make_zip(tmp_path: Path) -> Path:
    """Build a deterministic, fully synthetic DICOM session archive.

    This never reads real DICOM.  The archive is generated with pydicom and
    carries only synthetic identifiers and no birth date.
    """
    import io

    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian

    series = [
        (1006, "t1_mprage_sag_p4_0.9iso"),
        (1014, "t2_space_sag_iso_p4_2X2"),
        (1019, "DistortionMap_AP"),
        (1020, "DistortionMap_PA"),
    ]
    archive = tmp_path / "session.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for number, description in series:
            meta = FileMetaDataset()
            meta.TransferSyntaxUID = ExplicitVRLittleEndian
            ds = FileDataset("synthetic", {}, file_meta=meta, preamble=b"\0" * 128)
            ds.PatientID = "SYNTH001"
            ds.PatientName = "SYNTHETIC^PATIENT^A"
            ds.PatientBirthDate = ""
            ds.StudyInstanceUID = f"1.2.826.0.1.3680043.8.498.{number}"
            ds.SeriesInstanceUID = ds.StudyInstanceUID + ".1"
            ds.SOPInstanceUID = ds.SeriesInstanceUID + ".1"
            ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
            ds.Modality = "MR"
            ds.SeriesNumber = number
            ds.SeriesDescription = description
            ds.InstanceNumber = 1
            ds.StudyDate = "20200101"
            ds.StudyTime = "000000.0"
            ds.AcquisitionDateTime = "20200101000000.000000"
            buffer = io.BytesIO()
            ds.save_as(buffer, enforce_file_format=True)
            zf.writestr(
                str(Path("ses-01") / f"{number}-{description}" / "one.dcm"),
                buffer.getvalue(),
            )
    return archive


@pytest.fixture
def ingest_server(tmp_path, monkeypatch):
    old_registry = os.environ.get("NEUCONN_PROJECTS_CONFIG")
    old_active = os.environ.get("NEUCONN_ACTIVE_PROJECT")
    root = _make_project(tmp_path)
    archive = _make_zip(tmp_path)
    with _start_isolated_app(tmp_path) as base_url:
        try:
            yield base_url, root, archive
        finally:
            _restore_env(old_registry, old_active)


def test_ingest_e2e(page: Page, ingest_server):
    base_url, root, archive = ingest_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(800)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Participants").click()
    page.get_by_role("tab", name="CSV / TSV import").click()
    page.locator('input[type="file"]').set_input_files(
        {
            "name": "participants.csv",
            "mimeType": "text/csv",
            "buffer": b"participant_id,group\n033,Walking\n",
        }
    )
    page.get_by_text("Import preview", exact=False).wait_for(timeout=20_000)
    page.get_by_text(
        "I reviewed every added participant and changed field", exact=False
    ).click()
    page.get_by_role("button", name="Apply participant update").click()
    page.get_by_text("Added 1 and updated 0", exact=False).wait_for(timeout=20_000)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Upload DICOM").click()
    page.wait_for_timeout(800)

    assert page.get_by_role("button", name="New subject", exact=True).count() == 0
    assert page.get_by_role("textbox", name="New session ID", exact=True).count() == 0
    page.get_by_role("button", name="ses-01 🔳", exact=True).last.click()
    page.get_by_text("Registered participant: sub-901", exact=False).wait_for(
        timeout=10_000
    )
    page.locator('input[type="file"]').set_input_files(str(archive))
    page.get_by_text("Selected", exact=False).first.wait_for(timeout=30_000)
    start_button = page.get_by_role("button", name="Start ingest")
    expect(start_button).to_be_enabled(timeout=15_000)
    start_button.click()

    # The worker runs in a subprocess; the status fragment refreshes.
    page.get_by_text("Conversion and mapping are ready for review.", exact=False).wait_for(
        timeout=180_000
    )
    page.get_by_role("button", name="Open Review & Commit").click()
    page.wait_for_timeout(1000)

    page.get_by_role("button", name="Commit to BIDS").wait_for(timeout=30_000)
    page.get_by_text("Coronal · Sagittal · Axial", exact=False).wait_for(
        timeout=10_000, state="attached"
    )
    preview_image = page.locator("img").last
    preview_image.wait_for(timeout=10_000)
    page.wait_for_function(
        "() => { const img = document.images[document.images.length - 1]; "
        "return img && img.complete && img.naturalWidth > 0; }"
    )
    first_preview_src = preview_image.get_attribute("src")
    preview_selector = page.locator(
        'div[data-testid="stSelectbox"]'
    ).filter(has_text="Series to preview").first
    preview_selector.click()
    page.get_by_role("option", name="14 —", exact=False).click()
    expect(preview_image).not_to_have_attribute("src", first_preview_src)
    page.wait_for_function(
        "() => { const img = document.images[document.images.length - 1]; "
        "return img && img.complete && img.naturalWidth > 0; }"
    )
    # Mark the T2w series bad (import + flag Fail) before committing.
    t2_expander = page.locator('[data-testid="stExpander"]').filter(has_text="Series 14")
    if t2_expander.count():
        t2_expander.first.locator("summary").click()
        page.wait_for_timeout(300)
        action_box = t2_expander.first.locator('[data-testid="stSelectbox"]').first
        action_box.click()
        page.get_by_role("option", name="⚠️ Import + flag Fail").click()
        page.wait_for_timeout(300)
        t2_expander.first.get_by_role("textbox", name="Reason / notes").fill("e2e bad image")
        page.get_by_role("button", name="💾 Save mapping decisions").click()
        page.wait_for_timeout(1000)

    commit_button = page.get_by_role("button", name="Commit to BIDS")
    expect(commit_button).to_be_enabled(timeout=10_000)
    commit_button.click()
    page.get_by_text("files for sub-901", exact=False).first.wait_for(timeout=60_000)

    bids = root / "bids"
    assert (bids / "sub-901/ses-01/anat/sub-901_ses-01_run-01_T1w.nii.gz").exists()
    assert (bids / "sub-901/ses-01/fmap/sub-901_ses-01_dir-AP_epi.nii.gz").exists()
    assert "sub-901" in (bids / "participants.tsv").read_text()
    qc = root / "derivatives" / "qc" / "qc_status.json"
    assert qc.exists()
    assert "Fail" in qc.read_text()


def _make_mixed_identity_job(project):
    """Create a pending job with one local T1w and one foreign DWI series."""

    import nibabel as nib
    import numpy as np
    import pydicom
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian
    from utils.ingest_jobs import create_job, update_job

    job = create_job(project, "sub-900", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    entries = []
    for index, (number, identity, patient_id, name, suffix) in enumerate(
        [
            # The local T1w's PatientID digits match the target subject
            # number, which is what anchors the identity case.
            (6, "identity-main", "SYNTH900", "SYNTHETIC^PATIENT^A", "T1w"),
            (45, "identity-other", "SYNTH902", "SYNTHETIC^PATIENT^B", "dwi"),
        ],
        1,
    ):
        nifti = job / "nifti" / f"series-{index:03d}" / "image.nii.gz"
        nifti.parent.mkdir(parents=True, exist_ok=True)
        nib.save(
            nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)),
            str(nifti),
        )
        sidecar = nifti.with_suffix("").with_suffix(".json")
        sidecar.write_text("{}", encoding="utf-8")
        dicom_dir = job / "dicoms" / f"series-{index:03d}"
        dicom_dir.mkdir(parents=True, exist_ok=True)
        meta = FileMetaDataset()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds = FileDataset("test", {}, file_meta=meta, preamble=b"\0" * 128)
        ds.PatientID = patient_id
        ds.PatientName = name
        ds.PatientBirthDate = ""
        ds.StudyInstanceUID = f"1.2.826.0.1.3680043.8.498.{index}"
        ds.SeriesInstanceUID = ds.StudyInstanceUID + f".{number}"
        ds.SOPInstanceUID = ds.SeriesInstanceUID + ".1"
        ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
        ds.Modality = "MR"
        ds.SeriesNumber = number
        ds.SeriesDescription = "t1_mprage" if index == 1 else "ep2d_diff_acc6_1sh"
        ds.InstanceNumber = 1
        ds.StudyDate = "20250828"
        ds.StudyTime = "143954.8"
        ds.AcquisitionDateTime = (
            "20250828151707.000000" if index == 1 else "20250828151739.000000"
        )
        ds.save_as(str(dicom_dir / "one.dcm"), enforce_file_format=True)
        entries.append(
            {
                "series_uid": f"series-{index}",
                "series_number": number,
                "description": "t1_mprage" if index == 1 else "ep2d_diff_acc6_1sh",
                "dicom_count": 1,
                "identity_hash": identity,
                "patient_name": name,
                "primary_output": {"nifti": str(nifti), "json": str(sidecar)},
                "mapping": {
                    "action": "include",
                    "label": suffix,
                    "suffix": suffix,
                    "target_path": (
                        "sub-900/ses-01/anat/sub-900_ses-01_run-01_T1w"
                        if index == 1
                        else "sub-900/ses-01/dwi/sub-900_ses-01_run-01_dwi"
                    ),
                },
            }
        )
    (job / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}}, "series": entries}),
        encoding="utf-8",
    )
    (job / "data_checks.json").write_text(
        json.dumps(
            {
                "status": "fail",
                "patient_identity_count": 2,
                "subject_id_match": False,
                "study_uid_count": 2,
            }
        ),
        encoding="utf-8",
    )
    (job / "t1_identity.json").write_text(
        json.dumps({"status": "not_applicable", "pairs": []}), encoding="utf-8"
    )
    return job


def _start_isolated_app(tmp_path):
    """Start the isolated app on the shared safe lane.

    Uses ``tests/e2e/conftest.py`` helpers so the server gets a controlled
    HOME/XDG base, captured sanitized logs and process-group cleanup.
    """
    from tests.e2e import conftest as cf

    env_overrides = {
        "NEUCONN_PROJECTS_CONFIG": str(tmp_path / "projects.yaml"),
        "NEUCONN_ACTIVE_PROJECT": "longevity",
    }
    manager = cf.synthetic_streamlit_server(
        REPO_ROOT / "neuconn_app" / "app.py",
        tmp_path,
        log_name="ingest_app",
        env_overrides=env_overrides,
        cwd=REPO_ROOT,
    )
    return manager


def _start_isolated_uploader(tmp_path):
    """Start the standalone uploader on the shared safe lane."""
    from tests.e2e import conftest as cf

    port = cf.allocate_port()
    env_overrides = {
        "NEUCONN_PROJECTS_CONFIG": str(tmp_path / "projects.yaml"),
        "NEUCONN_ACTIVE_PROJECT": "longevity",
        # The standalone module uses relative package imports plus absolute
        # utils imports; its isolated process still needs the app directory.
        "PYTHONPATH": str(REPO_ROOT / "neuconn_app"),
    }
    manager = cf.synthetic_process_server(
        [
            sys.executable,
            "-m",
            "neuconn_app.uploader_server",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        tmp_path,
        log_name="ingest_uploader",
        health_path="/health",
        env_overrides=env_overrides,
        cwd=REPO_ROOT,
        port=port,
    )
    return manager


def _restore_env(old_registry, old_active) -> None:
    for key, value in (
        ("NEUCONN_PROJECTS_CONFIG", old_registry),
        ("NEUCONN_ACTIVE_PROJECT", old_active),
    ):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture
def uploader_browser_server(tmp_path):
    old_registry = os.environ.get("NEUCONN_PROJECTS_CONFIG")
    old_active = os.environ.get("NEUCONN_ACTIVE_PROJECT")
    _make_project(tmp_path)
    from utils.projects import get_project
    from utils.uploader_auth import create_token

    token = create_token(get_project("longevity"), "ra1", batch=True)
    with _start_isolated_uploader(tmp_path) as base_url:
        try:
            yield f"{base_url}/#token={token}", tmp_path
        finally:
            _restore_env(old_registry, old_active)


@pytest.fixture
def identity_case_server(tmp_path):
    old_registry = os.environ.get("NEUCONN_PROJECTS_CONFIG")
    old_active = os.environ.get("NEUCONN_ACTIVE_PROJECT")
    _make_project(tmp_path)
    from utils.projects import get_project

    job = _make_mixed_identity_job(get_project("longevity"))
    with _start_isolated_app(tmp_path) as base_url:
        try:
            yield base_url, job
        finally:
            _restore_env(old_registry, old_active)


@pytest.fixture
def ingest_dashboard_server(tmp_path):
    """Start the isolated app without requiring sample DICOM files."""

    old_registry = os.environ.get("NEUCONN_PROJECTS_CONFIG")
    old_active = os.environ.get("NEUCONN_ACTIVE_PROJECT")
    _make_project(tmp_path)
    from utils.ingest_jobs import create_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    job = create_job(project, "sub-900", "ses-01", "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "data_checks.json").write_text(
        json.dumps({"status": "fail", "subject_id_match": False}),
        encoding="utf-8",
    )
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {"T1w": 2}, "extra": {}},
                "series": [
                    {
                        "series_number": 6,
                        "description": "t1_mprage_sag_p4_0.9iso",
                        "patient_name": "SYNTHETIC^PATIENT^A",
                        "mapping": {"action": "exclude"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (job / "within_session_identity.json").write_text(
        json.dumps(
            {
                "status": "computed",
                "pairs": [
                    {
                        "kind": "same_modality",
                        "modality": "T1w",
                        "candidate_series": 6,
                        "reference_series": 10,
                        "candidate_description": "t1_mprage",
                        "reference_description": "t1_mprage",
                        "score": 1.55,
                        "status": "computed",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    import nibabel as nib
    import numpy as np

    anat = project.bids_dir / "sub-900" / "ses-01" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    t1 = anat / "sub-900_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.ones((4, 4, 4), dtype=np.float32), np.eye(4)), str(t1)
    )
    t1.with_suffix("").with_suffix(".json").write_text(
        json.dumps({"SeriesNumber": 6, "SeriesDescription": "t1_mprage"}),
        encoding="utf-8",
    )
    committed = create_job(project, "sub-900", "ses-01", "admin", "inbox")
    update_job(committed, status="committed", created_at="2020-01-01T00:00:00")
    (committed / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_t1_warn",
                "best_score": 1.1,
                "reason": "Inspect the registered overlay.",
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    (committed / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}}, "series": []}),
        encoding="utf-8",
    )
    with _start_isolated_app(tmp_path) as base_url:
        try:
            yield base_url
        finally:
            _restore_env(old_registry, old_active)


def test_batch_preflight_before_upload(page: Page, uploader_browser_server):
    """Folder selection preflights registration and duplicate BIDS targets."""

    base_url, tmp_path = uploader_browser_server
    valid = tmp_path / "valid" / "sub-900" / "ses-01"
    valid.mkdir(parents=True)
    (valid / "a.dcm").write_bytes(b"1234")
    invalid = tmp_path / "invalid" / "sub-999" / "ses-01"
    invalid.mkdir(parents=True)
    (invalid / "b.dcm").write_bytes(b"5678")

    page.goto(base_url, wait_until="domcontentloaded")
    folder = page.locator("#folder")
    start = page.get_by_role("button", name="Start upload")
    folder.set_input_files(str(tmp_path / "valid"))
    page.get_by_text("Preflight passed", exact=False).wait_for(timeout=20_000)
    page.get_by_text("no DICOM content has been uploaded", exact=False).wait_for(
        timeout=10_000
    )
    expect(start).to_be_enabled(timeout=10_000)

    import shutil
    mixed = tmp_path / "mixed"
    shutil.copytree(tmp_path / "valid" / "sub-900", mixed / "sub-900")
    shutil.copytree(tmp_path / "invalid" / "sub-999", mixed / "sub-999")
    folder.set_input_files(str(mixed))
    page.get_by_text("Resolve all preflight errors", exact=False).wait_for(timeout=20_000)
    page.get_by_text("not registered", exact=False).wait_for(timeout=10_000)
    expect(start).to_be_disabled(timeout=10_000)

    from utils.projects import get_project
    project = get_project("longevity")
    (project.bids_dir / "sub-900" / "ses-01").mkdir(parents=True)
    folder.set_input_files(str(tmp_path / "valid"))
    page.get_by_text("Already uploaded: committed BIDS session exists", exact=False).wait_for(
        timeout=20_000
    )
    expect(start).to_be_disabled(timeout=10_000)


def test_dashboard_identity_case_preserves_subject(page: Page, ingest_dashboard_server):
    """Opening a sub-907 identity issue must not fall back to the first case."""

    from utils.ingest_jobs import create_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-900\nsub-907\n", encoding="utf-8"
    )
    job = create_job(project, "sub-907", "ses-02", "tester", "inbox")
    update_job(job, status="review_ready")
    (job / "data_checks.json").write_text(
        json.dumps({"status": "fail", "subject_id_match": False}),
        encoding="utf-8",
    )
    (job / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_number": 6,
                        "description": "t1_mprage",
                        "patient_name": "SYNTHETIC^PATIENT^B",
                        "mapping": {"action": "exclude"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(1000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Identity mismatch"
    ).click()
    target = page.get_by_text("sub-907 / ses-02", exact=True)
    target.wait_for(timeout=10_000)
    identity_action = target.locator(
        "xpath=following::button[contains(normalize-space(.), 'Open Identity Review')][1]"
    )
    expect(identity_action).to_have_count(1, timeout=10_000)
    compare_action = target.locator(
        "xpath=following::button[contains(normalize-space(.), 'Compare T1w')][1]"
    )
    expect(compare_action).to_have_count(1, timeout=10_000)
    order = page.evaluate(
        """() => {
            const labels = Array.from(document.querySelectorAll('button')).map(
                button => button.innerText.trim()
            );
            return {
                review: labels.indexOf('Open Identity Review'),
                compare: labels.indexOf('Compare T1w')
            };
        }"""
    )
    assert order["review"] >= 0
    assert order["compare"] >= 0
    assert order["review"] < order["compare"]
    identity_action.click()
    page.get_by_text("sub-907 / ses-02", exact=False).first.wait_for(timeout=20_000)
    page.get_by_text("Does this imaging belong", exact=False).wait_for(timeout=10_000)
    assert st_query_value(page, "identity_case")


def st_query_value(page: Page, key: str) -> str:
    return page.evaluate("key => new URLSearchParams(location.search).get(key)", key)


def test_review_commit_hides_superseded_partial_job(page: Page, ingest_dashboard_server):
    """An older partial sub-089 job cannot override the newer committed session."""

    from utils.ingest_jobs import create_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-900\nsub-089\n", encoding="utf-8"
    )
    older = create_job(project, "sub-089", "ses-01", "tester", "inbox")
    update_job(
        older,
        status="review_ready",
        created_at="2026-11-24T07:40:00",
    )
    (older / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {"T1w": 2}, "extra": {}, "series": []}}),
        encoding="utf-8",
    )
    committed = create_job(project, "sub-089", "ses-01", "tester", "inbox")
    update_job(
        committed,
        status="committed",
        created_at="2026-11-24T07:50:00",
        committed_at="2026-11-24T08:00:00",
    )
    (committed / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}, "series": []}}),
        encoding="utf-8",
    )

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_text("Older pending or failed duplicates are superseded", exact=False).wait_for(
        timeout=20_000
    )
    job_select = page.locator('div[data-testid="stSelectbox"]').filter(has_text="Attempt").first
    job_select.click()
    assert page.get_by_role("option", name="sub-089 / ses-01 — review_ready", exact=False).count() == 0


def test_pair_attempt_navigation_and_invalid_deep_link(page: Page, ingest_dashboard_server):
    """Pair navigation and exact-attempt selection preserve deep-link safety."""

    from utils.ingest_jobs import create_job, list_jobs, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-900\nsub-907\n", encoding="utf-8"
    )
    other = create_job(project, "sub-907", "ses-01", "tester", "inbox")
    update_job(other, status="review_ready")
    (other / "series.json").write_text(
        json.dumps({"mapping_summary": {"missing": {}, "extra": {}, "series": []}}),
        encoding="utf-8",
    )

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_text("Subject / session", exact=True).wait_for(timeout=20_000)
    page.get_by_text("Attempt", exact=True).wait_for(timeout=10_000)
    attempt = page.locator('div[data-testid="stSelectbox"]').filter(has_text="Attempt").first
    attempt.click()
    page.get_by_role("option", name="✅ committed", exact=False).click()
    committed = next(
        job for job in list_jobs(project, limit=100) if job.get("status") == "committed"
    )
    page.get_by_text(committed["job_id"], exact=False).first.wait_for(timeout=10_000)
    page.get_by_role("button", name="Next ▶").click()
    page.get_by_text("sub-907 / ses-01", exact=True).first.wait_for(timeout=10_000)
    page.get_by_text(other.name, exact=False).first.wait_for(timeout=10_000)

    page.goto(
        base_url + "/?ingest_page=Review+%26+Commit&review_job=missing-job",
        wait_until="domcontentloaded",
    )
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("missing-job was not found", exact=False).wait_for(timeout=20_000)
    # Invalid links are cleared rather than trapping the user before navigation.
    page.get_by_text("Subject / session", exact=True).wait_for(timeout=10_000)
    page.get_by_text("Attempt", exact=True).wait_for(timeout=10_000)
    assert "review_job=missing-job" not in page.url


def test_session_first_review_links_and_ownership(page: Page, ingest_dashboard_server):
    """Session links support BIDS-only/attempt views and reject bad ownership."""

    import nibabel as nib
    import numpy as np
    from utils.ingest_jobs import list_jobs
    from utils.projects import get_project

    project = get_project("longevity")
    participants = project.bids_dir / "participants.tsv"
    participants.write_text(
        participants.read_text(encoding="utf-8").rstrip() + "\nsub-902\n",
        encoding="utf-8",
    )
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    nib.save(
        nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)),
        str(anat / "sub-902_ses-01_run-01_T1w.nii.gz"),
    )
    committed = next(
        job for job in list_jobs(project, limit=100)
        if job.get("status") == "committed"
    )

    def open_review(url):
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.locator('input[type="password"]').first.wait_for(timeout=5_000)
        except Exception:
            return
        page.locator('[data-testid="stSelectbox"]').first.click()
        page.get_by_role("option", name="Ingest E2E").click()
        page.locator('input[type="text"]').first.fill("ra1")
        page.locator('input[type="password"]').first.fill("test-password-123")
        page.get_by_role("button", name="Sign in").click()

    base_url = ingest_dashboard_server
    open_review(
        base_url
        + "/?ingest_page=Review+%26+Commit&review_project=longevity"
        + "&review_subject=sub-902&review_session=ses-01"
    )
    page.get_by_text(
        "This historical session has no ingest-job attempt", exact=False
    ).wait_for(timeout=20_000)
    assert st_query_value(page, "review_project") == "longevity"
    assert st_query_value(page, "review_subject") == "sub-902"
    assert not st_query_value(page, "review_job")

    open_review(
        base_url
        + "/?ingest_page=Review+%26+Commit&review_project=longevity"
        + "&review_subject=sub-900&review_session=ses-01&review_job="
        + committed["job_id"]
    )
    page.get_by_text(committed["job_id"], exact=False).first.wait_for(timeout=20_000)
    assert st_query_value(page, "review_job") == committed["job_id"]

    open_review(
        base_url
        + "/?ingest_page=Review+%26+Commit&review_project=longevity"
        + "&review_subject=sub-900&review_session=ses-02&review_job="
        + committed["job_id"]
    )
    page.get_by_text("does not belong", exact=False).wait_for(timeout=20_000)
    page.get_by_text("Subject / session", exact=True).wait_for(timeout=10_000)
    assert st_query_value(page, "review_job") != committed["job_id"]
    assert st_query_value(page, "review_session") == "ses-01"

    open_review(
        base_url
        + "/?ingest_page=Review+%26+Commit&review_project=loneliness"
        + "&review_subject=sub-900&review_session=ses-01"
    )
    page.get_by_text("does not match the active project", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text("Subject / session", exact=True).wait_for(timeout=10_000)
    assert st_query_value(page, "review_project") == "longevity"


def test_dashboard_failed_job_actions_render(page: Page, ingest_dashboard_server):
    """Failed-job findings render their actions without a project NameError."""

    from utils.ingest_jobs import create_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    participants = project.bids_dir / "participants.tsv"
    participants.write_text(
        participants.read_text(encoding="utf-8").rstrip() + "\nsub-906\n",
        encoding="utf-8",
    )
    failed = create_job(project, "sub-906", "ses-02", "tester", "inbox")
    update_job(failed, status="failed", error="Synthetic worker failure")
    (failed / "logs" / "worker.log").write_text(
        "synthetic worker log\n", encoding="utf-8"
    )

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Data integrity"
    ).click()
    page.get_by_text("integrity_worker_failed", exact=False).wait_for(timeout=20_000)
    page.get_by_text("The ingest worker failed", exact=False).wait_for(timeout=10_000)
    retry = page.get_by_role("button", name="Re-ingest (admin required)", exact=True)
    retry.wait_for(timeout=10_000)
    expect(retry).to_be_disabled()  # No staged source in this synthetic job.
    expect(page.get_by_role("button", name="Download log")).to_be_visible()
    expect(page.get_by_role("button", name="Remove & upload again")).to_be_enabled()
    assert page.get_by_text("NameError", exact=False).count() == 0


def test_recent_job_actions(page: Page, ingest_dashboard_server):
    """Recent jobs exposes log, retry, and guarded cancellation actions."""

    from utils.ingest_jobs import create_job, load_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    participants = project.bids_dir / "participants.tsv"
    participants.write_text(
        participants.read_text(encoding="utf-8").rstrip() + "\nsub-906\n",
        encoding="utf-8",
    )
    queued = create_job(project, "sub-906", "ses-02", "tester", "inbox")
    update_job(queued, status="queued")
    failed = create_job(project, "sub-906", "ses-01", "tester", "inbox")
    update_job(failed, status="failed", error="Synthetic failure")
    (failed / "logs" / "worker.log").write_text("failure log\n", encoding="utf-8")

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("admin")
    page.locator('input[type="password"]').first.fill("admin-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Recent jobs"
    ).click()
    expect(page.get_by_role("button", name="Open Review & Commit").first).to_be_visible()
    expect(page.get_by_role("button", name="Open job log")).to_be_visible()
    expect(page.get_by_role("button", name="Download log")).to_be_visible()
    page.get_by_role("button", name="Cancel job", exact=True).click()
    page.get_by_text(f"Cancelled {queued.name}", exact=False).wait_for(timeout=20_000)
    assert load_job(queued)["status"] == "cancelled"


def test_mark_not_expected_and_restore(page: Page, ingest_dashboard_server):
    """Admin can withdraw a missing session and restore it with backup/audit."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("admin")
    page.locator('input[type="password"]').first.fill("admin-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(1000)
    page.get_by_role("button", name="Not expected (dropout)").click()
    page.get_by_text(
        "After an override is applied, only an administrator can undo it", exact=False
    ).wait_for(timeout=10_000)
    # Scoped to the alert block: the canonical inline-guidance caption now
    # also names "Restore expected", so an unscoped text locator is ambiguous.
    page.locator('[data-testid="stAlert"]').get_by_text(
        "Restore expected", exact=False
    ).first.wait_for(timeout=10_000)
    reason = page.get_by_role("textbox", name="Reason (required)")
    reason.fill("Dropped out after baseline")
    reason.press("Tab")
    page.get_by_role("button", name="Apply not-expected status").click()
    page.get_by_text("is now withdrawn", exact=False).wait_for(timeout=20_000)
    page.get_by_text("Not expected / withdrawn sessions (1)", exact=False).click()
    page.get_by_text("Dropped out after baseline", exact=False).wait_for(timeout=10_000)
    assert page.get_by_role("button", name="Prepare upload").count() == 0

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Upload DICOM").click()
    page.get_by_text("Completed / not-expected subjects (1)", exact=False).click()
    withdrawn = page.get_by_role("button", name="ses-02 ➖", exact=True)
    withdrawn.wait_for(timeout=20_000)
    expect(withdrawn).to_be_disabled()
    page.get_by_text("Not expected / withdrawn", exact=False).wait_for(timeout=10_000)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Participants", exact=True).click()
    page.get_by_text("Current participant table", exact=True).wait_for(timeout=20_000)
    page.get_by_text(
        "ses-02 (withdrawn): Dropped out after baseline", exact=False
    ).wait_for(timeout=10_000, state="attached")
    filter_label = "Show only participants with not expected / withdrawn sessions (1)"
    page.locator("label").filter(has_text=filter_label).click()
    expect(page.get_by_label(filter_label, exact=True)).to_be_checked()

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Dashboard", exact=True).click()
    page.get_by_text("Not expected / withdrawn sessions (1)", exact=False).wait_for(
        timeout=20_000
    )
    restore = page.get_by_role("button", name="Restore expected")
    withdrawn_details = page.locator("details").filter(
        has_text="Not expected / withdrawn sessions (1)"
    )
    if not withdrawn_details.evaluate("(element) => element.open"):
        withdrawn_details.locator("summary").click()
    restore.wait_for(state="visible", timeout=60_000)
    restore.click()
    page.get_by_text("is expected again", exact=False).wait_for(timeout=20_000)
    page.get_by_role("button", name="Prepare upload").wait_for(timeout=10_000)
    from utils.projects import get_project
    from utils.session_status import session_overrides
    assert session_overrides(get_project("longevity")) == {}


def test_ingest_dashboard_sections(page: Page, ingest_dashboard_server):
    """Dashboard exposes the categorized exception queue at 1920x1080."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    for label in (
        "Missing sessions",
        "Identity mismatch",
        "Protocol mismatch",
        "Data integrity",
        "Recent jobs",
    ):
        page.get_by_label("Dashboard section").get_by_text(
            label, exact=True
        ).wait_for(timeout=10_000)
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Protocol mismatch").click()
    page.get_by_text(
        "expected 2 series, found 1", exact=False
    ).wait_for(timeout=10_000)
    assert page.get_by_text(
        "DICOM PatientName by session", exact=True
    ).count() == 0
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Identity mismatch").click()
    page.get_by_text(
        "PatientID does not match", exact=False
    ).wait_for(timeout=10_000)
    page.get_by_text(
        "SYNTHETIC^PATIENT^A", exact=False
    ).wait_for(timeout=10_000)
    page.get_by_role("button", name="Open Identity Review").first.wait_for(
        timeout=10_000
    )
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Missing sessions").click()
    page.get_by_text(
        "Expected session has not been uploaded", exact=False
    ).wait_for(timeout=10_000)
    page.get_by_text("Full subject/session coverage", exact=True).click()
    page.get_by_text("Inbox files", exact=True).wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Recent jobs").click()
    page.get_by_text("sub-900", exact=True).first.wait_for(
        timeout=10_000
    )
    page.get_by_role("button", name="🔄 Rescan all checks").click()
    page.get_by_text("Last scan:", exact=False).wait_for(timeout=30_000)


def test_small_upload_subject_session_buttons(page: Page, ingest_dashboard_server):
    """Small upload shows five compact subject panels per desktop row."""

    from utils.projects import get_project

    participants = get_project("longevity").bids_dir / "participants.tsv"
    participants.write_text(
        "participant_id\n"
        # The fixture job's subject is included, so its panel shows the
        # committed + re-upload state asserted below.
        + "".join(f"sub-{number:03d}\n" for number in (900, 914, 915, 916, 917, 918)),
        encoding="utf-8",
    )
    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Upload DICOM").click()
    page.get_by_text("Small upload / single session", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text("Session status legend", exact=False).wait_for(timeout=10_000)
    page.get_by_text("Awaiting Review & Commit", exact=False).wait_for(timeout=10_000)
    page.get_by_text("nothing is committed to BIDS automatically", exact=False).wait_for(
        timeout=10_000
    )
    subject_boxes = []
    for number in (900, 914, 915, 916, 917, 918):
        subject = page.get_by_text(f"sub-{number:03d}", exact=True).first
        subject.wait_for(timeout=10_000)
        box = subject.bounding_box()
        assert box is not None
        subject_boxes.append(box)
    assert max(box["y"] for box in subject_boxes[:5]) - min(
        box["y"] for box in subject_boxes[:5]
    ) < 2
    assert [box["x"] for box in subject_boxes[:5]] == sorted(
        box["x"] for box in subject_boxes[:5]
    )
    assert subject_boxes[5]["y"] > subject_boxes[0]["y"] + 20
    page.get_by_role("button", name="ses-02 🔳", exact=True).first.click()
    page.get_by_text("Registered participant: sub-900", exact=False).wait_for(timeout=10_000)
    page.get_by_role("button", name="ses-01 ✅🟡", exact=True).wait_for(timeout=10_000)


def test_recover_committed_bids_history(page: Page, ingest_dashboard_server):
    """Admin can recover a BIDS-only session without changing source files."""

    import nibabel as nib
    import numpy as np
    from utils.ingest_jobs import list_jobs
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-900\nsub-902\n", encoding="utf-8"
    )
    anat = project.bids_dir / "sub-902" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    source = anat / "sub-902_ses-01_run-01_T1w.nii.gz"
    nib.save(nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)), str(source))
    source.with_name("sub-902_ses-01_run-01_T1w.json").write_text(
        json.dumps({"SeriesNumber": 6, "SeriesDescription": "t1_mprage"}),
        encoding="utf-8",
    )
    before = source.read_bytes()

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("admin")
    page.locator('input[type="password"]').first.fill("admin-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_label("Show sessions").locator("label").filter(has_text="Committed").click()
    page.get_by_text("1 of 2 sessions in this queue", exact=False).wait_for(
        timeout=20_000
    )
    pair = page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Subject / session"
    ).first
    pair.click()
    page.get_by_role("option", name="sub-902 / ses-01", exact=True).click()
    page.get_by_text(
        "This historical session has no ingest-job attempt", exact=False
    ).wait_for(timeout=20_000)

    page.get_by_text("📚 Committed BIDS history", exact=False).click()
    page.get_by_role("textbox", name="Filter committed BIDS history").fill("902")
    page.get_by_text("Recover a committed session", exact=False).wait_for(timeout=20_000)
    page.get_by_role("button", name="Preview recovery").click()
    page.get_by_text("No DICOM source was found", exact=False).wait_for(timeout=20_000)
    confirmation = page.get_by_role("textbox", name="Type RECOVER to confirm")
    confirmation.fill("RECOVER")
    confirmation.press("Tab")
    apply = page.get_by_role("button", name="Apply recovery")
    expect(apply).to_be_enabled(timeout=10_000)
    apply.click()
    page.get_by_text("Recovered sub-902 / ses-01 into job", exact=False).wait_for(
        timeout=20_000
    )

    recovered = [
        job for job in list_jobs(project, limit=100)
        if job.get("recovered_from_bids")
    ]
    assert len(recovered) == 1
    assert recovered[0]["status"] == "committed"
    assert source.read_bytes() == before
    assert (project.audit_dir / "bids_recovery.jsonl").exists()


def test_pending_subject_swap(page: Page, ingest_dashboard_server):
    """Two pending jobs exchange subjects without modifying committed BIDS."""

    from utils.ingest_jobs import create_job, list_jobs, load_job, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    (project.bids_dir / "participants.tsv").write_text(
        "participant_id\nsub-900\nsub-906\n", encoding="utf-8"
    )
    first = next(
        job for job in list_jobs(project, limit=100)
        if job.get("status") == "review_ready"
    )
    second = create_job(project, "sub-906", "ses-02", "tester", "inbox")
    update_job(second, status="review_ready")
    (second / "series.json").write_text(
        json.dumps(
            {
                "mapping_summary": {"missing": {}, "extra": {}},
                "series": [
                    {
                        "series_number": 6,
                        "description": "t1_mprage",
                        "patient_name": "SYNTHETIC^PATIENT^C",
                        "identity_hash": "identity-synth-c",
                        "mapping": {
                            "action": "exclude",
                            "target_path": (
                                "sub-906/ses-02/anat/sub-906_ses-02_run-01_T1w"
                            ),
                            "target": "sub-906_ses-02_run-01_T1w",
                            "suffix": "T1w",
                            "entities": {"sub": "906", "ses": "02", "run": "01"},
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    first_dir = Path(first["_job_dir"])
    bids_before = (
        project.bids_dir / "sub-900" / "ses-01" / "anat" /
        "sub-900_ses-01_run-01_T1w.nii.gz"
    ).read_bytes()

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_text("Reassign this job to a different subject/session", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text("Swap subject with another pending job", exact=False).click()
    page.get_by_role("button", name="Preview subject swap").click()
    page.get_by_text("SYNTHETIC^PATIENT^C", exact=True).wait_for(timeout=10_000)
    page.get_by_text("SYNTHETIC^PATIENT^A", exact=True).first.wait_for(timeout=10_000)
    confirmation = page.get_by_role("textbox", name="Type SWAP to confirm")
    confirmation.fill("SWAP")
    confirmation.press("Tab")
    apply = page.get_by_role("button", name="Apply subject swap")
    expect(apply).to_be_enabled(timeout=10_000)
    apply.click()
    page.wait_for_timeout(2500)

    assert load_job(first_dir)["subject"] == "sub-906"
    assert load_job(first_dir)["session"] == "ses-01"
    assert load_job(second)["subject"] == "sub-900"
    assert load_job(second)["session"] == "ses-02"
    assert (
        project.bids_dir / "sub-900" / "ses-01" / "anat" /
        "sub-900_ses-01_run-01_T1w.nii.gz"
    ).read_bytes() == bids_before
    assert (project.audit_dir / "subject_swap.jsonl").exists()


def test_ra_participant_csv_import(page: Page, ingest_dashboard_server):
    """An RA can preview and apply a grouped participant update with backup."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Participants").click()
    page.get_by_text("SYNTHETIC^PATIENT^A", exact=False).wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_role("tab", name="CSV / TSV import").click()
    page.get_by_text("Import a participant CSV/TSV", exact=False).wait_for(
        timeout=20_000
    )
    page.locator('input[type="file"]').set_input_files(
        {
            "name": "participants.csv",
            "mimeType": "text/csv",
            "buffer": b"participant_id,group,Age,Gender\n900,Control,65,F\n906,Walking,64,M\n",
        }
    )
    page.get_by_text("Import preview", exact=False).wait_for(timeout=20_000)
    page.get_by_text("sub-906", exact=True).first.wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_text(
        "I reviewed every added participant and changed field", exact=False
    ).click()
    apply = page.get_by_role("button", name="Apply participant update")
    expect(apply).to_be_enabled(timeout=10_000)
    apply.click()
    page.get_by_text("Added 1 and updated 1", exact=False).wait_for(timeout=20_000)

    # The isolated fixture root is available through the registry environment.
    import yaml
    registry = yaml.safe_load(
        (Path(os.environ["NEUCONN_PROJECTS_CONFIG"])).read_text(encoding="utf-8")
    )
    participants = (
        Path(registry["projects"]["longevity"]["bids_dir"]) / "participants.tsv"
    ).read_text(encoding="utf-8")
    assert "sub-900\tControl\t65\tF" in participants
    assert "sub-906\tWalking\t64\tM" in participants
    assert "SYNTHETIC^PATIENT^A" not in participants


def test_participant_grid_and_paste_table(page: Page, ingest_dashboard_server):
    """Grid is available and pasted tables add participants and new columns."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Participants").click()

    page.get_by_role("tab", name="Edit grid").click()
    page.get_by_text("Edit participants in a grid", exact=False).wait_for(timeout=20_000)
    page.get_by_text("row deletion is rejected", exact=False).wait_for(timeout=10_000)

    page.get_by_role("tab", name="Paste table").click()
    pasted = page.get_by_role("textbox", name="Pasted participant table")
    pasted.fill("participant_id,group,Age,Site\n906,Walking,64,HKBU\n")
    page.get_by_role("button", name="Preview pasted table").click()
    page.get_by_text("New columns will be appended", exact=False).wait_for(timeout=20_000)
    page.get_by_text("group, Age, Site", exact=False).wait_for(timeout=10_000)
    page.get_by_text(
        "I reviewed every added participant and changed field", exact=False
    ).click()
    apply = page.get_by_role("button", name="Apply participant update")
    expect(apply).to_be_enabled(timeout=10_000)
    apply.click()
    page.get_by_text("Added 1 and updated 0", exact=False).wait_for(timeout=20_000)

    import yaml
    registry = yaml.safe_load(
        (Path(os.environ["NEUCONN_PROJECTS_CONFIG"])).read_text(encoding="utf-8")
    )
    participants = (
        Path(registry["projects"]["longevity"]["bids_dir"]) / "participants.tsv"
    ).read_text(encoding="utf-8")
    assert "participant_id\tgroup\tAge\tSite" in participants
    assert "sub-906\tWalking\t64\tHKBU" in participants


def test_review_hides_excluded_series_by_default(page: Page, ingest_dashboard_server):
    """Scouts/reports/derived maps stay hidden until explicitly requested."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_text("All series are excluded or unsupported", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text(
        "Show excluded / unsupported series", exact=False
    ).click()
    page.get_by_text("t1_mprage_sag_p4_0.9iso", exact=False).first.wait_for(
        timeout=10_000
    )


def test_verify_identity_interactive_brain_overlay(page: Page, ingest_dashboard_server):
    """T1w comparison produces a brain-extracted interactive Papaya overlay."""

    import shutil

    import nibabel as nib
    import numpy as np
    from utils.projects import get_project

    project = get_project("longevity")
    # Synthetic T1w volumes only.  This must never read real repo NIfTI data.
    sources = {
        "ses-01": "sub-902_ses-01_run-01_T1w.nii.gz",
        "ses-02": "sub-902_ses-02_run-02_T1w.nii.gz",
    }
    originals = {}
    for session, name in sources.items():
        target = project.bids_dir / "sub-902" / session / "anat" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        rng = np.random.default_rng(seed=902)
        nib.save(
            nib.Nifti1Image(
                rng.random((16, 16, 16), dtype=np.float32), np.eye(4)
            ),
            str(target),
        )
        target.with_name(name[:-7] + ".json").write_text(
            json.dumps({"SeriesNumber": 6, "SeriesDescription": "t1_mprage"}),
            encoding="utf-8",
        )
        originals[target] = target.read_bytes()

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Verify Identity").click()
    page.get_by_text("Interactive series comparison", exact=True).click()
    page.locator('div[data-testid="stSelectbox"]').filter(has_text="A: subject").first.click()
    page.get_by_role("option", name="sub-902", exact=True).click()
    page.locator('div[data-testid="stSelectbox"]').filter(has_text="B: subject").first.click()
    page.get_by_role("option", name="sub-902", exact=True).click()
    page.locator('div[data-testid="stSelectbox"]').filter(has_text="A: session").first.get_by_text(
        "ses-01", exact=True
    ).wait_for(timeout=10_000)
    page.locator('div[data-testid="stSelectbox"]').filter(has_text="B: session").first.get_by_text(
        "ses-02", exact=True
    ).wait_for(timeout=10_000)
    page.get_by_role("button", name="Prepare images and run comparison").click()
    page.get_by_text("Normalized mutual information", exact=False).wait_for(
        timeout=120_000
    )
    expected_engine = os.environ.get("NEUCONN_REGISTRATION_ENGINE", "flirt")
    page.get_by_text(f"Registration engine: {expected_engine}", exact=False).wait_for(
        timeout=10_000
    )
    if os.environ.get("NEUCONN_DOWNSAMPLE_MM") == "0.0":
        page.get_by_text("full resolution", exact=False).wait_for(timeout=10_000)
    page.get_by_role("button", name="Prepare interactive brain overlay").click()
    page.get_by_text("A grayscale + B brain-extracted red overlay", exact=False).wait_for(
        timeout=300_000
    )
    expected_extractor = "DeepBet" if os.environ.get("DEEPBET_CLI") else "FSL BET -B"
    page.get_by_text(f"Extraction method: {expected_extractor}", exact=False).wait_for(
        timeout=10_000
    )
    page.get_by_text("Automatic T1 window:", exact=False).wait_for(timeout=10_000)
    expect(page.locator("iframe").last).to_be_visible(timeout=30_000)
    viewer_frame = page.frames[-1]
    viewer_frame.wait_for_function(
        "() => typeof papayaContainers !== 'undefined' && papayaContainers.length > 0 && "
        "papayaContainers[0].viewer && papayaContainers[0].viewer.initialized",
        timeout=30_000,
    )
    assert viewer_frame.evaluate("() => papayaContainers[0].kioskMode === true")
    for key in (
        "background_min",
        "background_max",
        "overlay_min",
        "overlay_max",
        "overlay_alpha",
    ):
        control = viewer_frame.locator(f"input[id$='_{key}']")
        expect(control).to_be_visible()
        metrics = control.evaluate(
            "(el) => { const r = el.getBoundingClientRect(); "
            "return {top: r.top, bottom: r.bottom, viewport: window.innerHeight}; }"
        )
        assert metrics["top"] >= 0
        assert metrics["bottom"] <= metrics["viewport"] + 1
    viewer_frame.evaluate(
        "() => { window.__neuconnTestViewer = papayaContainers[0].viewer; }"
    )
    opacity_control = viewer_frame.locator("input[id$='_overlay_alpha']")
    opacity_control.evaluate(
        "(el) => { el.value = '0.65'; el.dispatchEvent(new Event('input', {bubbles: true})); }"
    )
    assert viewer_frame.evaluate(
        "() => papayaContainers[0].viewer.screenVolumes[1].alpha"
    ) == pytest.approx(0.65)
    viewer_frame.locator("input[id$='_overlay_visible']").evaluate(
        "(el) => { el.checked = false; el.dispatchEvent(new Event('change', {bubbles: true})); }"
    )
    assert viewer_frame.evaluate(
        "() => papayaContainers[0].viewer.screenVolumes[1].hidden"
    )
    assert viewer_frame.evaluate(
        "() => window.__neuconnTestViewer === papayaContainers[0].viewer"
    )
    for target, content in originals.items():
        assert target.read_bytes() == content


def test_verify_identity_page(page: Page, ingest_dashboard_server):
    """RA can select two series and inspect their DICOM metadata."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Compare Series").click()
    page.get_by_role("heading", name="DICOM identifiers").wait_for(timeout=20_000)
    page.get_by_text("PatientBirthDate", exact=True).wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_role("button", name="Prepare images and run comparison").wait_for(
        timeout=10_000
    )
    page.get_by_text("This tool is read-only", exact=False).wait_for(timeout=10_000)


def test_compare_series_session_attempt_selector(page: Page, identity_case_server):
    """Compare Series selects ingest evidence by session and exact attempt."""

    base_url, job = identity_case_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Compare Series").click()
    page.locator('div[data-testid="stRadio"]').filter(has_text="A source").get_by_text(
        "Ingest job", exact=True
    ).click()
    page.get_by_text("A: subject / session", exact=True).wait_for(timeout=10_000)
    page.get_by_text("A: attempt", exact=True).wait_for(timeout=10_000)
    page.get_by_text(job.name, exact=False).first.wait_for(timeout=10_000)


def test_dashboard_open_issue_navigation(page: Page, ingest_dashboard_server):
    """Dashboard issue buttons must change the widget-backed ingest page safely."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Protocol mismatch").click()
    page.get_by_role("button", name="Review & resolve protocol").first.click()
    page.get_by_role("button", name="Commit to BIDS").wait_for(timeout=20_000)


def test_protocol_rules_and_next_issue(page: Page, ingest_dashboard_server):
    """Protocol findings link to rules and the next-review workspace."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Protocol mismatch"
    ).click()
    page.get_by_role("button", name="Copy session link").first.click()
    link = page.get_by_role(
        "textbox", name="Select and copy this session/finding link"
    )
    link.wait_for(timeout=10_000)
    assert "review_project=longevity" in link.input_value()
    assert "review_code=protocol_series_missing" in link.input_value()
    assert "review_sequence=T1w" in link.input_value()
    page.get_by_role("button", name="Open Protocol Rules").first.click()
    page.get_by_text("Expected MRI protocol", exact=False).wait_for(timeout=20_000)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Dashboard", exact=True).click()
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Protocol mismatch"
    ).click()
    page.get_by_role("button", name="Open next pending review →").click()
    page.get_by_role("button", name="Commit to BIDS").wait_for(timeout=20_000)
    page.get_by_text("Protocol finding focus", exact=False).wait_for(timeout=10_000)


def test_ra_accepts_missing_sequence_for_historical_bids(
    page: Page, ingest_dashboard_server
):
    """RA documents a real missing acquisition without recovery or data edits."""

    import nibabel as nib
    import numpy as np
    from utils.ingest_jobs import list_jobs
    from utils.projects import get_project

    project = get_project("longevity")
    participants = project.bids_dir / "participants.tsv"
    participants.write_text(
        participants.read_text(encoding="utf-8").rstrip() + "\nsub-906\n",
        encoding="utf-8",
    )
    project.rules_path.write_text(
        "version: 1\n"
        "default_task: rest\n"
        "expected:\n  T1w: 2\n"
        "protocol:\n  sequences: {}\n"
        "rules: []\n",
        encoding="utf-8",
    )
    anat = project.bids_dir / "sub-906" / "ses-01" / "anat"
    anat.mkdir(parents=True)
    nifti = anat / "sub-906_ses-01_run-01_T1w.nii.gz"
    nib.save(
        nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.int16), np.eye(4)),
        str(nifti),
    )
    before = nifti.read_bytes()

    page.goto(ingest_dashboard_server, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Protocol mismatch"
    ).click()
    expect(
        page.get_by_text("sub-900 / ses-01", exact=False).first
    ).to_be_visible(timeout=60_000)
    query = page.get_by_role("textbox", name="Subject/session search")
    query.fill("sub-906")
    query.press("Enter")
    expect(
        page.get_by_text("sub-900 / ses-01", exact=False)
    ).to_have_count(0, timeout=60_000)
    target = page.get_by_text("sub-906 / ses-01", exact=False).first
    target.wait_for(state="visible", timeout=60_000)
    target.scroll_into_view_if_needed()
    page.get_by_text(
        "T1w: expected 2 series, found 1.", exact=True
    ).wait_for(timeout=20_000)
    page.get_by_role("button", name="Accept as not acquired", exact=True).click()

    page.get_by_role("textbox", name="Reason (required)").fill(
        "Only one T1w was acquired"
    )
    confirmation = page.get_by_role("textbox", name="Type ACCEPT to confirm")
    confirmation.fill("ACCEPT")
    confirmation.press("Tab")
    page.get_by_role("button", name="Accept documented deviation").click()
    page.get_by_text(
        "Accepted sub-906 / ses-01 T1w as a documented missing acquisition",
        exact=False,
    ).wait_for(timeout=20_000)
    expect(
        page.get_by_text("sub-906 / ses-01 · T1w", exact=False)
    ).to_have_count(0, timeout=10_000)
    page.get_by_text("Accepted missing sequences (1)", exact=False).click()
    page.get_by_text("Only one T1w was acquired", exact=False).wait_for(
        timeout=10_000, state="attached"
    )

    assert nifti.read_bytes() == before
    assert not [
        job for job in list_jobs(project, limit=100) if job.get("subject") == "sub-906"
    ]


def test_ra_uncommit_from_dashboard(page: Page, ingest_dashboard_server):
    """RA can back up a committed session and return it to review."""

    base_url = ingest_dashboard_server
    from utils.ingest_jobs import list_jobs, load_job
    from utils.projects import get_project

    project = get_project("longevity")
    committed_job = next(
        job for job in list_jobs(project, limit=100) if job.get("status") == "committed"
    )
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Identity mismatch").click()
    page.get_by_role("button", name="Uncommit", exact=True).click()
    page.get_by_text("Uncommit session", exact=True).wait_for(timeout=20_000)
    page.get_by_role("textbox", name="Type UNCOMMIT to confirm").fill("UNCOMMIT")
    page.get_by_role("textbox", name="Type UNCOMMIT to confirm").press("Tab")
    apply = page.get_by_role("button", name="Uncommit to pending review")
    expect(apply).to_be_enabled(timeout=10_000)
    apply.click()
    page.get_by_text("Uncommitted sub-900 / ses-01", exact=False).wait_for(
        timeout=30_000
    )
    assert load_job(Path(committed_job["_job_dir"]))["status"] == "review_ready"
    assert not (project.bids_dir / "sub-900" / "ses-01").exists()


def test_ra_remove_committed_and_upload_again(page: Page, ingest_dashboard_server):
    """RA can back up a wrong committed upload and prepare its replacement."""

    base_url = ingest_dashboard_server
    from utils.ingest_jobs import list_jobs, load_job
    from utils.projects import get_project

    project = get_project("longevity")
    committed_job = next(
        job for job in list_jobs(project, limit=100) if job.get("status") == "committed"
    )
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Identity mismatch"
    ).click()
    replace_buttons = page.get_by_role(
        "button", name="Remove & upload again", exact=True
    )
    expect(replace_buttons).to_have_count(2)
    expect(replace_buttons.nth(0)).to_be_enabled()  # Pending attempt.
    expect(replace_buttons.nth(1)).to_be_enabled()  # Committed attempt.
    replace_buttons.nth(1).click()
    page.get_by_text("Remove and upload again", exact=True).wait_for(timeout=20_000)
    page.get_by_text("BIDS files will be moved to backup before upload", exact=False).wait_for(
        timeout=10_000
    )
    confirmation = page.get_by_role("textbox", name="Type UPLOAD to confirm")
    confirmation.fill("UPLOAD")
    confirmation.press("Tab")
    page.get_by_role("button", name="Remove and prepare new upload").click()

    page.get_by_text("Small upload / single session", exact=False).wait_for(timeout=20_000)
    page.get_by_text("Registered participant: sub-900", exact=False).wait_for(timeout=10_000)
    assert load_job(Path(committed_job["_job_dir"]))["status"] == "cancelled"
    assert not (project.bids_dir / "sub-900" / "ses-01").exists()
    assert list(Path(project.backup_dir).glob(f"*-uncommit-{committed_job['job_id']}"))


def test_admin_adds_exclusion_rule(page: Page, ingest_dashboard_server):
    """Admin can add a SeriesDescription exclusion rule in MRI Protocol."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("admin")
    page.locator('input[type="password"]').first.fill("admin-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="MRI Protocol").click()
    page.get_by_text("Manage exclusion rules (admin)", exact=True).click()
    page.get_by_role("textbox", name="SeriesDescription regex").fill("(?i)TENSOR_B0")
    page.get_by_role("textbox", name="SeriesDescription regex").press("Tab")
    page.get_by_role("button", name="Add exclusion rule").click()
    page.get_by_text("Rule saved", exact=False).wait_for(timeout=20_000)


def test_review_shows_within_session_similarity(page: Page, ingest_dashboard_server):
    """Within-session NMI is visible during pre-commit review."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    page.get_by_text("Within-session image similarity", exact=True).wait_for(timeout=20_000)
    page.get_by_text("1.55", exact=True).wait_for(timeout=10_000, state="attached")
    page.get_by_text("Computed before BIDS commit", exact=False).wait_for(timeout=10_000)


def test_pending_remove_and_upload_again(page: Page, ingest_dashboard_server):
    """RA can cancel a pending identity job and return to a prefilled upload."""

    base_url = ingest_dashboard_server
    from utils.ingest_jobs import list_jobs, load_job
    from utils.projects import get_project

    project = get_project("longevity")
    pending = next(job for job in list_jobs(project, limit=100) if job.get("status") == "review_ready")
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_text("Checks requiring attention", exact=False).wait_for(timeout=30_000)
    page.get_by_label("Dashboard section").locator("label").filter(has_text="Identity mismatch").click()
    replace_button = page.locator("button:enabled").filter(has_text="Remove & upload again").first
    replace_button.click()
    page.get_by_text("Remove and upload again", exact=True).wait_for(timeout=20_000)
    page.get_by_role("textbox", name="Type UPLOAD to confirm").fill("UPLOAD")
    page.get_by_role("textbox", name="Type UPLOAD to confirm").press("Tab")
    page.get_by_role("button", name="Remove and prepare new upload").click()
    page.get_by_text("Small upload / single session", exact=False).wait_for(timeout=20_000)
    assert load_job(Path(pending["_job_dir"]))["status"] == "cancelled"


def test_browser_back_stays_within_ingest(page: Page, ingest_dashboard_server):
    """Browser Back returns to the previous NeuConn ingest page."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Upload DICOM").click()
    page.get_by_text("Small upload / single session", exact=False).wait_for(timeout=20_000)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Participants").click()
    page.get_by_text("Group summary", exact=True).wait_for(timeout=20_000)
    page.go_back(wait_until="domcontentloaded")
    page.get_by_text("Small upload / single session", exact=False).wait_for(timeout=20_000)


def test_identity_queue_keeps_older_open_attempt(page: Page, ingest_dashboard_server):
    """A resolved newer attempt does not hide an older open re-upload."""

    from utils.identity_cases import build_identity_cases, record_case_decision
    from utils.ingest_jobs import create_job, list_jobs, update_job
    from utils.projects import get_project

    project = get_project("longevity")
    older = next(
        job for job in list_jobs(project, limit=100) if job.get("status") == "review_ready"
    )
    update_job(older["_job_dir"], created_at="2026-02-01T00:00:00")
    newer = create_job(project, "sub-900", "ses-01", "tester", "inbox")
    update_job(newer, status="review_ready", created_at="2026-03-01T00:00:00")
    (newer / "series.json").write_text(
        json.dumps({"series": [], "mapping_summary": {"missing": {}, "extra": {}}}),
        encoding="utf-8",
    )
    (newer / "data_checks.json").write_text(
        json.dumps({"status": "pass"}), encoding="utf-8"
    )
    (newer / "t1_identity.json").write_text(
        json.dumps(
            {
                "status": "warn",
                "code": "identity_stored_key_mismatch",
                "reason": "Verify the stored identity key.",
                "best_score": 1.2,
                "pairs": [],
            }
        ),
        encoding="utf-8",
    )
    newer_case = next(
        case
        for case in build_identity_cases(project, job_id=newer.name)
        if case["job_id"] == newer.name
    )
    record_case_decision(
        project,
        newer_case,
        "confirmed_same",
        "Reviewed the newer attempt against the study record",
        {"username": "admin", "role": "admin"},
    )

    page.goto(ingest_dashboard_server, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Verify Identity").click()
    page.get_by_text("Identity review", exact=False).wait_for(timeout=20_000)
    page.get_by_text(older["job_id"], exact=False).first.wait_for(timeout=20_000)
    expect(page.get_by_text(newer.name, exact=False)).to_have_count(0)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    attempt_select = page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Attempt"
    )
    attempt_select.click()
    older_option = page.get_by_role("option").filter(has_text=older["job_id"])
    older_option.wait_for(timeout=10_000)
    older_option.click()
    page.get_by_role("button", name="Open Identity Review", exact=True).click()
    page.get_by_text("Reviewer decision", exact=False).wait_for(timeout=20_000)
    page.get_by_text(older["job_id"], exact=False).first.wait_for(timeout=10_000)


def test_identity_case_end_to_end(page: Page, identity_case_server):
    """Queue → case → set aside foreign series → RA commits only the local T1w."""

    base_url, job = identity_case_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    commit = page.get_by_role("button", name="Commit to BIDS")
    expect(commit).to_be_disabled(timeout=20_000)

    page.get_by_role("button", name="Open Identity Review", exact=True).click()
    page.get_by_text("Which series in this upload belong", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text(job.name, exact=False).first.wait_for(timeout=10_000)
    page.get_by_label("Open cases").wait_for(timeout=10_000)
    page.get_by_text("open identity case(s)", exact=False).wait_for(timeout=10_000)
    page.get_by_role("button", name="Compute cross-session T1w similarity").wait_for(
        timeout=10_000
    )
    page.get_by_role("button", name="Compute within-session run similarity").wait_for(
        timeout=10_000
    )
    page.get_by_text("32 s", exact=True).first.wait_for(
        timeout=20_000, state="attached"
    )
    page.locator("label").filter(has_text="Set flagged series aside").click()
    page.get_by_role("textbox", name="Evidence and reason").fill(
        "Foreign DWI metadata differs; exclude only that series after review."
    )
    page.get_by_role("textbox", name="Evidence and reason").press("Tab")
    save = page.get_by_role("button", name="Save decision")
    expect(save).to_be_enabled(timeout=10_000)
    save.click()
    page.get_by_text("Decision saved", exact=False).wait_for(timeout=30_000)

    # Set-aside removes the current finding but retains the resolved case history.
    page.locator('div[data-testid="stSelectbox"]').filter(
        has_text="Case status"
    ).click()
    page.get_by_role("option", name="Resolved").click()
    page.get_by_text("Series set aside", exact=False).wait_for(timeout=20_000)
    page.get_by_text("sub-900 / ses-01", exact=False).first.wait_for(timeout=10_000)

    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Review & Commit").click()
    commit = page.get_by_role("button", name="Commit to BIDS")
    expect(commit).to_be_enabled(timeout=30_000)
    commit.click()
    page.get_by_text("Committed 1 files for sub-900", exact=False).wait_for(
        timeout=60_000
    )

    # Resolve the isolated project root from the registry.
    import yaml
    registry = yaml.safe_load(
        Path(os.environ["NEUCONN_PROJECTS_CONFIG"]).read_text(encoding="utf-8")
    )
    bids = Path(registry["projects"]["longevity"]["bids_dir"])
    assert (bids / "sub-900/ses-01/anat/sub-900_ses-01_run-01_T1w.nii.gz").exists()
    assert not (bids / "sub-900/ses-01/dwi/sub-900_ses-01_run-01_dwi.nii.gz").exists()


def test_identity_session_links_and_mismatch_recovery(page: Page, identity_case_server):
    """Identity links preserve exact case ownership and recover to the queue."""

    base_url, job = identity_case_server

    def open_identity(url):
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.locator('input[type="password"]').first.wait_for(timeout=5_000)
        except Exception:
            return
        page.locator('[data-testid="stSelectbox"]').first.click()
        page.get_by_role("option", name="Ingest E2E").click()
        page.locator('input[type="text"]').first.fill("ra1")
        page.locator('input[type="password"]').first.fill("test-password-123")
        page.get_by_role("button", name="Sign in").click()

    open_identity(
        base_url
        + "/?ingest_page=Verify+Identity&identity_project=longevity"
        + "&identity_subject=sub-900&identity_session=ses-01"
    )
    page.get_by_text("Which series in this upload belong", exact=False).wait_for(
        timeout=20_000
    )
    case_id = st_query_value(page, "identity_case")
    assert case_id
    assert st_query_value(page, "identity_project") == "longevity"
    assert st_query_value(page, "identity_subject") == "sub-900"

    # Legacy case-only links remain valid and gain session-scoped query params.
    open_identity(base_url + "/?ingest_page=Verify+Identity&identity_case=" + case_id)
    page.get_by_text("Which series in this upload belong", exact=False).wait_for(
        timeout=20_000
    )
    assert st_query_value(page, "identity_project") == "longevity"
    assert st_query_value(page, "identity_session") == "ses-01"

    open_identity(
        base_url
        + "/?ingest_page=Verify+Identity&identity_project=longevity"
        + "&identity_subject=sub-900&identity_session=ses-02&identity_case="
        + case_id
    )
    page.get_by_text("not found in the requested session", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text("Case status", exact=True).wait_for(timeout=10_000)
    assert not st_query_value(page, "identity_case")

    open_identity(
        base_url
        + "/?ingest_page=Verify+Identity&identity_project=loneliness"
        + "&identity_subject=sub-900&identity_session=ses-01"
    )
    page.get_by_text("does not match active project", exact=False).wait_for(
        timeout=20_000
    )
    page.get_by_text("Case status", exact=True).wait_for(timeout=10_000)
    assert not st_query_value(page, "identity_project")

    page.get_by_text("Interactive series comparison", exact=True).click()
    page.locator('div[data-testid="stRadio"]').filter(has_text="A source").get_by_text(
        "Ingest job", exact=True
    ).click()
    page.get_by_text("A: subject / session", exact=True).wait_for(timeout=10_000)
    page.get_by_text("A: attempt", exact=True).wait_for(timeout=10_000)


def test_identity_compare_t1_shortcut(page: Page, identity_case_server):
    """Identity findings open session/attempt-aware T1 comparison."""

    base_url, job = identity_case_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.get_by_label("Dashboard section").locator("label").filter(
        has_text="Identity mismatch"
    ).click()
    page.get_by_role("button", name="Compare T1w").first.click()
    page.get_by_text("Interactive series comparison", exact=True).wait_for(
        timeout=20_000
    )
    page.get_by_text("A: subject / session", exact=True).wait_for(timeout=10_000)
    page.get_by_text("A: attempt", exact=True).wait_for(timeout=10_000)
    page.get_by_text(job.name, exact=False).first.wait_for(timeout=10_000)


def test_mri_protocol_reference_page(page: Page, ingest_dashboard_server):
    """The protocol page renders the selected project's expected sequences."""

    base_url = ingest_dashboard_server
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=20_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Ingest E2E").click()
    page.locator('input[type="text"]').first.fill("ra1")
    page.locator('input[type="password"]').first.fill("test-password-123")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(1500)

    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("Data Ingest", exact=False).click()
    page.wait_for_timeout(500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="MRI Protocol").click()
    page.get_by_text("Expected MRI protocol", exact=False).wait_for(timeout=20_000)
    page.get_by_text("Diffusion MRI", exact=True).wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_text("Resting-state fMRI", exact=True).wait_for(
        timeout=10_000, state="attached"
    )
    page.get_by_text("TR 0.8 s and 480 volumes", exact=False).wait_for(timeout=10_000)
    page.get_by_role("button", name="Download protocol as CSV").wait_for(timeout=10_000)
