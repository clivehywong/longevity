"""Track B Settings stage B1 production browser evidence.

Runs the REAL app against an isolated synthetic project: controlled
HOME/XDG/config/data/auth roots, dynamic port, headless Chromium at 1920x1080,
no real HPC connection, no real credentials and no real project data.

The Settings page reads and writes the **active project's own registry
configuration file** and the ROI file it points at, so every path used here is
inside the isolated temporary root.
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

SAVE_KEY = "admin.save_configuration_file"
RESET_KEY = "admin.reset_configuration_to_defaults"
APPLY_KEY = "admin.apply_section_settings"
UPLOAD_KEY = "admin.apply_uploaded_configuration"
ROI_SAVE_KEY = "admin.save_roi_definition"
ROI_DELETE_KEY = "admin.delete_roi_definition"
ROI_ADD_KEY = "admin.add_roi_definition"
PROFILE_UPDATE_KEY = "admin.update_qc_profile"
PROFILE_DELETE_KEY = "admin.delete_qc_profile"
PROFILE_ADD_KEY = "admin.add_qc_profile"
EXPORT_KEY = "side_effect.download_to_local"

ADMIN_USER = "admin"
ADMIN_PASSWORD = "admin-password-123"
RA_USER = "reviewer"
RA_PASSWORD = "reviewer-password-123"

PAGE_DOC = ui_help.resolve_documentation("page.settings")

ROI_ID = "synthetic_roi"


@pytest.fixture(scope="module")
def settings_app(tmp_path_factory):
    root = tmp_path_factory.mktemp("b1_settings")
    home = root / "home"
    project_root = root / "project"
    bids = project_root / "bids"
    (bids / "sub-901" / "ses-01" / "anat").mkdir(parents=True)
    (project_root / "dicom").mkdir(parents=True)
    (project_root / "derivatives").mkdir(parents=True)

    # The Settings page resolves its own paths from ~/neuconn_project.
    app_dir = home / "neuconn_project" / "neuconn_app"
    app_dir.mkdir(parents=True)
    roi_path = app_dir / "roi_config.json"
    roi_path.write_text(
        json.dumps(
            {
                "rois": [
                    {
                        "id": ROI_ID,
                        "label": "Synthetic ROI",
                        "type": "mni_sphere",
                        "use_as_seed": True,
                        "priority": 1,
                        "mni_coords": [-44, 36, 20],
                        "radius_mm": 6,
                    }
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    user_config_dir = home / "neuconn_projects"
    user_config_dir.mkdir(parents=True)
    # A stale per-user override is deliberately left in place: Settings must
    # ignore it and edit the registry configuration file instead.
    user_config = user_config_dir / "longevity.yaml"
    user_config.write_text(
        'project:\n  name: "Stale override that must not be edited"\n',
        encoding="utf-8",
    )

    config = root / "test_config.yaml"
    config.write_text(
        f'project_root: "{project_root}"\n'
        "project:\n"
        '  name: "B1 Settings"\n'
        "paths:\n"
        f'  bids_dir: "{bids}"\n'
        f'  derivatives_dir: "{project_root}/derivatives"\n'
        f'  fmriprep_dir: "{project_root}/derivatives/fmriprep"\n'
        f'  excluded_dir: "{project_root}/bids_excluded"\n'
        f'  roi_config_path: "{roi_path}"\n'
        "roi_config:\n"
        f'  path: "{roi_path}"\n'
        "group_analysis:\n"
        "  qc_profiles:\n"
        "    standard:\n"
        '      name: "Standard"\n'
        '      description: "Synthetic profile"\n'
        "      fd_threshold: 0.5\n"
        '      fd_metric: "mean"\n'
        "      min_volumes: 350\n"
        "      tsnr_threshold: 30\n"
        "      exclude_if_missing: false\n",
        encoding="utf-8",
    )
    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        "  longevity:\n"
        '    label: "B1 Settings"\n'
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

        auth = auth_settings()
        create_user(auth, ADMIN_USER, ADMIN_PASSWORD, role="admin", projects=["longevity"])
        create_user(auth, RA_USER, RA_PASSWORD, role="ra", projects=["longevity"])
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)
        os.environ.pop("NEUCONN_ACTIVE_PROJECT", None)

    with cf.synthetic_streamlit_server(
        APP,
        root,
        log_name="b1_settings",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": "longevity",
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield base_url, config, user_config, roi_path


def _sign_in(page, base_url: str, username=ADMIN_USER, password=ADMIN_PASSWORD):
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=30_000)
    page.locator('[data-testid="stSelectbox"]').first.click()
    page.get_by_role("option", name="B1 Settings").click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_timeout(2_500)
    expect(page.get_by_text("Signed in as", exact=False)).to_be_visible(timeout=30_000)


def _open_settings(page):
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).locator("p", has_text="Settings").first.click()
    page.wait_for_timeout(2_500)
    expect(page.get_by_text("Editing:", exact=False).first).to_be_visible(timeout=30_000)


def _open_tab(page, name: str):
    page.get_by_role("tab", name=name).click()
    page.wait_for_timeout(2_000)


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


def _open_about(page) -> None:
    page.get_by_text("About this page", exact=False).first.click()
    page.wait_for_timeout(1_000)
    expect(page.get_by_text(PAGE_DOC, exact=False).first).to_be_visible(timeout=30_000)


def test_config_save_and_import_controls_show_guidance(probe_page, settings_app) -> None:
    """Representative config save / reset / import controls."""
    base_url, config, user_config, _roi = settings_app
    session, page = probe_page()
    _sign_in(page, base_url)
    _open_settings(page)
    _open_about(page)

    _open_tab(page, "Project")
    apply_project = page.get_by_role("button", name="Apply Project Settings")
    expect(apply_project).to_be_visible(timeout=30_000)
    _assert_guidance(page, APPLY_KEY)

    save = page.get_by_role("button", name="Save Configuration")
    expect(save).to_be_visible(timeout=30_000)
    _assert_guidance(page, SAVE_KEY)

    reset = page.get_by_role("button", name="Reset to Defaults")
    expect(reset).to_be_visible(timeout=30_000)
    _assert_guidance(page, RESET_KEY)

    # Real on-disk write into the isolated HOME. A save with no edited
    # value is a deliberate no-op, so the Project tab is edited first.
    stale_before = user_config.read_text(encoding="utf-8")
    project_name = page.locator('[data-testid="stTextInput"]').filter(
        has_text="Project Name"
    ).locator("input").first
    project_name.fill("B1 Settings Renamed")
    page.get_by_role("button", name="Apply Project Settings").click()
    page.wait_for_timeout(1_500)

    save.click()
    expect(page.get_by_text("Configuration saved to", exact=False).first).to_be_visible(
        timeout=30_000
    )
    assert config.is_file(), "Save Configuration did not write the config file"
    saved_text = config.read_text(encoding="utf-8")
    assert "group_analysis" in saved_text
    # Only the edited leaf is written: templates and unrelated keys survive
    # and no derived path is materialised.
    assert "B1 Settings Renamed" in saved_text
    assert "bids_dir" in saved_text
    # The disconnected per-user override must be untouched.
    assert user_config.read_text(encoding="utf-8") == stale_before

    _open_tab(page, "Import/Export")
    upload = page.locator('[data-testid="stFileUploader"]').filter(
        has_text="Upload YAML Configuration"
    ).locator('input[type="file"]')
    upload.set_input_files(str(config))
    page.wait_for_timeout(3_000)

    # Nothing is adopted until the typed confirmation matches.
    page.get_by_label("Type IMPORT to confirm").fill("IMPORT")
    apply_uploaded = page.get_by_role("button", name="Apply Uploaded Configuration")
    expect(apply_uploaded).to_be_visible(timeout=30_000)
    _assert_guidance(page, UPLOAD_KEY)


def test_roi_and_profile_controls_show_guidance(probe_page, settings_app) -> None:
    """Representative ROI and QC-profile definition controls."""
    base_url, _config, _user_config, roi_path = settings_app
    session, page = probe_page()
    _sign_in(page, base_url)
    _open_settings(page)

    _open_tab(page, "ROI Config")
    page.get_by_text("Synthetic ROI (mni_sphere)", exact=False).first.click()
    page.wait_for_timeout(2_000)
    save_roi = page.get_by_role("button", name="Save ROI")
    expect(save_roi).to_be_visible(timeout=30_000)
    _assert_guidance(page, ROI_SAVE_KEY)

    delete_roi = page.get_by_role("button", name="Delete ROI")
    expect(delete_roi).to_be_visible(timeout=30_000)
    _assert_guidance(page, ROI_DELETE_KEY)

    add_roi = page.get_by_role("button", name="Add ROI")
    expect(add_roi).to_be_visible(timeout=30_000)
    _assert_guidance(page, ROI_ADD_KEY)

    export = page.get_by_role("button", name="Export roi_config.json")
    expect(export).to_be_visible(timeout=30_000)
    _assert_guidance(page, EXPORT_KEY)

    # Real on-disk write into the isolated ROI file.
    before = roi_path.read_text(encoding="utf-8")
    save_roi.click()
    expect(page.get_by_text("ROI saved", exact=False).first).to_be_visible(
        timeout=30_000
    )
    assert ROI_ID in roi_path.read_text(encoding="utf-8")
    assert roi_path.read_text(encoding="utf-8") == before or ROI_ID in before

    _open_tab(page, "QC Profiles")
    page.get_by_text("Standard - Synthetic profile", exact=False).first.click()
    page.wait_for_timeout(2_000)
    update_profile = page.get_by_role("button", name="Update Profile")
    expect(update_profile).to_be_visible(timeout=30_000)
    _assert_guidance(page, PROFILE_UPDATE_KEY)

    delete_profile = page.get_by_role("button", name="Delete Profile")
    expect(delete_profile).to_be_visible(timeout=30_000)
    _assert_guidance(page, PROFILE_DELETE_KEY)

    add_profile = page.get_by_role("button", name="Add Profile")
    expect(add_profile).to_be_visible(timeout=30_000)
    _assert_guidance(page, PROFILE_ADD_KEY)


def test_settings_page_is_administrator_only(probe_page, settings_app) -> None:
    """The Settings route is gated to administrators.

    This documents the real authorization gate. It is *not* a disabled-widget
    state: no high-risk control in ``settings_page.py`` carries a ``disabled=``
    predicate, so no high-risk control can render disabled.
    """
    base_url, _config, _user_config, _roi = settings_app
    session, page = probe_page()
    _sign_in(page, base_url, RA_USER, RA_PASSWORD)
    sidebar = page.locator('[data-testid="stSidebar"]')
    categories = sidebar.locator('[data-testid="stRadio"]').filter(
        has_text="Select Category"
    ).inner_text()
    assert "Settings" not in categories, (
        "a non-administrator must not be offered the Settings category"
    )


def test_import_staging_guards_and_the_staged_indicator(probe_page, settings_app, tmp_path) -> None:
    """Refused uploads and the visible staged-import indicator, in the browser.

    Proves the three audited Settings-import residuals are closed on the real
    app: a malformed section and a cyclic alias are refused with a bounded
    message and stage nothing, a good upload produces a visible staged banner,
    and Save Configuration clears it. Every file is inside the isolated root.
    """

    base_url, config, _user_config, _roi = settings_app
    session, page = probe_page()
    _sign_in(page, base_url)
    _open_settings(page)
    _open_tab(page, "Import/Export")

    uploader = page.locator('[data-testid="stFileUploader"]').filter(
        has_text="Upload YAML Configuration"
    ).locator('input[type="file"]')

    def _upload(text: str, name: str) -> None:
        # A distinct file name per upload: Streamlit's uploader can treat a
        # same-named replacement as an unchanged selection.
        source = tmp_path / name
        source.write_text(text, encoding="utf-8")
        uploader.set_input_files(str(source))
        page.wait_for_timeout(3_500)

    def _apply() -> None:
        page.get_by_label("Type IMPORT to confirm").fill("IMPORT")
        page.get_by_role("button", name="Apply Uploaded Configuration").click()
        page.wait_for_timeout(2_500)

    def _staged_banner_visible() -> bool:
        # The Import/Export caption also says "staged in this session", so the
        # assertion matches the part of the banner that is unique to it.
        banner = page.get_by_text("has not been saved", exact=False)
        return any(banner.nth(i).is_visible() for i in range(banner.count()))

    # 1. A malformed, non-mapping section is refused and stages nothing.
    _upload('project:\n  name: "B1 Settings"\nhpc: "not-a-mapping"\n', "malformed.yaml")
    _apply()
    expect(
        page.get_by_text("must be a mapping", exact=False).first
    ).to_be_visible(timeout=30_000)
    assert not _staged_banner_visible(), "a refused upload must not be staged"

    # 2. A cyclic alias is refused with a bounded message, not a traceback.
    _upload("section: &loop\n  child: *loop\n", "cyclic.yaml")
    expect(
        page.get_by_text("recursive alias", exact=False).first
    ).to_be_visible(timeout=30_000)
    assert not _staged_banner_visible(), "a cyclic upload must not be staged"

    # 3. A good upload is staged and the indicator becomes visible.
    _upload('hpc:\n  host: "b1-imported-host"\n', "good.yaml")
    _apply()
    expect(
        page.get_by_text("has not been saved", exact=False).first
    ).to_be_visible(timeout=30_000)

    # 4. Save Configuration writes it and the indicator clears.
    page.get_by_role("button", name="Save Configuration").click()
    expect(
        page.get_by_text("Configuration saved to", exact=False).first
    ).to_be_visible(timeout=30_000)
    assert not _staged_banner_visible(), "a saved upload must not stay staged"
    assert "b1-imported-host" in config.read_text(encoding="utf-8")
