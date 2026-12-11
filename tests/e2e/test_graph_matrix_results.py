"""Stage B graph/network integration — Matrix Results, production browser evidence.

Runs the **real** Group Results Viewer page against an isolated synthetic
project that contains synthetic canonical NETWORK group-matrix runs
(``tstat.tsv`` / ``pcorr.tsv`` / ``significant_edges.tsv`` / ``report.json`` /
``components.tsv``).  Verifies that the third "Matrix Results" tab discovers
the runs, renders the masked t-statistic figure with ``st.plotly_chart`` only,
shows the backend metadata / significant edges / NBS components, offers the
filtered-edge CSV export, and makes **no** non-local request of any kind.

No real data, no HPC, no iframe and no external request.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pandas as pd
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

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"

SUBJECT = "sub-901"
SESSION = "ses-01"
PIPELINE = "fc"
MEASURE = "pearson"
CONTRAST = "ses-02_minus_ses-01"

LABELS = [
    "LH_Vis_1",
    "LH_Vis_2",
    "LH_SomMot_1",
    "LH_SomMot_2",
    "LH_DMN_1",
    "LH_DMN_2",
]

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


def _write_run(
    project_root: Path,
    atlas: str,
    method: str,
    *,
    with_components: bool,
) -> Path:
    """Write one synthetic canonical network run under the project root."""
    run_dir = (
        project_root
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / "group"
        / "network"
        / f"atlas-{atlas}"
        / f"measure-{MEASURE}"
        / CONTRAST
        / method
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    n = len(LABELS)
    tstat = [
        [0.00, 4.20, 0.30, 0.10, 0.05, 0.02],
        [4.20, 0.00, 0.25, 0.12, 0.04, 0.01],
        [0.30, 0.25, 0.00, -3.40, 0.10, 0.06],
        [0.10, 0.12, -3.40, 0.00, 0.08, 0.05],
        [0.05, 0.04, 0.10, 0.08, 0.00, 0.60],
        [0.02, 0.01, 0.06, 0.05, 0.60, 0.00],
    ]
    pcorr = [[1.0] * n for _ in range(n)]
    pcorr[0][1] = pcorr[1][0] = 0.001
    pcorr[2][3] = pcorr[3][2] = 0.010

    pd.DataFrame(tstat, index=LABELS, columns=LABELS).to_csv(
        run_dir / "tstat.tsv", sep="\t"
    )
    pd.DataFrame(pcorr, index=LABELS, columns=LABELS).to_csv(
        run_dir / "pcorr.tsv", sep="\t"
    )

    rows = []
    for i in range(n):
        for j in range(i + 1, n):
            rows.append(
                {
                    "parcel_i": LABELS[i],
                    "parcel_j": LABELS[j],
                    "t": tstat[i][j],
                    "p_corr": pcorr[i][j],
                    # Backend decision: only the two strong edges are significant.
                    "sig": (i, j) in {(0, 1), (2, 3)},
                }
            )
    pd.DataFrame(rows).to_csv(
        run_dir / "significant_edges.tsv", sep="\t", index=False
    )

    (run_dir / "report.json").write_text(
        json.dumps(
            {
                "method": method,
                "contrast": CONTRAST,
                "measure": MEASURE,
                "kind": "network",
                "atlas": atlas,
                "n_subjects": 12,
                "n_parcels": n,
                "alpha": 0.05,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    if with_components:
        pd.DataFrame(
            [
                {
                    "component_id": 0,
                    "size": 1,
                    "p": 0.004,
                    "member_edges": "[(0, 1)]",
                }
            ]
        ).to_csv(run_dir / "components.tsv", sep="\t", index=False)

    return run_dir


@pytest.fixture(scope="module")
def matrix_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("graph_matrix_results")
    project_root = root / "project"
    bids = project_root / "bids"
    (bids / SUBJECT / SESSION / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )

    _write_run(project_root, "4S256Parcels", "nbs", with_components=True)
    _write_run(project_root, "Schaefer400", "paired_t_fdr", with_components=False)

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "Matrix Results"\n'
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
        "  longevity:\n"
        '    label: "Matrix Results"\n'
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
        log_name="graph_matrix_results",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    page.locator('[data-testid="stSelectbox"]').first.wait_for(timeout=120_000)
    page.get_by_role("button", name="Sign in").wait_for(timeout=60_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Matrix Results").click()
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


def _open_matrix_tab(page) -> None:
    page.get_by_role("tab", name=re.compile("Matrix Results")).first.click()
    page.wait_for_timeout(4_000)


def _page_factory(browser):
    session = probe.BrowserSession.from_browser(browser)
    context = session.ensure()
    page = context.new_page()
    page.on("request", _record_external_request)
    return session, page


def test_matrix_results_tab_renders_a_synthetic_canonical_run(browser, matrix_app) -> None:
    EXTERNAL_REQUESTS.clear()
    session, page = _page_factory(browser)
    try:
        _sign_in(page, matrix_app)
        _open_group_results_viewer(page)
        _open_matrix_tab(page)

        expect(page.get_by_text("Group Results Viewer", exact=False).first).to_be_visible(
            timeout=60_000
        )

        # The run selector exists and both synthetic runs were discovered.
        expect(page.get_by_text("Matrix run", exact=True).first).to_be_visible(
            timeout=60_000
        )
        body = page.locator("body").inner_text()
        assert "4S256Parcels" in body

        selector = (
            page.locator('[data-testid="stSelectbox"]')
            .filter(has_text="Matrix run")
            .first
        )

        # Opening the selector must reveal the second, distinct run.
        selector.click()
        expect(page.get_by_role("option", name=re.compile("Schaefer400")).first).to_be_visible(
            timeout=30_000
        )
        page.keyboard.press("Escape")
        page.wait_for_timeout(1_500)

        # Canonical help on the new control.
        widget = selector
        icon = widget.locator('[data-testid="stTooltipHoverTarget"]').first
        icon.hover()
        page.wait_for_timeout(1_500)
        assert ui_help.resolve_tooltip("control.select_analysis_item") in page.locator(
            "body"
        ).inner_text()

        # Backend metadata, significant edges and NBS components are shown.
        page.get_by_text("Run metadata (report.json)", exact=False).first.click()
        page.wait_for_timeout(2_000)
        body = page.locator("body").inner_text()
        assert "n_subjects" in body or "n_parcels" in body

        assert "Significant edges" in page.locator("body").inner_text()
        assert "NBS components" in page.locator("body").inner_text()

        # A plotly figure exists, no iframe was introduced, and no non-local
        # request of any kind was made.
        assert page.locator(".js-plotly-plot").count() >= 1
        assert page.locator("iframe").count() == 0
        _assert_no_external_requests()
    finally:
        page.close()
        session.close()


def test_matrix_results_offers_the_filtered_edge_csv_export(browser, matrix_app) -> None:
    EXTERNAL_REQUESTS.clear()
    session, page = _page_factory(browser)
    try:
        _sign_in(page, matrix_app)
        _open_group_results_viewer(page)
        _open_matrix_tab(page)

        download_button = (
            page.locator('[data-testid="stDownloadButton"]')
            .filter(has_text="significant edges")
            .first
        )
        expect(download_button).to_be_visible(timeout=60_000)

        icon = download_button.locator('[data-testid="stTooltipHoverTarget"]').first
        icon.hover()
        page.wait_for_timeout(1_500)
        assert ui_help.resolve_tooltip("side_effect.download_to_local") in page.locator(
            "body"
        ).inner_text()

        # Switching to the second discovered run must not collapse or error.
        selector = (
            page.locator('[data-testid="stSelectbox"]')
            .filter(has_text="Matrix run")
            .first
        )
        selector.click()
        page.get_by_role("option", name=re.compile("Schaefer400")).first.click()
        page.wait_for_timeout(4_000)

        body = page.locator("body").inner_text()
        assert "Schaefer400" in body
        assert page.locator(".js-plotly-plot").count() >= 1
        assert page.locator("iframe").count() == 0
        _assert_no_external_requests()
    finally:
        page.close()
        session.close()
