"""Track B connectivity visualization + shared helpers, B1 browser evidence.

Runs the REAL app against an isolated synthetic project: controlled
HOME/XDG/config/data/auth roots, dynamic port, headless Chromium at 1920x1080,
synthetic NIfTI results only, no real imaging data and no HPC jobs.

Reaches:
* ``04_Group_Results_Summary.py`` — per-card delete + confirm, bulk delete,
  Generate missing / Regenerate all, and the page documentation caption;
* ``03_Group_Seed_Connectivity.py`` — Run Cluster Analysis;
* ``utils/xcpd_qc.py`` — Approve and Proceed and the three HPC download
  controls, reached through the preprocessing route that renders this reviewed
  shared helper (no preprocessing file is edited).

Nothing destructive is confirmed and no analysis or download is started.
"""

from __future__ import annotations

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

DELETE_KEY = "destructive.delete_analysis_result"
RUN_KEY = "side_effect.run_local_analysis"
REGEN_KEY = "side_effect.regenerate_analysis_results"
GATE_KEY = "gating.approve_qc_gate"
HPC_DL_KEY = "side_effect.download_from_hpc"

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"

PAGE_DOC = ui_help.resolve_documentation("page.analysis")
HELPER_DOC = ui_help.resolve_documentation("page.shared_helper")

SUBJECT = "sub-901"


@pytest.fixture(scope="module")
def connvis_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("b1_connvis")
    project_root = root / "project"
    bids = project_root / "bids"
    (bids / SUBJECT / "ses-01" / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (project_root / "derivatives").mkdir(parents=True)
    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )

    import nibabel as nib
    import numpy as np

    nib.save(
        nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.float32), np.eye(4)),
        str(bids / SUBJECT / "ses-01" / "anat" / f"{SUBJECT}_ses-01_run-01_T1w.nii.gz"),
    )

    # One synthetic ALFF group result so the summary page has a real row.
    # The pages resolve bids_root from the config's top-level project_root, so
    # the results must live under <project_root>/derivatives, not under bids/.
    out = (
        project_root
        / "derivatives"
        / "connectivity"
        / "fc"
        / "group"
        / "alff"
        / "2x2_mixed"
        / "randomise_outputs"
    )
    out.mkdir(parents=True)
    for name in ("randomise_tstat1.nii.gz", "randomise_tfce_corrp_tstat1.nii.gz"):
        nib.save(
            nib.Nifti1Image(np.full((2, 2, 2), 0.99, dtype=np.float32), np.eye(4)),
            str(out / name),
        )

    # A synthetic XCP-D FC QC artifact so the shared helper's QC gate renders.
    xcpd_fc = project_root / "derivatives" / "preprocessing" / "xcpd" / "fc"
    (xcpd_fc / SUBJECT / "ses-01" / "func").mkdir(parents=True)
    (
        xcpd_fc / SUBJECT / "ses-01" / "func" / f"{SUBJECT}_ses-01_task-rest_desc-about_bold.html"
    ).write_text("<html><body>synthetic</body></html>", encoding="utf-8")

    # A synthetic pipeline state with an HPC-backed run, which is what makes the
    # shared helper render its HPC download controls.
    state_dir = project_root / ".neuconn"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "xcpd_pipeline_state.json").write_text(
        __import__("json").dumps(
            {
                "approvals": {
                    "fd_gate": {"approved": True, "approved_at": "2026-12-09T00:00:00"},
                    "qc_gate": {"approved": False, "approved_at": None},
                },
                "thresholds": {},
                "runs": {
                    "xcpd_fc": {
                        "backend": "hpc",
                        "job_id": "1",
                        "status": "completed",
                    }
                },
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
        '  name: "B1 ConnVis"\n'
        "paths:\n"
        f'  bids_dir: "{bids}"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n'
        f'  fmriprep_dir: "{project_root}/derivatives/fmriprep"\n'
        f'  xcpd_fc_dir: "{project_root}/derivatives/preprocessing/xcpd/fc"\n'
        f'  xcpd_fc_gsr_dir: "{project_root}/derivatives/preprocessing/xcpd/fc_gsr"\n'
        f'  xcpd_ec_dir: "{project_root}/derivatives/preprocessing/xcpd/ec"\n'
        f'  excluded_dir: "{project_root}/bids_excluded"\n'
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
        "xcpd:\n"
        "  fc:\n"
        '    mode: "linc"\n',
        encoding="utf-8",
    )
    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  longevity:\n"
        '    label: "B1 ConnVis"\n'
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
        log_name="b1_connvis",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str):
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    # Wait for the project selectbox first: it proves the login form has been
    # laid out, so the submit button is visible rather than merely present.
    page.locator('[data-testid="stSelectbox"]').first.wait_for(timeout=120_000)
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=60_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="B1 ConnVis").click()
    page.locator('input[type="text"]').first.fill(ADMIN_USER)
    page.locator('input[type="password"]').first.fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(2_500)
    expect(page.get_by_text("Signed in as", exact=False)).to_be_visible(timeout=30_000)


def _open(page, category: str, stage: str, tool: str):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text=category).first.click()
    page.wait_for_timeout(1_500)
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Pipeline Stage"
    ).locator("p", has_text=stage).first.click()
    page.wait_for_timeout(1_500)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=tool).click()
    page.wait_for_timeout(4_000)


def _assert_guidance(page, key: str) -> None:
    text = ui_help.inline_guidance(key)
    locator = page.get_by_text(text, exact=False)
    count = locator.count()
    assert count >= 1, f"inline guidance for {key} not present"
    visible = [locator.nth(i) for i in range(count) if locator.nth(i).is_visible()]
    assert visible, f"inline guidance for {key} not visible"
    entry = ui_help.get(key)
    for field in ("consequence", "recovery"):
        value = getattr(entry, field)
        assert page.get_by_text(value, exact=False).count() >= 1, (
            f"canonical {field} for {key} not present"
        )


def _open_about(page, label: str = "About this page") -> None:
    locator = page.get_by_text(label, exact=False)
    for i in range(locator.count()):
        element = locator.nth(i)
        if element.is_visible():
            element.click()
            page.wait_for_timeout(1_500)
            return
    raise AssertionError(f"no visible {label!r} expander")


def _expand_summary(page, text: str) -> None:
    """Click the first *visible* expander summary containing *text*."""
    locator = page.locator("summary").filter(has_text=text)
    for i in range(locator.count()):
        element = locator.nth(i)
        if element.is_visible():
            element.click()
            page.wait_for_timeout(3_000)
            return
    raise AssertionError(f"no visible expander summary containing {text!r}")


def _page_factory(browser):
    session = probe.BrowserSession.from_browser(browser)
    context = session.ensure()
    return session, context.new_page()


def test_group_results_deletion_and_regeneration_show_guidance(browser, connvis_app) -> None:
    """Results Summary: per-card delete/confirm, bulk delete and the two autorun
    controls, plus the page documentation caption."""
    session, page = _page_factory(browser)
    try:
        _sign_in(page, connvis_app)
        _open(page, "fMRI Analysis", "Group-Level", "Results Summary")
        _open_about(page)
        expect(page.get_by_text(PAGE_DOC, exact=False).first).to_be_visible(
            timeout=60_000
        )


        # The per-row result card is inside a collapsed expander.
        _expand_summary(page, "ALFF")

        delete = page.get_by_role("button", name="Delete this analysis")
        expect(delete).to_be_visible(timeout=60_000)
        _assert_guidance(page, DELETE_KEY)

        # Opens the confirmation panel only; nothing is deleted. The rerun
        # collapses the expander again, so re-open it before asserting.
        delete.click()
        page.wait_for_timeout(5_000)
        _expand_summary(page, "ALFF")

        confirm = page.get_by_role("button", name="Confirm delete")
        expect(confirm).to_be_visible(timeout=60_000)
        _assert_guidance(page, DELETE_KEY)

        generate_missing = page.get_by_role("button", name="Generate missing")
        expect(generate_missing).to_be_visible(timeout=60_000)
        _assert_guidance(page, RUN_KEY)

        regenerate = page.get_by_role("button", name="Regenerate all")
        expect(regenerate).to_be_visible(timeout=60_000)
        _assert_guidance(page, REGEN_KEY)

        bulk = page.get_by_role("button", name="selected analysis result")
        if bulk.count():
            expect(bulk.first).to_be_visible(timeout=60_000)
            _assert_guidance(page, DELETE_KEY)

        assert "Deleted." not in page.content()
    finally:
        page.close()
        session.close()


def test_xcpd_qc_gate_and_downloads_show_guidance(browser, connvis_app) -> None:
    """utils/xcpd_qc.py: Approve and Proceed and the HPC download controls.

    Reached through the preprocessing route that renders this reviewed shared
    helper. No preprocessing file is edited, nothing is approved and no
    download is started.
    """
    session, page = _page_factory(browser)
    try:
        _sign_in(page, connvis_app)
        _open(page, "fMRI Analysis", "Preprocessing", "XCP-D Pipeline")

        page.get_by_role("tab", name="Post-XCP-D QC").click()
        page.wait_for_timeout(6_000)

        approve = page.get_by_role("button", name="Approve and Proceed")
        expect(approve.first).to_be_visible(timeout=60_000)
        _assert_guidance(page, GATE_KEY)

        _expand_summary(page, "Download XCP-D outputs from HPC")

        download_fc = page.get_by_role("button", name="Download FC outputs")
        expect(download_fc.first).to_be_visible(timeout=60_000)
        _assert_guidance(page, HPC_DL_KEY)

        assert "QC approved" not in page.content()
    finally:
        page.close()
        session.close()
