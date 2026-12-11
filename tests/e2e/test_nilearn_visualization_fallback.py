"""Guarded nilearn visualisation fallback — production-browser evidence.

Runs the **real** Group Results Viewer page against an isolated synthetic
project containing tiny synthetic randomise group results (Seed FC and ALFF).

Two launch-time states are covered, with **no production test hook**:

1. ``nilearn`` blocked — an isolated ``nilearn`` stub package that raises
   ``ImportError`` is placed first on ``PYTHONPATH`` for the server process
   only.  The page must still show its existing visualisation-unavailable
   warning **and** still offer ``🔍 Run Cluster Analysis``.
2. ``nilearn`` available — the normal path must still render the stat-map PNG
   and the interactive viewer, with no fallback warning.

The synthetic server runs with a redirected ``HOME``, so user site-packages is
not on its ``sys.path``.  Both servers therefore receive the directory that
really provides ``nilearn`` on ``PYTHONPATH``; the blocked server gets the stub
directory **first**.  The only difference between the two servers is that stub,
so the comparison is controlled — without it, "blocked" would have been an
artefact of the isolated environment rather than of the stub.

No real data, no HPC, no real analysis click and no non-local request of any
kind.  Screenshots on failure follow the shared lane policy.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from tests.e2e import conftest as cf  # noqa: E402

APP = REPO_ROOT / "neuconn_app" / "app.py"
pytestmark = pytest.mark.slow

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"
PROJECT_ID = "longevity"
PROJECT_LABEL = "Nilearn Fallback"

SUBJECT = "sub-901"
SESSION = "ses-01"
PIPELINE = "fc"
MEASURE = "pearson"
SEED_DIR = "sphere--46_16_32_r6"

INTERACTIVE_FALLBACK_WARNING = "Could not render interactive t-stat map."
CLUSTER_BUTTON = "Run Cluster Analysis"

#: Populated by :func:`_record_external_request` for the current page.
EXTERNAL_REQUESTS: list[str] = []

_LOCAL_PREFIXES = (
    "http://127.0.0.1",
    "http://localhost",
    "data:",
    "blob:",
    "about:",
)


def _record_external_request(request) -> None:
    url = request.url
    if not url.startswith(_LOCAL_PREFIXES):
        EXTERNAL_REQUESTS.append(url)


def _assert_no_external_requests() -> None:
    assert EXTERNAL_REQUESTS == [], (
        f"unexpected non-local request(s): {EXTERNAL_REQUESTS[:5]}"
    )


# ---------------------------------------------------------------------------
# Synthetic project
# ---------------------------------------------------------------------------


def _write_nifti(path: Path, fill: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    affine = np.eye(4)
    affine[0, 0] = affine[1, 1] = affine[2, 2] = 4.0
    data = np.zeros((10, 10, 10), dtype=np.float32)
    data[3:7, 3:7, 3:7] = fill
    nib.save(nib.Nifti1Image(data, affine), str(path))


def _write_group_results(project_root: Path) -> None:
    seed_out = (
        project_root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / "group"
        / "seed"
        / SEED_DIR
        / f"measure-{MEASURE}"
        / "2x2_mixed"
        / "randomise_outputs"
    )
    _write_nifti(seed_out / "randomise_tstat1.nii.gz", 5.0)
    _write_nifti(seed_out / "randomise_tfce_corrp_tstat1.nii.gz", 0.99)

    alff_out = (
        project_root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / "group"
        / "alff"
        / "2x2_mixed"
        / "randomise_outputs"
    )
    _write_nifti(alff_out / "randomise_tstat1.nii.gz", 5.0)
    _write_nifti(alff_out / "randomise_tfce_corrp_tstat1.nii.gz", 0.99)


def _build_project(root: Path) -> tuple[Path, Path]:
    """Create the synthetic project; return (config path, registry path)."""
    project_root = root / "project"
    bids = project_root / "bids"
    (bids / SUBJECT / SESSION / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )
    _write_group_results(project_root)

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        f'  name: "{PROJECT_LABEL}"\n'
        "paths:\n"
        f'  bids_dir: "{bids}"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n'
        f'  fmriprep_dir: "{project_root}/derivatives/fmriprep"\n'
        f'  excluded_dir: "{project_root}/bids_excluded"\n',
        encoding="utf-8",
    )
    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        f"  {PROJECT_ID}:\n"
        f'    label: "{PROJECT_LABEL}"\n'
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
            projects=[PROJECT_ID],
        )
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)
        os.environ.pop("NEUCONN_ACTIVE_PROJECT", None)

    return config, registry


def _real_nilearn_site_dir() -> str:
    """Directory that actually provides ``nilearn`` in *this* interpreter.

    The synthetic server runs with a redirected ``HOME``, so user
    site-packages is not on its ``sys.path``.  Both servers therefore get that
    directory on ``PYTHONPATH``; the blocked server additionally gets the stub
    directory **first**, so the stub — and nothing else — is what makes nilearn
    unavailable.  The path is derived at runtime, never hardcoded.
    """
    try:
        import nilearn
    except ImportError:  # pragma: no cover - environment without nilearn
        pytest.skip(
            "nilearn is not importable in the test process, so neither the "
            "blocked nor the available browser state can be established as a "
            "controlled comparison"
        )
    return str(Path(nilearn.__file__).resolve().parent.parent)


def _write_nilearn_block_stub(root: Path) -> Path:
    """An isolated ``nilearn`` package that raises ``ImportError`` on import."""
    stub_root = root / "nilearn_block"
    package = stub_root / "nilearn"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(
        '"""Import-blocking stub used only by the E2E lane."""\n'
        "\n"
        "raise ImportError(\n"
        '    "No module named \'nilearn\' (blocked by the E2E fallback lane)"\n'
        ")\n",
        encoding="utf-8",
    )
    return stub_root


def _server(root: Path, registry: Path, *, block_nilearn: bool, log_name: str):
    real_site = _real_nilearn_site_dir()
    overrides = {
        "NEUCONN_PROJECTS_CONFIG": str(registry),
        "NEUCONN_ACTIVE_PROJECT": PROJECT_ID,
    }
    if block_nilearn:
        stub_root = _write_nilearn_block_stub(root)
        overrides["PYTHONPATH"] = os.pathsep.join([str(stub_root), real_site])
    else:
        overrides["PYTHONPATH"] = real_site
    return cf.synthetic_streamlit_server(
        APP, root, log_name=log_name, env_overrides=overrides, cwd=REPO_ROOT
    )


@pytest.fixture(scope="module")
def blocked_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("nilearn_fallback_blocked")
    _, registry = _build_project(root)
    with _server(root, registry, block_nilearn=True, log_name="nilearn_blocked") as url:
        yield url


@pytest.fixture(scope="module")
def available_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("nilearn_fallback_available")
    _, registry = _build_project(root)
    with _server(
        root, registry, block_nilearn=False, log_name="nilearn_available"
    ) as url:
        yield url


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def _sign_in(page, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    page.locator('[data-testid="stSelectbox"]').first.wait_for(timeout=120_000)
    page.get_by_role("button", name="Sign in").wait_for(timeout=60_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name=PROJECT_LABEL).click()
    page.locator('input[type="text"]').first.fill(ADMIN_USER)
    page.locator('input[type="password"]').first.fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(3_000)
    expect(page.get_by_text("Signed in as", exact=False)).to_be_visible(timeout=60_000)


def _open_group_results_viewer(page) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text="fMRI Analysis").first.click()
    page.wait_for_timeout(2_000)
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Pipeline Stage"
    ).locator("p", has_text="Group-Level").first.click()
    page.wait_for_timeout(2_000)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Group Results Viewer").click()
    page.wait_for_timeout(6_000)


def _open_viewer_tab(page) -> None:
    page.get_by_role("tab", name=re.compile("Viewer")).first.click()
    page.wait_for_timeout(5_000)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_group_results_still_offers_cluster_analysis_with_nilearn_blocked(
    page, blocked_app
) -> None:
    """nilearn unavailable at launch: warning shown, cluster controls reachable."""
    EXTERNAL_REQUESTS.clear()
    page.on("request", _record_external_request)
    try:
        _sign_in(page, blocked_app)
        _open_group_results_viewer(page)
        _open_viewer_tab(page)

        expect(page.get_by_text("Group Results Viewer", exact=False).first).to_be_visible(
            timeout=60_000
        )

        # The existing visualisation-unavailable warning is shown.
        expect(
            page.get_by_text(INTERACTIVE_FALLBACK_WARNING, exact=False).first
        ).to_be_visible(timeout=60_000)

        # The page still reaches and exposes its cluster control.
        cluster_button = page.get_by_role("button", name=re.compile(CLUSTER_BUTTON)).first
        expect(cluster_button).to_be_visible(timeout=60_000)

        # No map was rendered and no interactive viewer was injected.
        assert page.locator("img").count() == 0
        assert page.locator("iframe").count() == 0

        # No analysis was run and nothing external was requested.
        body = page.locator("body").inner_text()
        assert "Cluster analysis error" not in body
        _assert_no_external_requests()
    finally:
        page.remove_listener("request", _record_external_request)


def test_group_results_renders_maps_when_nilearn_is_available(page, available_app) -> None:
    """Normal path: the stat map and the interactive viewer really render."""
    EXTERNAL_REQUESTS.clear()
    page.on("request", _record_external_request)
    try:
        _sign_in(page, available_app)
        _open_group_results_viewer(page)
        _open_viewer_tab(page)

        expect(page.get_by_text("Group Results Viewer", exact=False).first).to_be_visible(
            timeout=60_000
        )

        cluster_button = page.get_by_role("button", name=re.compile(CLUSTER_BUTTON)).first
        expect(cluster_button).to_be_visible(timeout=60_000)

        # The corrected-p PNG and the interactive nilearn viewer both rendered.
        expect(page.locator("img").first).to_be_visible(timeout=120_000)
        assert page.locator("iframe").count() >= 1

        body = page.locator("body").inner_text()
        assert INTERACTIVE_FALLBACK_WARNING not in body
        _assert_no_external_requests()
    finally:
        page.remove_listener("request", _record_external_request)
