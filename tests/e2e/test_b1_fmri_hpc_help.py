"""Track B fMRI/HPC preprocessing B1 production browser evidence.

Runs the REAL app against an isolated synthetic project (controlled
HOME/XDG/config/data/auth roots, dynamic port, no real HPC and no real imaging
data) and proves canonical help + inline guidance on representative in-scope
controls:

* fMRIPrep **Submit Job** reached and **disabled**, with its exact canonical
  consequence + recovery already visible before enablement,
* fMRIPrep **Download Results** and **Cancel Job** reached,
* XCP-D **start** and **cleanup** controls reached.

No scheduler job is ever submitted and no remote transfer is ever started: the
HPC host points at a closed local port so every remote attempt fails fast, and
the test never clicks a submit/download/delete control.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from utils import ui_help  # noqa: E402

from tests.e2e import conftest as cf  # noqa: E402

APP = REPO_ROOT / "neuconn_app" / "app.py"
pytestmark = pytest.mark.slow

SUBMIT_KEY = "side_effect.submit_hpc_job"
DOWNLOAD_KEY = "side_effect.download_from_hpc"
CANCEL_KEY = "destructive.cancel_job"
START_KEY = "side_effect.start_pipeline_run"
REMOVE_KEY = "destructive.remove_pipeline_outputs"
REMOTE_KEY = "destructive.remove_remote_files"

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"

SUBJECT = "sub-901"
PAGE_DOC = ui_help.resolve_documentation("page.preprocessing")


@pytest.fixture(scope="module")
def fmri_app(tmp_path_factory):
    """Isolated synthetic project with a reconciled fMRIPrep state and an
    approved FD gate, so every representative control is reachable."""
    root = tmp_path_factory.mktemp("b1_fmri_hpc")
    project_root = root / "project"
    bids = project_root / "bids"
    for session in ("ses-01", "ses-02"):
        (bids / SUBJECT / session / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (project_root / "bids_excluded").mkdir(parents=True)
    (project_root / "fmriprep").mkdir(parents=True)
    (project_root / "derivatives").mkdir(parents=True)

    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )

    import nibabel as nib
    import numpy as np

    for session in ("ses-01", "ses-02"):
        nib.save(
            nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)),
            str(
                bids
                / SUBJECT
                / session
                / "anat"
                / f"{SUBJECT}_{session}_run-01_T1w.nii.gz"
            ),
        )

    state_dir = project_root / ".neuconn"
    state_dir.mkdir(parents=True)
    # A reconciled fMRIPrep workflow state: job_id "reconciled" makes the
    # monitor treat it as local-only, so Cancel Job renders disabled, and
    # current_step "download" makes the download section render.
    (state_dir / "hpc_workflow_state.json").write_text(
        json.dumps(
            {
                "subjects": [SUBJECT],
                "current_step": "download",
                "job_id": "reconciled",
                "job_statuses": [],
                "upload_progress": {},
                "download_progress": {},
                "errors": [],
                "failed_subjects": [],
                "start_time": None,
                "restart_jobs": [],
                "original_script": None,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    # An approved FD gate so the XCP-D Runs tab renders its controls. The
    # approval is rewritten below, once the project configuration exists, so it
    # carries a reviewed record whose payload is exactly what that
    # configuration would run with.
    (state_dir / "xcpd_pipeline_state.json").write_text(
        json.dumps(
            {
                "approvals": {
                    "fd_gate": {"approved": False, "approved_at": None},
                    "qc_gate": {"approved": False, "approved_at": None},
                },
                "thresholds": {},
                "runs": {},
                "log": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "B1 fMRI HPC"\n'
        "paths:\n"
        f'  bids_dir: "{bids}"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n'
        f'  fmriprep_dir: "{project_root}/fmriprep"\n'
        f'  excluded_dir: "{project_root}/bids_excluded"\n'
        f'  xcpd_fc_dir: "{project_root}/derivatives/preprocessing/xcpd/fc"\n'
        f'  xcpd_fc_gsr_dir: "{project_root}/derivatives/preprocessing/xcpd/fc_gsr"\n'
        f'  xcpd_ec_dir: "{project_root}/derivatives/preprocessing/xcpd/ec"\n'
        "hpc:\n"
        "  enabled: true\n"
        '  host: "127.0.0.1"\n'
        '  user: "synthetic"\n'
        "  port: 1\n"
        "  ssh_key: null\n"
        "  remote_paths:\n"
        '    base: "/remote/project"\n'
        '    bids: "${base}/bids"\n'
        '    fmriprep: "${base}/fmriprep"\n'
        '    work: "${base}/work"\n'
        "  singularity_images:\n"
        '    fmriprep: "/remote/images/fmriprep.simg"\n'
        "  slurm:\n"
        '    partition: "shared_cpu"\n'
        "    default_cpus: 8\n"
        '    default_memory: "32GB"\n'
        '    default_time: "24:00:00"\n'
        "    max_concurrent_jobs: 4\n"
        "xcpd:\n"
        "  fc:\n"
        '    mode: "linc"\n'
        "    fd_thresh: 0.5\n"
        "    min_time: 120\n"
        "  fc_gsr:\n"
        '    mode: "linc"\n'
        "  ec:\n"
        '    mode: "linc"\n',
        encoding="utf-8",
    )
    # The run panel is gated on an approval that covers the configured values,
    # so the fixture writes that record from the configuration it just wrote.
    from utils.config import load_config_document
    from utils.xcpd_approval import build_approval_record, current_fd_gate_payload

    document = load_config_document(config)
    (state_dir / "xcpd_pipeline_state.json").write_text(
        json.dumps(
            {
                "approvals": {
                    "fd_gate": build_approval_record(
                        approved_by=ADMIN_USER,
                        approved_role="admin",
                        project_id="longevity",
                        payload=current_fd_gate_payload(document.hydrated),
                        config_path=config,
                        config_sha256_before=document.sha256,
                        config_sha256_after=document.sha256,
                    ),
                    "qc_gate": {"approved": False, "approved_at": None},
                },
                "thresholds": {},
                "runs": {},
                "log": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  longevity:\n"
        '    label: "B1 fMRI HPC"\n'
        f'    root: "{project_root}"\n'
        f'    config: "{config}"\n'
        f'    bids_dir: "{bids}"\n'
        f'    dicom_dir: "{project_root}/dicom"\n'
        f'    ingest_dir: "{project_root}/.neuconn/ingest"\n'
        f'    archive_dir: "{project_root}/.neuconn/dicom_archive"\n'
        '    roles: ["admin", "ra"]\n'
        '    expected_sessions: ["ses-01", "ses-02"]\n'
        "auth:\n"
        f'  users_file: "{project_root}/.neuconn/auth/users.yaml"\n'
        "  session_hours: 8\n"
        "  max_failed_attempts: 5\n"
        "  lockout_minutes: 15\n"
        "  min_password_length: 10\n",
        encoding="utf-8",
    )

    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    os.environ["NEUCONN_ACTIVE_PROJECT"] = "synthetic"
    try:
        from utils.auth import create_user
        from utils.projects import auth_settings

        create_user(
            auth_settings(),
            ADMIN_USER,
            ADMIN_PASSWORD,
            role="admin",
            projects=["longevity"],
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)
        os.environ.pop("NEUCONN_ACTIVE_PROJECT", None)

    with cf.synthetic_streamlit_server(
        APP,
        root,
        log_name="b1_fmri_hpc",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str):
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="B1 fMRI HPC").click()
    page.locator('input[type="text"]').first.fill(ADMIN_USER)
    page.locator('input[type="password"]').first.fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(2_500)
    expect(page.get_by_text("Signed in as", exact=False)).to_be_visible(timeout=30_000)


def _open_preprocessing_tool(page, tool: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text="fMRI Analysis").first.click()
    page.wait_for_timeout(1_500)
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Pipeline Stage"
    ).locator("p", has_text="Preprocessing").first.click()
    page.wait_for_timeout(1_500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=tool).click()
    page.wait_for_timeout(3_000)


def _open_tab(page, name: str):
    page.get_by_role("tab", name=name).click()
    page.wait_for_timeout(2_000)


def _assert_guidance(page, key: str) -> None:
    text = ui_help.inline_guidance(key)
    locator = page.get_by_text(text, exact=False)
    assert locator.count() >= 1, f"inline guidance for {key} not present"
    assert locator.first.is_visible(), f"inline guidance for {key} not visible"
    entry = ui_help.get(key)
    for field in ("consequence", "recovery"):
        value = getattr(entry, field)
        assert page.get_by_text(value, exact=False).count() >= 1, (
            f"canonical {field} for {key} not present"
        )


def _open_about(page) -> None:
    page.get_by_text("About this page", exact=False).first.click()
    page.wait_for_timeout(1_000)
    expect(page.get_by_text(PAGE_DOC, exact=False).first).to_be_visible(timeout=30_000)


def test_fmriprep_disabled_submit_and_download_show_guidance(probe_page, fmri_app) -> None:
    """fMRIPrep Submit: the disabled Submit action and its canonical guidance."""
    session, page = probe_page()
    _sign_in(page, fmri_app)
    _open_preprocessing_tool(page, "fMRIPrep Submit")
    _open_about(page)

    _open_tab(page, "Upload & Submit")
    submit = page.get_by_role("button", name="Submit Job")
    expect(submit).to_be_visible(timeout=30_000)
    assert not submit.is_enabled(), (
        "Submit Job must be disabled: the synthetic state is not at the "
        "submit step, so this is a real pre-enablement state"
    )
    _assert_guidance(page, SUBMIT_KEY)

    _open_tab(page, "Download & Cleanup")
    download = page.get_by_role("button", name="Download Results")
    expect(download).to_be_visible(timeout=30_000)
    _assert_guidance(page, DOWNLOAD_KEY)

    _open_tab(page, "Monitor")
    cancel = page.get_by_role("button", name="Cancel Job")
    expect(cancel).to_be_visible(timeout=30_000)
    assert not cancel.is_enabled(), (
        "Cancel Job must be disabled for a reconciled local-only state"
    )
    _assert_guidance(page, CANCEL_KEY)


def test_xcpd_start_and_cleanup_controls_show_guidance(probe_page, fmri_app) -> None:
    """XCP-D Pipeline: the start control and the cleanup confirmation controls."""
    session, page = probe_page()
    _sign_in(page, fmri_app)
    _open_preprocessing_tool(page, "XCP-D Pipeline")
    _open_about(page)

    _open_tab(page, "XCP-D Runs")

    start = page.get_by_role("button", name="Start FC (no GSR) XCP-D")
    expect(start).to_be_visible(timeout=30_000)
    _assert_guidance(page, START_KEY)

    remove = page.get_by_role("button", name="Remove all XCP-D outputs")
    expect(remove).to_be_visible(timeout=30_000)
    _assert_guidance(page, REMOVE_KEY)

    # Only opens the confirmation panel; nothing is deleted.
    remove.click()
    page.wait_for_timeout(2_500)

    expect(
        page.get_by_text("Are you sure?", exact=False).first
    ).to_be_visible(timeout=30_000)
    also_hpc = page.get_by_role(
        "checkbox", name="Also remove HPC files (work dirs, SLURM scripts, logs)"
    )
    expect(also_hpc).to_be_attached(timeout=30_000)
    expect(
        page.get_by_text("Also remove HPC files", exact=False).first
    ).to_be_visible(timeout=30_000)
    _assert_guidance(page, REMOTE_KEY)

    confirm = page.get_by_role("button", name="Yes, delete")
    expect(confirm).to_be_visible(timeout=30_000)
    _assert_guidance(page, REMOVE_KEY)

    assert "HPC files removed" not in page.content()
    assert "XCP-D outputs removed" not in page.content()
