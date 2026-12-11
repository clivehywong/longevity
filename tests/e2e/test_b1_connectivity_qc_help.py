"""Track B connectivity+QC B1 production browser evidence.

Runs the REAL app against an isolated synthetic project (controlled
HOME/XDG/config/data/auth roots, dynamic port, no real HPC or imaging data) and
proves canonical help + inline guidance on representative in-scope controls:

* subject metadata (General QC -> Subject Data),
* exclusion / restore (General QC -> Anatomical -> Mark/Exclude),
* submission (fMRI Analysis -> Subject-Level -> Submit Network Connectivity).

Every control is reached with **explicit synthetic state** written through the
project's own conventions:

* ``bids/participants.tsv`` is a valid participants table;
* a synthetic anatomical scan plus a QC-failed record written with
  ``utils.qc_database.update_qc_status`` (the real QC database convention);
* minimal synthetic XCP-D outputs under
  ``derivatives/preprocessing/xcpd/fc/sub-901/ses-01/func`` so real XCP-D
  discovery finds a subject, a session and an atlas.

No real HPC submission is ever performed: the submission workflow is exercised
through its dry-run path only. No test skips.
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
from tests.ui_inventory import a1_native_probe as probe  # noqa: E402

APP = REPO_ROOT / "neuconn_app" / "app.py"
pytestmark = pytest.mark.slow

SUBMIT_KEY = "side_effect.submit_hpc_job"
EXCLUDE_KEY = "destructive.move_to_excluded"
SUBJECT_KEY = "side_effect.update_participants_metadata"

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"
RA_USER = "reviewer"
RA_PASSWORD = "reviewer-password-123"

#: Synthetic subject/session/run/modality used for every control below.
SUBJECT = "sub-901"
SESSION = "ses-01"
RUN = "run-01"
MODALITY = "T1w"

#: The exact canonical inline text that must be visible for each key.
GUIDANCE = {
    SUBMIT_KEY: ui_help.inline_guidance(SUBMIT_KEY),
    EXCLUDE_KEY: ui_help.inline_guidance(EXCLUDE_KEY),
    SUBJECT_KEY: ui_help.inline_guidance(SUBJECT_KEY),
}


@pytest.fixture(scope="module")
def qc_app(tmp_path_factory):
    """Isolated synthetic project with BIDS, a QC failure and XCP-D outputs."""
    root = tmp_path_factory.mktemp("b1_conn_qc")
    project_root = root / "project"
    bids = project_root / "bids"
    anat = bids / SUBJECT / SESSION / "anat"
    anat.mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (project_root / "bids_excluded").mkdir(parents=True)

    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )

    import nibabel as nib
    import numpy as np

    nib.save(
        nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)),
        str(anat / f"{SUBJECT}_{SESSION}_{RUN}_{MODALITY}.nii.gz"),
    )

    # Minimal synthetic XCP-D outputs so the submission page's real discovery
    # finds a subject, a session and an atlas.  Nothing is executed remotely.
    func = (
        project_root
        / "derivatives"
        / "preprocessing"
        / "xcpd"
        / "fc"
        / SUBJECT
        / SESSION
        / "func"
    )
    func.mkdir(parents=True)
    (func / "sub-901_ses-01_task-rest_motion.tsv").write_text(
        "framewise_displacement\n0.1\n", encoding="utf-8"
    )
    (
        func
        / (
            f"{SUBJECT}_{SESSION}_task-rest_space-MNI152NLin6Asym"
            "_atlas-4S256Parcels_stat-mean_timeseries.tsv"
        )
    ).write_text("region_1\tregion_2\n0.1\t0.2\n", encoding="utf-8")

    # QC database with one failed scan so the exclusion workflow renders.
    qc_dir = project_root / "derivatives" / "qc"
    qc_dir.mkdir(parents=True, exist_ok=True)
    (qc_dir / "qc_status.json").write_text(
        json.dumps(
            {
                "sub-901_ses-01_run-01_T1w": {
                    "status": "Fail",
                    "notes": "Synthetic failure for B1 evidence",
                    "timestamp": "2026-01-01T00:00:00",
                    "reviewer": "synthetic",
                }
            }
        ),
        encoding="utf-8",
    )

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "B1 Conn QC"\n'
        "paths:\n"
        f'  bids_dir: "{bids}"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n'
        f'  excluded_dir: "{project_root}/bids_excluded"\n',
        encoding="utf-8",
    )
    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  longevity:\n"
        '    label: "B1 Conn QC"\n'
        f'    root: "{project_root}"\n'
        f'    config: "{config}"\n'
        f'    bids_dir: "{bids}"\n'
        f'    dicom_dir: "{project_root}/dicom"\n'
        f'    ingest_dir: "{project_root}/.neuconn/ingest"\n'
        f'    archive_dir: "{project_root}/.neuconn/dicom_archive"\n'
        '    roles: ["admin", "ra"]\n'
        '    expected_sessions: ["ses-01"]\n'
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
        from utils.qc_database import update_qc_status

        auth = auth_settings()
        create_user(auth, ADMIN_USER, ADMIN_PASSWORD, role="admin", projects=["longevity"])
        create_user(auth, RA_USER, RA_PASSWORD, role="ra", projects=["longevity"])

        # A real QC-failed record, written through the project's own QC database
        # convention, so the exclusion manager has a genuine candidate scan.
        update_qc_status(
            bids,
            SUBJECT,
            SESSION,
            RUN,
            MODALITY,
            "Fail",
            notes="Synthetic motion artefact",
            reviewer="e2e",
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)
        os.environ.pop("NEUCONN_ACTIVE_PROJECT", None)

    # The synthetic QC record must be readable by the app's own loader.
    from utils.qc_database import get_qc_database_path, load_qc_database

    qc_path = get_qc_database_path(bids)
    assert qc_path.is_file(), f"QC database was not written: {qc_path}"
    qc_db = load_qc_database(bids)
    assert f"{SUBJECT}_{SESSION}_{RUN}_{MODALITY}" in qc_db, qc_db
    assert json.loads(qc_path.read_text(encoding="utf-8")), "QC database is empty"

    with cf.synthetic_streamlit_server(
        APP,
        root,
        log_name="b1_conn_qc",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str, username: str = ADMIN_USER, password: str = ADMIN_PASSWORD):
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="B1 Conn QC").click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(2_500)
    expect(page.get_by_text(f"Signed in as", exact=False)).to_be_visible(timeout=30_000)


def _open_category(page, category: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text=category).first.click()
    page.wait_for_timeout(1_200)


def _open_modality(page, modality: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Modality"
    ).locator("p", has_text=modality).first.click()
    page.wait_for_timeout(1_200)


def _open_tool(page, tool: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=tool).click()
    page.wait_for_timeout(2_000)


def _assert_guidance(page, key: str) -> None:
    """The exact canonical consequence+recovery text must be visible inline."""
    text = GUIDANCE[key]
    locator = page.get_by_text(text, exact=False)
    assert locator.count() >= 1, f"inline guidance for {key} not present"
    assert locator.first.is_visible(), f"inline guidance for {key} not visible"

    entry = ui_help.get(key)
    for field in ("consequence", "recovery"):
        value = getattr(entry, field)
        assert page.get_by_text(value, exact=False).count() >= 1, (
            f"canonical {field} for {key} not present"
        )


def _page_factory(browser):
    session = probe.BrowserSession.from_browser(browser)
    context = session.ensure()
    page = context.new_page()
    return session, page


def test_subject_metadata_control_shows_guidance(browser, qc_app) -> None:
    """Subject Data page: the real save control and its canonical guidance."""
    session, page = _page_factory(browser)
    try:
        _sign_in(page, qc_app)
        _open_category(page, "Data QC")
        _open_modality(page, "Subject Data")

        # The valid synthetic participants table is loaded by the real page.
        expect(page.get_by_role("heading", name="Participant metadata")).to_be_visible(
            timeout=30_000
        )
        expect(page.get_by_text("Total subjects", exact=False).first).to_be_visible(
            timeout=30_000
        )
        expect(page.get_by_text("Target file:", exact=False).first).to_be_visible(
            timeout=30_000
        )

        save = page.get_by_role("button", name="Save to participants.tsv")
        expect(save).to_be_visible(timeout=30_000)
        assert save.is_enabled(), "administrator save control must be enabled"

        _assert_guidance(page, SUBJECT_KEY)
    finally:
        page.close()
        session.close()


def test_exclusion_control_shows_guidance(browser, qc_app) -> None:
    """Anatomical -> Mark/Exclude: guidance for moving scans to excluded.

    Signed in as an RA, so the destructive control is rendered **disabled**.
    The canonical consequence + recovery must already be visible before the
    control could ever be enabled.
    """
    session, page = _page_factory(browser)
    try:
        _sign_in(page, qc_app, RA_USER, RA_PASSWORD)
        _open_category(page, "Data QC")
        _open_modality(page, "Anatomical")
        _open_tool(page, "Mark/Exclude")

        # The synthetic QC-failed scan is a real exclusion candidate.
        expect(page.get_by_role("heading", name="Images Marked as Failed")).to_be_visible(
            timeout=30_000
        )
        expect(page.get_by_text(SUBJECT, exact=False).first).to_be_visible(timeout=30_000)
        expect(page.get_by_text("Synthetic motion artefact", exact=False)).to_be_visible(
            timeout=30_000
        )

        move = page.get_by_role("button", name="Move Selected to Excluded")
        expect(move).to_be_visible(timeout=30_000)
        assert not move.is_enabled(), (
            "an RA must not be able to move scans to excluded"
        )

        _assert_guidance(page, EXCLUDE_KEY)
    finally:
        page.close()
        session.close()


def test_submission_disabled_action_shows_guidance(browser, qc_app) -> None:
    """Connectivity submission: the real Submit action and its guidance.

    Only the dry-run path is exercised; no scheduler job is ever submitted.
    """
    session, page = _page_factory(browser)
    try:
        _sign_in(page, qc_app)
        _open_category(page, "fMRI Analysis")
        sidebar = page.locator('[data-testid="stSidebar"]')
        sidebar.locator('[data-testid="stRadio"]').filter(
            has_text="Pipeline Stage"
        ).locator("p", has_text="Subject-Level").first.click()
        page.wait_for_timeout(1_500)
        _open_tool(page, "Submit Network Connectivity")

        # Real XCP-D discovery found the synthetic subject/session/atlas.
        expect(
            page.get_by_role("heading", name="Submit Network Connectivity")
        ).to_be_visible(timeout=30_000)
        expect(page.get_by_text("4S256Parcels", exact=False).first).to_be_visible(
            timeout=30_000
        )

        submit = page.get_by_role("button", name="Submit")
        expect(submit).to_be_visible(timeout=30_000)

        _assert_guidance(page, SUBMIT_KEY)

        # Dry-run only: builds the command without submitting anything.
        page.get_by_role("button", name="Dry-run").click()
        expect(page.get_by_text("Dry-run command built (not submitted).")).to_be_visible(
            timeout=30_000
        )
        assert "Submitted!" not in page.content(), "no scheduler job may be submitted"
    finally:
        page.close()
        session.close()
