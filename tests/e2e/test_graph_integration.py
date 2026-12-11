"""Stage A graph/network integration, production browser evidence.

Runs the **real** subject Network Viewer page against an isolated synthetic
project containing a synthetic relmat TSV and the XCP-D discovery tree the page
needs. Verifies that the optional Graph presentation renders with ``st.plotly_chart``
only, that its four new controls carry their own canonical help, and that the
pre-existing selectors and top-edges behaviour are unchanged.

No real data, no HPC, no iframe and no external request.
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

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"

SUBJECT = "sub-901"
SESSION = "ses-01"
PIPELINE = "fc"
ATLAS = "4S256Parcels"
MEASURE = "pearson"

GRAPH_TOOLTIPS = {
    "Graph level": ui_help.resolve_tooltip("control.select_graph_presentation"),
    "Graph edge threshold": ui_help.resolve_tooltip("control.set_graph_edge_threshold"),
    "Graph edge cap": ui_help.resolve_tooltip("control.set_graph_edge_cap"),
    "Graph layout": ui_help.resolve_tooltip("control.select_graph_layout"),
}

#: Synthetic 6-parcel labels shaped like 4S atlas labels so the atlas-aware
#: aggregation produces real network names.
LABELS = [
    "LH_Vis_1",
    "LH_Vis_2",
    "LH_SomMot_1",
    "LH_SomMot_2",
    "LH_DMN_1",
    "LH_DMN_2",
]


@pytest.fixture(scope="module")
def graph_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("graph_integration")
    project_root = root / "project"
    bids = project_root / "bids"
    (bids / SUBJECT / SESSION / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (bids / "participants.tsv").write_text(
        "participant_id\tgroup\tAge\tGender\n"
        f"{SUBJECT}\tControl\t65\tF\n",
        encoding="utf-8",
    )

    # The page's subject/session pickers are driven by XcpdDiscovery, and the
    # page resolves bids_root from paths.bids_dir, so every derivative tree must
    # live under bids/.
    xcpd = (
        bids
        / "derivatives"
        / "preprocessing"
        / "xcpd"
        / PIPELINE
        / SUBJECT
        / SESSION
        / "func"
    )
    xcpd.mkdir(parents=True)
    (
        xcpd
        / f"{SUBJECT}_{SESSION}_task-rest_space-MNI152NLin6Asym_atlas-{ATLAS}_stat-mean_timeseries.tsv"
    ).write_text("region_1\tregion_2\n0.1\t0.2\n", encoding="utf-8")

    # A synthetic symmetric relmat TSV: first column is a row index, the header
    # carries the parcel labels.
    net_dir = (
        bids
        / "derivatives"
        / "connectivity"
        / PIPELINE
        / SUBJECT
        / SESSION
        / "network"
        / f"atlas-{ATLAS}"
    )
    net_dir.mkdir(parents=True)
    values = [
        [1.00, 0.80, 0.20, 0.10, 0.05, 0.02],
        [0.80, 1.00, 0.15, 0.12, 0.04, 0.01],
        [0.20, 0.15, 1.00, 0.70, 0.10, 0.06],
        [0.10, 0.12, 0.70, 1.00, 0.08, 0.05],
        [0.05, 0.04, 0.10, 0.08, 1.00, 0.60],
        [0.02, 0.01, 0.06, 0.05, 0.60, 1.00],
    ]
    header = "\t".join(LABELS)
    rows = "\n".join(
        f"{i}\t" + "\t".join(f"{v:.4f}" for v in row)
        for i, row in enumerate(values)
    )
    (net_dir / f"{SUBJECT}_{SESSION}_atlas-{ATLAS}_measure-{MEASURE}_relmat-z.tsv").write_text(
        f"\t{header}\n{rows}\n", encoding="utf-8"
    )

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "Graph Integration"\n'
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
        '    label: "Graph Integration"\n'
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
        log_name="graph_integration",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url


def _sign_in(page, base_url: str):
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    page.locator('[data-testid="stSelectbox"]').first.wait_for(timeout=120_000)
    page.get_by_role("button", name="Sign in").wait_for(timeout=60_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Graph Integration").click()
    page.locator('input[type="text"]').first.fill(ADMIN_USER)
    page.locator('input[type="password"]').first.fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(3_000)
    expect(page.get_by_text("Signed in as", exact=False)).to_be_visible(timeout=60_000)


def _open_network_viewer(page):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text="fMRI Analysis").first.click()
    page.wait_for_timeout(2_000)
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Pipeline Stage"
    ).locator("p", has_text="Subject-Level").first.click()
    page.wait_for_timeout(2_000)
    sidebar.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="Network Viewer").click()
    page.wait_for_timeout(6_000)


def _page_factory(browser):
    session = probe.BrowserSession.from_browser(browser)
    context = session.ensure()
    page = context.new_page()
    # Fail on any non-local request. An iframe assertion alone would not catch
    # an external script, stylesheet, font or image fetch, so every request is
    # inspected.
    page.on("request", _record_external_request)
    return session, page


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


def test_graph_presentation_renders_with_canonical_help(browser, graph_app) -> None:
    """The optional Graph presentation and its four new controls."""
    EXTERNAL_REQUESTS.clear()
    session, page = _page_factory(browser)
    try:
        _sign_in(page, graph_app)
        _open_network_viewer(page)

        expect(page.get_by_text("Network Connectivity", exact=False).first).to_be_visible(
            timeout=60_000
        )
        # The synthetic relmat really loaded (Streamlit renders **bold** as
        # actual bold, so match the rendered text, not the markdown source).
        expect(page.get_by_text("Atlas:", exact=False).first).to_be_visible(
            timeout=60_000
        )
        assert ATLAS in page.locator("body").inner_text()

        page.get_by_text("Graph presentation", exact=False).first.click()
        page.wait_for_timeout(4_000)

        for label in GRAPH_TOOLTIPS:
            expect(page.get_by_text(label, exact=True).first).to_be_visible(
                timeout=60_000
            )

        # Hover each control's own tooltip icon and assert the exact canonical
        # tooltip text, because Streamlit 1.51 renders help= only on hover.
        for label, tooltip in GRAPH_TOOLTIPS.items():
            testid = (
                "stSelectbox"
                if label in ("Graph level", "Graph layout")
                else ("stSlider" if "threshold" in label else "stNumberInput")
            )
            widget = (
                page.locator(f'[data-testid="{testid}"]')
                .filter(has_text=label)
                .first
            )
            icon = widget.locator('[data-testid="stTooltipHoverTarget"]').first
            icon.hover()
            page.wait_for_timeout(1_500)
            assert tooltip in page.locator("body").inner_text(), (
                f"canonical help for {label!r} not rendered: {tooltip!r}"
            )

        # A plotly figure is present, no iframe was introduced, and no
        # non-local request of any kind was made.
        assert page.locator(".js-plotly-plot").count() >= 1
        assert page.locator("iframe").count() == 0
        _assert_no_external_requests()
    finally:
        page.close()
        session.close()


def test_existing_selectors_and_top_edges_are_unchanged(browser, graph_app) -> None:
    """Stage A must not disturb the pre-existing Network Viewer behaviour."""
    EXTERNAL_REQUESTS.clear()
    session, page = _page_factory(browser)
    try:
        _sign_in(page, graph_app)
        _open_network_viewer(page)

        for label in ("Atlas", "Measure", "Top edges"):
            expect(page.get_by_text(label, exact=True).first).to_be_visible(
                timeout=60_000
            )

        page.get_by_text("Top 30 edges by |value|", exact=False).first.click()
        page.wait_for_timeout(3_000)
        assert "parcel_i" in page.content()

        # The atlas-aware aggregation expander still exists.
        assert "Network aggregation" in page.content()
        _assert_no_external_requests()
    finally:
        page.close()
        session.close()
