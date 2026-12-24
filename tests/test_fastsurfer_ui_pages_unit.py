"""AppTest coverage for the six FastSurfer workflow pages.

Every page is driven through a real Streamlit run against an isolated synthetic
project inside ``tmp_path``.  No cluster, no container, no real subject and no
real account is ever touched: the connection factory of the pure helper module
is replaced by a recording double, and several tests assert that rendering a
page opens **zero** connections.
"""

from __future__ import annotations

import contextlib
import json
import posixpath
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from utils import fastsurfer_approvals as ap  # noqa: E402
from utils import fastsurfer_cohort_view as cv  # noqa: E402
from utils import fastsurfer_run_service as rs  # noqa: E402
from utils import fastsurfer_ui_helpers as ui  # noqa: E402
from utils.fastsurfer_slurm import STAGE_SEG, AttemptRecord, build_stage_manifest  # noqa: E402
from utils.fastsurfer_spec import EVIDENCE_RECORDED, EVIDENCE_SYNTHETIC  # noqa: E402
from utils.fastsurfer_state import TaskRecord, save_state  # noqa: E402
from utils.fastsurfer_transfer import _stage_required_files  # noqa: E402
from tests.test_fastsurfer_ui_helpers import (  # noqa: E402
    INVENTORY_HASH,
    REASON,
    SESSIONS,
    SIF_PATH,
    SIF_SHA,
    SUBJECTS,
    _evidence,
    _make_auth,
    _make_bids,
    _make_config,
    _make_project,
    _pools,
    _record_approvals,
    _t1_inputs,
)
from tests.fastsurfer_service_fixtures import ServiceFakeConnection  # noqa: E402

PAGES_DIR = REPO_ROOT / "neuconn_app" / "pages_fastsurfer"
PAGE_FILES = (
    "00_fastsurfer_dashboard.py",
    "01_fastsurfer_upload.py",
    "02_fastsurfer_processing.py",
    "03_fastsurfer_monitoring.py",
    "04_fastsurfer_download.py",
    "05_fastsurfer_cleanup.py",
)
TITLES = {
    "00_fastsurfer_dashboard.py": "FastSurfer Dashboard",
    "01_fastsurfer_upload.py": "FastSurfer Upload & T1 Prep",
    "02_fastsurfer_processing.py": "FastSurfer Processing",
    "03_fastsurfer_monitoring.py": "FastSurfer Monitoring",
    "04_fastsurfer_download.py": "FastSurfer Download",
    "05_fastsurfer_cleanup.py": "FastSurfer Cleanup",
}


# ---------------------------------------------------------------------------
# Connection double
# ---------------------------------------------------------------------------


class _Tracker:
    """Counts every connection the pages open."""

    def __init__(self, connection=None, error=None):
        self.calls = 0
        self.connection = connection
        self.error = error

    @contextlib.contextmanager
    def open(self, config):
        self.calls += 1
        if self.error is not None:
            raise self.error
        yield self.connection


@pytest.fixture()
def tracker(monkeypatch):
    holder = _Tracker()
    monkeypatch.setattr(ui, "open_hpc_connection", holder.open)
    return holder


# ---------------------------------------------------------------------------
# Synthetic environment
# ---------------------------------------------------------------------------


def _write_registry(tmp_path, project, auth):
    import yaml

    registry = Path(tmp_path) / "projects.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "projects": {
                    project.id: {
                        "label": project.label,
                        "root": str(project.root),
                        "config": str(project.config_path),
                        "bids_dir": str(project.bids_dir),
                        "dicom_dir": str(project.dicom_dir),
                        "roles": ["admin"],
                        "expected_sessions": list(SESSIONS),
                    }
                },
                "auth": auth,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return registry


@pytest.fixture()
def env(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    auth = _make_auth(project)
    config = _make_config(project.root)
    _make_bids(project)
    registry = _write_registry(tmp_path, project, auth)
    monkeypatch.setenv("NEUCONN_PROJECTS_CONFIG", str(registry))
    return SimpleNamespace(
        project=project, auth=auth, config=config, registry=registry, tmp=tmp_path
    )


@pytest.fixture()
def roster(env):
    approvals = _record_approvals(env.project, env.auth)
    inventory = cv.build_local_inventory(env.project, env.config)
    return SimpleNamespace(
        approvals=approvals,
        inventory=inventory,
        t1_inputs=_t1_inputs(env.project, approvals),
    )


@pytest.fixture()
def spec(env, roster):
    return rs.build_run_spec(
        env.project,
        env.config,
        inventory=roster.inventory,
        t1_inputs=roster.t1_inputs,
        sif_path=SIF_PATH,
        sif_sha256=SIF_SHA,
        intent="execute",
    )


def _record_evidence(env, kind):
    for device, nv, surfaces in (("cuda", True, True), ("cpu", False, True)):
        rs.record_capability_evidence(
            env.project,
            evidence=_evidence(
                env.config, device=device, supports_nv=nv,
                surfaces_supported=surfaces, kind=kind,
            ),
            reason=REASON,
            auth=env.auth,
            username="synth_admin" if kind == EVIDENCE_RECORDED else "synth_analyst",
            config=env.config,
        )


@pytest.fixture()
def run(env, spec):
    _record_evidence(env, EVIDENCE_RECORDED)
    rs.create_run(
        env.project,
        spec=spec,
        inventory_hash=INVENTORY_HASH,
        attempts={},
        default_attempt=AttemptRecord(attempt_id="a01"),
        pools=_pools(env.config),
        limits_caps={"configured_global_cap": 8},
        pre_run_existing_roots=(),
        reason=REASON,
        auth=env.auth,
        username="synth_analyst",
    )
    return rs.load_run(env.project, spec.spec_hash)


def _session_user(username, role):
    return {
        "username": username,
        "display_name": username,
        "role": role,
        "projects": ["synthproj"],
        "disabled": False,
        "permissions": [],
    }


def _app(page_file, env, username="synth_admin", role="admin"):
    at = AppTest.from_file(str(PAGES_DIR / page_file), default_timeout=60)
    at.session_state["config"] = env.config
    at.session_state["active_project_obj"] = env.project
    at.session_state["current_user"] = _session_user(username, role)
    return at



def _add_single_session_subject(project, subject="sub-903", session="ses-01"):
    """Add a single-session subject that the default cohort excludes."""

    bids = Path(project.bids_dir)
    anat = bids / subject / session / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    for index in (1, 2):
        name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
        (anat / name).write_bytes(
            f"synthetic-{subject}-{session}-{index}".encode("utf-8")
        )
    tsv = bids / "participants.tsv"
    text = tsv.read_text(encoding="utf-8")
    if f"{subject}\t{session}" not in text:
        tsv.write_text(text + f"{subject}\t{session}\twalking\n", encoding="utf-8")


def _fresh_inventory(env):
    """Rebuild the cohort inventory exactly the way the page does."""

    pilot = ap.pilot_includes_for_inventory(
        env.project,
        identity_evidence_lookup=lambda subject, session: cv.identity_evidence_for_session(
            env.project, subject, session
        )["identity_evidence_sha256"],
    )
    return cv.build_local_inventory(env.project, env.config, pilot_includes=pilot)


def _texts(at):
    values = []
    for name in ("error", "warning", "success", "info", "caption"):
        for item in getattr(at, name, []):
            values.append(str(item.value))
    return values


# ---------------------------------------------------------------------------
# Every page renders without an exception and without a connection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("page_file", PAGE_FILES)
def test_page_renders_title_and_opens_no_connection(page_file, env, tracker):
    at = _app(page_file, env)
    at.run()
    assert not at.exception, [str(item.value) for item in at.exception]
    assert TITLES[page_file] in [item.value for item in at.title]
    assert tracker.calls == 0


@pytest.mark.parametrize("page_file", PAGE_FILES)
def test_page_shows_the_documentation_caption(page_file, env, tracker):
    at = _app(page_file, env)
    at.run()
    assert not at.exception
    captions = [str(item.value) for item in at.caption]
    assert any("fastsurfer-act-hsvs.md" in value for value in captions)


@pytest.mark.parametrize("page_file", PAGE_FILES)
def test_page_renders_without_a_project(page_file, tracker):
    at = AppTest.from_file(str(PAGES_DIR / page_file), default_timeout=60)
    at.run()
    assert not at.exception, [str(item.value) for item in at.exception]
    assert any("No active project" in value for value in _texts(at))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


def test_dashboard_rescan_produces_rows(env, tracker):
    at = _app("00_fastsurfer_dashboard.py", env)
    at.run()
    at.button(key="fs_dash_rescan_btn").click().run()
    assert not at.exception, [str(item.value) for item in at.exception]
    assert at.dataframe
    frame = at.dataframe[0].value
    assert len(frame) == len(SUBJECTS) * len(SESSIONS)
    assert tracker.calls == 0


def test_dashboard_filter_narrows_the_table(env, tracker):
    at = _app("00_fastsurfer_dashboard.py", env)
    at.run()
    at.selectbox(key="fs_dash_filter").select("Completed").run()
    assert not at.exception
    frame = at.dataframe[0].value
    assert len(frame) == 0


def test_dashboard_metrics_are_rendered(env, tracker):
    at = _app("00_fastsurfer_dashboard.py", env)
    at.run()
    labels = [item.label for item in at.metric]
    assert "Total sessions" in labels
    assert "Included sessions" in labels


# ---------------------------------------------------------------------------
# Upload & T1 prep
# ---------------------------------------------------------------------------


def test_upload_short_reason_refuses_and_writes_nothing(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_appr_reason").set_value("short")
    at.button(key="fs_up_appr_geo_btn").click().run()
    assert not at.exception
    assert any("reason" in value.lower() for value in _texts(at))
    assert not ap.ledger_path(env.project).exists()
    assert tracker.calls == 0


def test_upload_records_a_geometry_approval(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_geo_btn").click().run()
    assert not at.exception
    assert any("Approval recorded or reused" in value for value in _texts(at))
    assert ap.ledger_path(env.project).is_file()
    assert ap.verify_ledger(env.project) is True
    assert tracker.calls == 0


def test_upload_identity_approval_is_recorded(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.selectbox(key="fs_up_appr_kind").select("identity").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_id_btn").click().run()
    assert not at.exception
    assert any("Approval recorded or reused" in value for value in _texts(at))
    assert tracker.calls == 0


def test_upload_pilot_include_with_a_mismatched_code_is_refused(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.selectbox(key="fs_up_appr_kind").select("pilot_include").run()
    at.selectbox(key="fs_up_appr_code").select("review_required").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_pilot_btn").click().run()
    assert not at.exception
    assert any("pilot_reason_code_mismatch" in value for value in _texts(at))


def test_upload_pilot_include_with_a_matching_code_is_recorded(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.selectbox(key="fs_up_appr_kind").select("pilot_include").run()
    at.selectbox(key="fs_up_appr_code").select("single_session").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_pilot_btn").click().run()
    assert not at.exception
    assert any("Approval recorded or reused" in value for value in _texts(at))


def test_upload_single_run_exception_needs_exactly_one_run(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.selectbox(key="fs_up_appr_kind").select("single_run").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_sre_btn").click().run()
    assert not at.exception
    assert any("exactly one T1w run" in value for value in _texts(at))


def test_upload_revoke_deactivates_an_approval(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_geo_btn").click().run()
    at.text_area(key="fs_up_revoke_reason").set_value(REASON)
    at.button(key="fs_up_revoke_btn").click().run()
    assert not at.exception
    assert any("Revocation recorded" in value for value in _texts(at))
    assert ap.current_state(env.project).revoked_approval_ids


def test_upload_transfer_preview_opens_no_connection(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.button(key="fs_up_xfer_prev_btn").click().run()
    assert not at.exception
    assert tracker.calls == 0
    assert any("Dry run only" in value for value in _texts(at))


def test_upload_transfer_refuses_a_short_reason(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_xfer_reason").set_value("short")
    at.button(key="fs_up_xfer_btn").click().run()
    assert not at.exception
    assert any("ten characters" in value for value in _texts(at))
    assert tracker.calls == 0


def test_upload_transfer_opens_exactly_one_connection_on_click(env, tracker):
    tracker.connection = ServiceFakeConnection()
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_xfer_reason").set_value(REASON)
    at.button(key="fs_up_xfer_btn").click().run()
    assert not at.exception
    assert tracker.calls == 1


def test_upload_builds_a_t1_prep_plan_from_current_approvals(env, roster, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.multiselect(key="fs_up_prep_sessions").set_value(
        [f"{SUBJECTS[0]}/{SESSIONS[0]}"]
    )
    at.button(key="fs_up_prep_build_btn").click().run()
    assert not at.exception
    assert at.session_state["fs_t1_plans"]
    assert tracker.calls == 0


def test_upload_prep_submission_preview_writes_nothing(env, roster, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.multiselect(key="fs_up_prep_sessions").set_value([f"{SUBJECTS[0]}/{SESSIONS[0]}"])
    at.button(key="fs_up_prep_build_btn").click().run()
    at.text_input(key="fs_up_prep_approval").set_value("prep-approval-1")
    at.button(key="fs_up_prep_prev_btn").click().run()
    assert not at.exception
    assert tracker.calls == 0
    assert any("Dry run only" in value for value in _texts(at))


def test_upload_offers_no_void_control_without_a_record(env, roster, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    assert not at.exception
    assert not [item for item in at.button if item.key == "fs_up_void_btn"]
    assert tracker.calls == 0


def test_upload_check_saved_bundle_reports_a_missing_bundle(env, tracker):
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.button(key="fs_up_ev_bundle_btn").click().run()
    assert not at.exception
    assert any("t1_bundle_missing" in value for value in _texts(at))



def test_upload_pilot_approval_refreshes_the_cached_inventory(env, tracker):
    """A recorded pilot include must refresh the cache without a manual rescan."""

    _add_single_session_subject(env.project)
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    assert not at.exception, [str(item.value) for item in at.exception]

    before = at.session_state["fs_up_inventory"]["inventory"]
    entry_before = next(item for item in before.entries if item.subject == "sub-903")
    assert entry_before.included is False

    at.selectbox(key="fs_up_appr_session").select("sub-903/ses-01").run()
    at.selectbox(key="fs_up_appr_kind").select("pilot_include").run()
    at.selectbox(key="fs_up_appr_code").select("single_session").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_pilot_btn").click().run()
    assert not at.exception, [str(item.value) for item in at.exception]

    cached = at.session_state["fs_up_inventory"]["inventory"]
    fresh = _fresh_inventory(env)
    assert cached.inventory_hash == fresh.inventory_hash
    entry = next(item for item in cached.entries if item.subject == "sub-903")
    assert entry.included is True
    assert fresh.entries == cached.entries


def test_upload_revoke_refreshes_the_cached_inventory(env, tracker):
    """A recorded revocation must refresh the cache without a manual rescan."""

    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_geo_btn").click().run()
    assert not at.exception
    assert ap.current_state(env.project).active

    at.text_area(key="fs_up_revoke_reason").set_value(REASON)
    at.button(key="fs_up_revoke_btn").click().run()
    assert not at.exception
    assert ap.current_state(env.project).revoked_approval_ids

    cached = at.session_state["fs_up_inventory"]
    fresh = _fresh_inventory(env)
    assert cached["inventory"].inventory_hash == fresh.inventory_hash
    row = next(
        item
        for item in cached["rows"]
        if item["Session id"] == f"{SUBJECTS[0]}/{SESSIONS[0]}"
    )
    assert row["Approvals current"] == "no"


def test_upload_transfer_options_use_the_refreshed_inventory(env, tracker):
    """The same rerun must offer the freshly included session for transfer."""

    _add_single_session_subject(env.project)
    at = _app("01_fastsurfer_upload.py", env)
    at.run()
    at.selectbox(key="fs_up_appr_session").select("sub-903/ses-01").run()
    at.selectbox(key="fs_up_appr_kind").select("pilot_include").run()
    at.selectbox(key="fs_up_appr_code").select("single_session").run()
    at.text_area(key="fs_up_appr_reason").set_value(REASON)
    at.button(key="fs_up_appr_pilot_btn").click().run()
    assert not at.exception
    options = at.multiselect(key="fs_up_xfer_sessions").options
    assert "sub-903/ses-01" in options

# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------


def test_processing_blocks_execution_without_evidence(env, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    assert not at.exception
    assert any("Real execution is blocked" in value for value in _texts(at))


def test_processing_refuses_a_registry_digest_as_the_sif_hash(env, tracker):
    from utils.fastsurfer_workflow import ImageMetadata

    manifest = ImageMetadata.from_config(env.config).manifest_digest.split(":", 1)[1]
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    at.text_input(key="fs_pr_sif_path").set_value(SIF_PATH)
    at.text_input(key="fs_pr_sif_sha").set_value(manifest)
    at.text_area(key="fs_pr_img_reason").set_value(REASON)
    at.button(key="fs_pr_img_btn").click().run()
    assert not at.exception
    assert any("image_digest_confusion" in value for value in _texts(at))
    assert tracker.calls == 0


def test_processing_records_an_image_target(env, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    at.text_input(key="fs_pr_sif_path").set_value(SIF_PATH)
    at.text_input(key="fs_pr_sif_sha").set_value(SIF_SHA)
    at.text_area(key="fs_pr_img_reason").set_value(REASON)
    at.button(key="fs_pr_img_btn").click().run()
    assert not at.exception
    assert any("Image target recorded" in value for value in _texts(at))
    assert rs.load_image_target(env.project)["sif_path"] == SIF_PATH


def _fill_evidence_form(at, env, kind):
    from tests.test_fastsurfer_ui_helpers import rs_image_metadata

    metadata = rs_image_metadata(env.config)
    at.text_input(key="fs_pr_ev_img").set_value(metadata["image_sha256"])
    at.text_input(key="fs_pr_ev_sif").set_value(SIF_SHA)
    at.selectbox(key="fs_pr_ev_kind").select(kind)
    at.checkbox(key="fs_pr_ev_nv").set_value(True)
    at.checkbox(key="fs_pr_ev_surf").set_value(True)
    at.text_input(key="fs_pr_ev_hash").set_value("a" * 64)
    at.text_input(key="fs_pr_ev_time").set_value("2026-01-01T00:00:00+00:00")
    at.text_area(key="fs_pr_ev_reason").set_value(REASON)


def test_processing_analyst_cannot_record_real_evidence(env, tracker):
    at = _app("02_fastsurfer_processing.py", env, "synth_analyst", "analyst")
    at.run()
    _fill_evidence_form(at, env, EVIDENCE_RECORDED)
    at.button(key="fs_pr_ev_btn").click().run()
    assert not at.exception
    assert any("approval_actor_forbidden" in value for value in _texts(at))


def test_processing_synthetic_evidence_still_blocks_execution(env, tracker):
    at = _app("02_fastsurfer_processing.py", env, "synth_analyst", "analyst")
    at.run()
    at.text_input(key="fs_pr_sif_path").set_value(SIF_PATH)
    at.text_input(key="fs_pr_sif_sha").set_value(SIF_SHA)
    at.text_area(key="fs_pr_img_reason").set_value(REASON)
    at.button(key="fs_pr_img_btn").click().run()
    _fill_evidence_form(at, env, EVIDENCE_SYNTHETIC)
    at.button(key="fs_pr_ev_btn").click().run()
    assert not at.exception
    assert any("Synthetic capability evidence is present" in value for value in _texts(at))
    assert any("Real execution is blocked" in value for value in _texts(at))


def test_processing_scan_refuses_invalid_json_without_a_connection(env, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    at.text_area(key="fs_pr_node_map").set_value("{not json")
    at.text_area(key="fs_pr_pool_reason").set_value(REASON)
    at.button(key="fs_pr_scan_btn").click().run()
    assert not at.exception
    assert any("Invalid JSON" in value for value in _texts(at))
    assert tracker.calls == 0


def test_processing_scan_reports_a_transport_failure(env, tracker):
    tracker.error = ConnectionError("synthetic transport failure")
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    at.text_area(key="fs_pr_node_map").set_value("{}")
    at.text_area(key="fs_pr_gres_map").set_value("{}")
    at.text_area(key="fs_pr_pool_reason").set_value(REASON)
    at.button(key="fs_pr_scan_btn").click().run()
    assert not at.exception
    assert tracker.calls == 1
    assert any("synthetic transport failure" in value for value in _texts(at))


def test_processing_create_run_needs_a_reason(env, roster, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.run()
    at.button(key="fs_pr_create_btn").click().run()
    assert not at.exception
    assert any("ten characters" in value for value in _texts(at))
    assert tracker.calls == 0


def test_processing_shows_the_selected_run(env, run, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    assert any("Run " in value for value in _texts(at))
    assert tracker.calls == 0


def test_processing_reset_cleaning_flag(env, run, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.text_input(key="fs_pr_clr_approval").set_value("clr-1")
    at.text_area(key="fs_pr_clr_reason").set_value(REASON)
    at.button(key="fs_pr_clr_btn").click().run()
    assert not at.exception
    assert any("stuck cleaning flag" in value for value in _texts(at))


def test_processing_plan_preview_reports_a_gate(env, run, tracker):
    tracker.error = ConnectionError("synthetic transport failure")
    at = _app("02_fastsurfer_processing.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_pr_plan_prev_btn").click().run()
    assert not at.exception
    assert tracker.calls == 1


def test_processing_submit_without_a_selection_is_refused(env, run, tracker):
    at = _app("02_fastsurfer_processing.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_pr_submit_btn").click().run()
    assert not at.exception
    assert any("Select at least one ready action" in value for value in _texts(at))
    assert tracker.calls == 0


# ---------------------------------------------------------------------------
# Monitoring
# ---------------------------------------------------------------------------


def test_monitoring_lists_no_unconfirmed_record(env, run, tracker):
    at = _app("03_fastsurfer_monitoring.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    assert any("No planned or uncertain submission record" in value for value in _texts(at))
    assert tracker.calls == 0


def test_monitoring_refresh_is_disabled_without_evidence(env, run, tracker, monkeypatch):
    monkeypatch.setattr(
        rs, "load_capability_evidence", lambda project: _empty_evidence()
    )
    at = _app("03_fastsurfer_monitoring.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    button = at.button(key="fs_mon_refresh_btn")
    assert button.disabled is True
    assert tracker.calls == 0


def _empty_evidence():
    from utils.fastsurfer_spec import CapabilityEvidenceSet

    return CapabilityEvidenceSet()


def test_monitoring_registers_a_new_attempt(env, run, tracker):
    at = _app("03_fastsurfer_monitoring.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.text_input(key="fs_mon_new_attempt").set_value("a02")
    at.text_input(key="fs_mon_retry_approval").set_value("retry-1")
    at.text_area(key="fs_mon_retry_reason").set_value(REASON)
    at.button(key="fs_mon_retry_btn").click().run()
    assert not at.exception
    assert any("New attempt registered" in value for value in _texts(at))
    reloaded = rs.load_run(env.project, run.spec.spec_hash)
    assert reloaded.meta["attempts"]
    assert tracker.calls == 0


def test_monitoring_offers_no_void_control_without_an_unconfirmed_record(
    env, run, tracker
):
    at = _app("03_fastsurfer_monitoring.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    assert not [item for item in at.button if item.key == "fs_mon_void_btn"]
    assert tracker.calls == 0


def test_monitoring_reads_the_remote_lock(env, run, tracker):
    tracker.connection = ServiceFakeConnection()
    at = _app("03_fastsurfer_monitoring.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_mon_lock_read_btn").click().run()
    assert not at.exception
    assert tracker.calls == 1


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def test_download_renders_without_a_connection(env, run, tracker):
    at = _app("04_fastsurfer_download.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    assert tracker.calls == 0


def test_download_preview_opens_no_connection(env, run, tracker):
    at = _app("04_fastsurfer_download.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_tfer_prev_btn").click().run()
    assert not at.exception
    assert tracker.calls == 0
    assert any("Dry run only" in value for value in _texts(at))


def test_download_needs_a_reason(env, run, tracker):
    at = _app("04_fastsurfer_download.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_tfer_btn").click().run()
    assert not at.exception
    assert any("ten characters" in value for value in _texts(at))
    assert tracker.calls == 0


def test_download_qc_reports_missing_files(env, run, tracker):
    tracker.connection = ServiceFakeConnection()
    at = _app("04_fastsurfer_download.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.button(key="fs_tfer_qc_btn").click().run()
    assert not at.exception
    assert tracker.calls == 1
    assert any("QC status" in value for value in _texts(at))


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def _completed_download(env, run):
    """Produce a genuine verified download marker for the cleanup gate."""

    dag = rs.build_run_dag(run, rs.load_capability_evidence(env.project), intent="plan")
    task = next(item for item in dag.tasks if item.stage == STAGE_SEG)
    session_input = run.spec.session_for(task.subject, task.session)
    names = _stage_required_files(STAGE_SEG)
    files = {
        posixpath.join(task.subject_dir, name): f"content-{name}".encode("utf-8")
        for name in names
    }
    manifest = build_stage_manifest(
        spec=run.spec, task=task, partition="", pool="", gres="", t1=session_input
    )
    files[task.manifest_path] = json.dumps(manifest, sort_keys=True).encode("utf-8")

    completed = run.state.__class__(
        schema_version=run.state.schema_version,
        spec_hash=run.state.spec_hash,
        config_hash=run.state.config_hash,
        last_sequence=run.state.last_sequence,
        last_snapshot_hash=run.state.last_snapshot_hash,
        submissions=run.state.submissions,
        tasks=(
            TaskRecord(
                task_key=task.task_key,
                attempt_id=task.attempt.attempt_id,
                stage=STAGE_SEG,
                status="completed",
                pool="shared_cpu",
                manifest_verified=True,
                job_id="1",
            ),
        ),
        paused=run.state.paused,
        pause_reason=run.state.pause_reason,
    )
    save_state(
        path=run.state_path, state=completed, expected_state_hash=run.state.state_hash
    )

    connection = ServiceFakeConnection(files=files)

    def runner(local_dest, remote_root, relative_names):
        Path(local_dest).mkdir(parents=True, exist_ok=True)
        for name in relative_names:
            target = Path(local_dest) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(connection.files[posixpath.join(remote_root, name)])
        return ("", "", 0)

    result = rs.download_task_outputs(
        connection,
        env.project,
        env.config,
        run.spec.spec_hash,
        task_key=task.task_key,
        attempt_id=task.attempt.attempt_id,
        auth=env.auth,
        username="synth_analyst",
        approval_id="dl-1",
        reason=REASON,
        include_stage_logs=False,
        runner=runner,
    )
    return rs.load_run(env.project, run.spec.spec_hash), result, task


def test_cleanup_execute_is_disabled_before_a_preview(env, run, tracker):
    at = _app("05_fastsurfer_cleanup.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    assert not at.exception
    assert at.button(key="fs_cl_exec_btn").disabled is True
    assert tracker.calls == 0


def test_cleanup_wrong_token_keeps_execute_disabled(env, run, tracker):
    _completed_download(env, run)
    at = _app("05_fastsurfer_cleanup.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.text_input(key="fs_cl_marker").set_value("")
    at.text_input(key="fs_cl_approval").set_value("cl-1")
    at.text_area(key="fs_cl_reason").set_value(REASON)
    at.text_input(key="fs_cl_token").set_value("WRONG")
    at.button(key="fs_cl_prev_btn").click().run()
    assert not at.exception
    assert any("cleanup_token_invalid" in value for value in _texts(at))
    assert at.button(key="fs_cl_exec_btn").disabled is True
    assert tracker.calls == 0


def test_cleanup_preview_enables_execute_without_a_connection(env, run, tracker):
    reloaded, result, task = _completed_download(env, run)
    at = _app("05_fastsurfer_cleanup.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = reloaded.spec.spec_hash
    at.run()
    at.selectbox(key="fs_cl_session").select(task.subject + "/" + task.session).run()
    at.selectbox(key="fs_cl_stage").select("seg").run()
    at.button(key="fs_cl_marker_btn").click().run()
    assert at.session_state["fs_cl_marker"] == result.verified_path
    at.text_input(key="fs_cl_approval").set_value("cl-1")
    at.text_area(key="fs_cl_reason").set_value(REASON)
    at.text_input(key="fs_cl_token").set_value(
        "CLEANUP " + at.session_state["fs_cl_ref"]
    )
    at.button(key="fs_cl_prev_btn").click().run()
    assert not at.exception
    assert any("Local checks passed" in value for value in _texts(at))
    assert tracker.calls == 0
    assert at.button(key="fs_cl_exec_btn").disabled is False


def test_cleanup_changing_the_token_disables_execute_again(env, run, tracker):
    reloaded, result, task = _completed_download(env, run)
    at = _app("05_fastsurfer_cleanup.py", env)
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = reloaded.spec.spec_hash
    at.run()
    at.selectbox(key="fs_cl_session").select(task.subject + "/" + task.session).run()
    at.selectbox(key="fs_cl_stage").select("seg").run()
    at.button(key="fs_cl_marker_btn").click().run()
    at.text_input(key="fs_cl_approval").set_value("cl-1")
    at.text_area(key="fs_cl_reason").set_value(REASON)
    at.text_input(key="fs_cl_token").set_value(
        "CLEANUP " + at.session_state["fs_cl_ref"]
    )
    at.button(key="fs_cl_prev_btn").click().run()
    assert at.button(key="fs_cl_exec_btn").disabled is False
    at.text_input(key="fs_cl_token").set_value("CLEANUP something-else")
    at.run()
    assert at.button(key="fs_cl_exec_btn").disabled is True


def test_cleanup_non_admin_preview_is_refused(env, run, tracker):
    reloaded, result, task = _completed_download(env, run)
    at = _app("05_fastsurfer_cleanup.py", env, "synth_analyst", "analyst")
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = reloaded.spec.spec_hash
    at.run()
    at.selectbox(key="fs_cl_session").select(task.subject + "/" + task.session).run()
    at.selectbox(key="fs_cl_stage").select("seg").run()
    at.button(key="fs_cl_marker_btn").click().run()
    at.text_input(key="fs_cl_approval").set_value("cl-1")
    at.text_area(key="fs_cl_reason").set_value(REASON)
    at.text_input(key="fs_cl_token").set_value(
        "CLEANUP " + at.session_state["fs_cl_ref"]
    )
    at.button(key="fs_cl_prev_btn").click().run()
    assert not at.exception
    assert any("approval_actor_forbidden" in value for value in _texts(at))
    assert at.button(key="fs_cl_exec_btn").disabled is True
    assert tracker.calls == 0


def test_cleanup_reset_flag_is_admin_only(env, run, tracker):
    at = _app("05_fastsurfer_cleanup.py", env, "synth_analyst", "analyst")
    at.session_state[ui.SESSION_KEY_SPEC_HASH] = run.spec.spec_hash
    at.run()
    at.text_input(key="fs_cl_clr_approval").set_value("clr-1")
    at.text_area(key="fs_cl_clr_reason").set_value(REASON)
    at.button(key="fs_cl_clr_btn").click().run()
    assert not at.exception
    assert any("approval_actor_forbidden" in value for value in _texts(at))
