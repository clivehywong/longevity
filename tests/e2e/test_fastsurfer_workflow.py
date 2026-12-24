"""Browser coverage for the six FastSurfer ACT-HSVS workflow pages.

Everything runs against the **real** ``neuconn_app/app.py`` (through the
test-only launcher ``tests/e2e/fastsurfer_e2e_app.py``) on an isolated
synthetic project: controlled HOME/XDG/config/data/auth roots, a dynamic port,
no real data and never the fixed app ports.

The launcher replaces only the connection factory of the pure helper module, so
these tests can assert that rendering and navigating the pages opened **zero**
cluster connections and issued no destructive command.
"""

from __future__ import annotations

import copy
import json
import os
import re
import socket
import sys
from pathlib import Path

import pytest
import yaml
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "neuconn_app"))
sys.path.insert(0, str(REPO_ROOT))

from tests.e2e import conftest as cf  # noqa: E402

pytestmark = pytest.mark.slow

WRAPPER = Path(__file__).parent / "fastsurfer_e2e_app.py"
PASSWORD = "fastsurfer-e2e-password"
LONGEVITY_LABEL = "Synthetic Longevity"
PROJECT_ID = "longevity"
SYNTH_BASE = "/srv/synthetic-long"
PAGE_LABELS = (
    "FastSurfer Dashboard",
    "FastSurfer Upload & T1 Prep",
    "FastSurfer Processing",
    "FastSurfer Monitoring",
    "FastSurfer Download",
    "FastSurfer Cleanup",
)
FORBIDDEN_PORTS = {8500, 8501, 2222}


# ---------------------------------------------------------------------------
# Synthetic project
# ---------------------------------------------------------------------------


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    assert port not in FORBIDDEN_PORTS
    return port


def _deep_merge(base, overlay):
    merged = dict(copy.deepcopy(dict(base)))
    for key, value in dict(overlay).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _scrub(value):
    """Replace every absolute user path with a synthetic one."""

    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, str) and "/home/" in value:
        return re.sub(r"/home/[A-Za-z0-9._-]+/", "/srv/synthetic-user/", value)
    return value


def _write_config(root: Path, project_root: Path, port: int) -> Path:
    config_dir = REPO_ROOT / "neuconn_app" / "config"
    default = yaml.safe_load((config_dir / "default_config.yaml").read_text()) or {}
    project = yaml.safe_load((config_dir / "longevity_config.yaml").read_text()) or {}
    config = _scrub(_deep_merge(default, project))

    config["project_root"] = str(project_root)
    hpc = config.setdefault("hpc", {})
    hpc["enabled"] = True
    hpc["host"] = "127.0.0.1"
    hpc["port"] = port
    hpc["user"] = "e2euser"
    hpc["ssh_key"] = None
    remote = hpc.setdefault("remote_paths", {})
    remote["base"] = SYNTH_BASE
    remote["bids"] = "${base}/bids"
    remote["work"] = "${base}/work"
    images = hpc.setdefault("singularity_images", {})
    images["fastsurfer"] = "/srv/synthetic-long/software/fastsurfer-synth.sif"
    images["freesurfer_license"] = "/srv/synthetic-long/software/license.txt"
    slurm = hpc.setdefault("slurm", {})
    slurm["account"] = "synthetic_account"
    slurm["file_group"] = "synthetic_group"
    slurm["umask"] = "002"

    paths = config.setdefault("paths", {})
    paths["bids_dir"] = str(project_root / "bids")
    paths["derivatives_dir"] = str(project_root / "derivatives")
    paths["excluded_dir"] = str(project_root / "bids_excluded")
    paths["temp_dir"] = str(root / "tmp")
    paths["cache_dir"] = str(root / "cache")

    target = root / "longevity_config.yaml"
    target.write_text(yaml.safe_dump(config, sort_keys=True), encoding="utf-8")
    return target


def _write_bids(project_root: Path) -> None:
    bids = project_root / "bids"
    rows = ["participant_id\tsession\tgroup"]
    plan = {
        "sub-901": ("ses-01", "ses-02"),
        "sub-902": ("ses-01", "ses-02"),
        "sub-903": ("ses-01",),
        "sub-904": ("ses-01",),
    }
    for subject, sessions in plan.items():
        for session in sessions:
            rows.append(f"{subject}\t{session}\twalking")
            if subject == "sub-904":
                continue  # excluded: only present under bids_excluded
            anat = bids / subject / session / "anat"
            anat.mkdir(parents=True, exist_ok=True)
            for index in (1, 2):
                name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
                (anat / name).write_bytes(
                    f"synthetic-{subject}-{session}-{index}".encode("utf-8")
                )
    (bids / "participants.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    excluded = project_root / "bids_excluded" / "sub-904" / "ses-01" / "anat"
    excluded.mkdir(parents=True, exist_ok=True)
    (excluded / "sub-904_ses-01_run-01_T1w.nii.gz").write_bytes(b"synthetic-excluded")



def _seed_run(server) -> None:
    """Create one real local run record so every page renders its controls.

    Nothing is submitted and no connection is opened: the run is created from
    approved synthetic inputs with the local services only.
    """

    from utils import fastsurfer_approvals as ap
    from utils import fastsurfer_cohort_view as cv
    from utils import fastsurfer_run_service as rs
    from utils import fastsurfer_ui_helpers as ui
    from utils.fastsurfer_slurm import AttemptRecord
    from utils.fastsurfer_spec import APPROVED_AVERAGING_METHOD, T1Input
    from utils.fastsurfer_t1 import enumerate_t1_runs, sha256_path
    from utils.fastsurfer_t1_runner import T1EvidenceResult, save_verified_t1_bundle
    from utils.projects import Project
    from tests.test_fastsurfer_ui_helpers import _pools

    project_root = server["project_root"]
    config = yaml.safe_load(
        (server["root"] / "longevity_config.yaml").read_text(encoding="utf-8")
    )
    auth = {
        "users_file": str(server["root"] / "auth" / "users.yaml"),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }
    project = Project(
        id=PROJECT_ID,
        label=LONGEVITY_LABEL,
        root=project_root,
        config_path=server["root"] / "longevity_config.yaml",
        bids_dir=project_root / "bids",
        dicom_dir=project_root / "dicom",
        ingest_dir=project_root / ".neuconn" / "ingest",
        archive_dir=project_root / ".neuconn" / "dicom_archive",
        rules_path=REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml",
        roles=("admin",),
        expected_sessions=("ses-01", "ses-02"),
    )
    project.ensure_layout()

    reason = "Synthetic E2E run seed reason for the workflow pages"
    roster = [(subject, session) for subject in ("sub-901", "sub-902")
              for session in ("ses-01", "ses-02")]
    approvals = {}
    for subject, session in roster:
        runs = tuple(
            enumerate_t1_runs(
                bids_root=project.bids_dir, subject=subject, session=session,
                hash_file=sha256_path,
            )
        )
        ap.approve_geometry_input(
            project, subject=subject, session=session, runs=runs,
            method=ap.GEOMETRY_APPROVAL_METHOD, reason=reason, auth=auth,
            username="admin1", project_id=project.id,
        )
        evidence = cv.identity_evidence_for_session(project, subject, session)
        ap.approve_identity_input(
            project, subject=subject, session=session, identity_status="approved",
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
            reason=reason, auth=auth, username="admin1", project_id=project.id,
        )
        approvals[f"{subject}/{session}"] = ap.require_current_input_approvals(
            project, subject=subject, session=session, current_runs=runs,
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
        )

    inventory = cv.build_local_inventory(project, config)
    results = []
    t1_inputs = {}
    for subject, session in roster:
        runs = tuple(
            enumerate_t1_runs(
                bids_root=project.bids_dir, subject=subject, session=session,
                hash_file=sha256_path,
            )
        )
        current = approvals[f"{subject}/{session}"]
        t1_input = T1Input(
            subject=subject,
            session=session,
            runs=tuple(
                run.with_identity(status="approved", flags=()).to_t1_run()
                for run in runs
            ),
            average_relative_path=(
                f"{subject}/{session}/anat/{subject}_{session}_T1w_avg.nii.gz"
            ),
            average_sha256="f" * 64,
            averaging_method=APPROVED_AVERAGING_METHOD,
            provenance={"tool": "fsl_flirt_fslmerge_mean",
                        "tool_version": "6.0.7-stub"},
            geometry_approval_id=current.geometry_approval_id,
            identity_approval_id=current.identity_approval_id,
            pipeline_version="2.6.1",
        )
        t1_inputs[f"{subject}/{session}"] = t1_input
        results.append(
            T1EvidenceResult(
                session_id=f"{subject}/{session}",
                t1_input=t1_input,
                evidence={"tool_version": "6.0.7-stub"},
                remote_hashes={},
                plan_hash="e" * 64,
            )
        )
    save_verified_t1_bundle(
        ui.verified_t1_bundle_path(project, inventory.inventory_hash),
        inventory_hash=inventory.inventory_hash,
        results=results,
        replace_bundle=True,
    )

    spec = rs.build_run_spec(
        project,
        config,
        inventory=inventory,
        t1_inputs=t1_inputs,
        sif_path="/srv/synthetic-long/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        intent="execute",
    )
    rs.create_run(
        project,
        spec=spec,
        inventory_hash=inventory.inventory_hash,
        attempts={},
        default_attempt=AttemptRecord(attempt_id="a01"),
        pools=_pools(config),
        limits_caps={"configured_global_cap": 8},
        pre_run_existing_roots=(),
        reason=reason,
        auth=auth,
        username="admin1",
    )
    server["spec_hash"] = spec.spec_hash


@pytest.fixture(scope="module")
def fastsurfer_app_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("fastsurfer_e2e")
    project_root = root / PROJECT_ID
    (project_root / "bids").mkdir(parents=True, exist_ok=True)
    (project_root / "dicom").mkdir(parents=True, exist_ok=True)
    _write_bids(project_root)
    port = _closed_port()
    config_path = _write_config(root, project_root, port)

    conn_log = root / "connections.jsonl"
    cmd_log = root / "commands.jsonl"
    conn_log.write_text("", encoding="utf-8")
    cmd_log.write_text("", encoding="utf-8")

    registry = root / "projects.yaml"
    registry.write_text(
        "projects:\n"
        f"  {PROJECT_ID}:\n"
        f'    label: "{LONGEVITY_LABEL}"\n'
        f'    root: "{project_root}"\n'
        f'    config: "{config_path}"\n'
        f'    bids_dir: "{project_root / "bids"}"\n'
        f'    dicom_dir: "{project_root / "dicom"}"\n'
        f'    ingest_dir: "{project_root / ".neuconn" / "ingest"}"\n'
        f'    archive_dir: "{project_root / ".neuconn" / "dicom_archive"}"\n'
        '    roles: ["admin"]\n'
        '    expected_sessions: ["ses-01", "ses-02"]\n'
        "auth:\n"
        f'  users_file: "{root / "auth" / "users.yaml"}"\n'
        "  session_hours: 8\n"
        "  max_failed_attempts: 5\n"
        "  lockout_minutes: 15\n"
        "  min_password_length: 10\n",
        encoding="utf-8",
    )

    os.environ["NEUCONN_PROJECTS_CONFIG"] = str(registry)
    try:
        from utils.auth import create_user
        from utils.projects import auth_settings

        auth = auth_settings()
        for username, role in (
            ("admin1", "admin"),
            ("analyst1", "analyst"),
            ("ra1", "ra"),
        ):
            create_user(auth, username, PASSWORD, role=role, projects=[PROJECT_ID])
    finally:
        os.environ.pop("NEUCONN_PROJECTS_CONFIG", None)

    server_state = {
        "root": root,
        "project_root": project_root,
        "conn_log": conn_log,
        "cmd_log": cmd_log,
    }
    _seed_run(server_state)

    with cf.synthetic_streamlit_server(
        WRAPPER,
        root,
        log_name="fastsurfer_workflow_app",
        env_overrides={
            "NEUCONN_PROJECTS_CONFIG": str(registry),
            "NEUCONN_ACTIVE_PROJECT": PROJECT_ID,
            "FS_E2E_CONN_LOG": str(conn_log),
            "FS_E2E_CMD_LOG": str(cmd_log),
        },
        cwd=REPO_ROOT,
    ) as base_url:
        yield {
            "base_url": base_url,
            "root": root,
            "project_root": project_root,
            "conn_log": conn_log,
            "cmd_log": cmd_log,
            "spec_hash": server_state.get("spec_hash", ""),
        }


@pytest.fixture()
def logs(fastsurfer_app_server):
    conn_log = fastsurfer_app_server["conn_log"]
    cmd_log = fastsurfer_app_server["cmd_log"]
    conn_log.write_text("", encoding="utf-8")
    cmd_log.write_text("", encoding="utf-8")
    return fastsurfer_app_server


def _connections(server) -> int:
    text = server["conn_log"].read_text(encoding="utf-8").strip()
    return len(text.splitlines()) if text else 0


def _commands(server) -> list[str]:
    text = server["cmd_log"].read_text(encoding="utf-8").strip()
    if not text:
        return []
    return [json.loads(line)["command"] for line in text.splitlines()]


# ---------------------------------------------------------------------------
# Browser helpers
# ---------------------------------------------------------------------------


def _sign_in(page, base_url: str, username: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in", exact=True).wait_for(timeout=60_000)
    page.wait_for_timeout(1_000)
    selectboxes = page.locator('[data-testid="stSelectbox"]')
    if selectboxes.count():
        selectboxes.first.click()
        page.get_by_role("option", name=LONGEVITY_LABEL).click()
    page.locator('input[type="text"]').first.fill(username)
    page.locator('input[type="password"]').first.fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.locator('[data-testid="stSidebar"]').wait_for(timeout=60_000)


def _open_dmri_preprocessing(page) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    sidebar.get_by_text("dMRI Analysis", exact=False).click()
    sidebar.get_by_text("Preprocessing", exact=False).first.wait_for(timeout=30_000)


def _select_page(page, label: str) -> None:
    sidebar = page.locator('[data-testid="stSidebar"]')
    box = sidebar.locator('[data-testid="stSelectbox"]').filter(has_text="Preprocessing:")
    box.wait_for(timeout=30_000)
    box.click()
    page.get_by_role("option", name=label, exact=True).click()


def _exceptions(page) -> int:
    return page.locator('[data-testid="stException"]').count()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_admin_opens_all_six_pages_without_hpc_or_exceptions(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "admin1")
    _open_dmri_preprocessing(page)
    for label in PAGE_LABELS:
        _select_page(page, label)
        expect(page.get_by_role("heading", name=label, exact=True)).to_be_visible(
            timeout=30_000
        )
        expect(page.get_by_text("fastsurfer-act-hsvs.md", exact=False).first).to_be_visible(
            timeout=30_000
        )
        assert _exceptions(page) == 0, label
    assert _connections(server) == 0


def test_ra_cannot_see_the_dmri_category(page, logs):
    _sign_in(page, logs["base_url"], "ra1")
    sidebar = page.locator('[data-testid="stSidebar"]')
    radio = sidebar.locator('[data-testid="stRadio"]').first
    radio.wait_for(timeout=30_000)
    assert "dMRI Analysis" not in radio.inner_text()


def test_analyst_can_open_the_fastsurfer_pages(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "analyst1")
    _open_dmri_preprocessing(page)
    for label in ("FastSurfer Dashboard", "FastSurfer Processing"):
        _select_page(page, label)
        expect(page.get_by_role("heading", name=label, exact=True)).to_be_visible(
            timeout=30_000
        )
    body = page.locator("body").inner_text()
    assert "Analysis access requires" not in body
    assert "Administrator access required" not in body
    assert _exceptions(page) == 0
    assert _connections(server) == 0


def _table_text(page) -> str:
    frame = page.locator('[data-testid="stDataFrame"]').first
    frame.wait_for(timeout=30_000)
    return frame.text_content() or ""


def test_dashboard_rescan_filter_and_exclusion_label(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "admin1")
    _open_dmri_preprocessing(page)
    _select_page(page, "FastSurfer Dashboard")
    page.get_by_role("button", name="Rescan dashboard", exact=True).click()
    page.wait_for_timeout(2_000)
    text = _table_text(page)
    assert "sub-901" in text
    assert "Excluded" in text

    filter_box = page.locator('[data-testid="stSelectbox"]').filter(
        has_text="Filter by completion status"
    )
    filter_box.click()
    page.get_by_role("option", name="Excluded", exact=True).click()
    page.wait_for_timeout(2_000)
    filtered = _table_text(page)
    assert "Excluded" in filtered
    assert "sub-901" not in filtered

    assert _exceptions(page) == 0
    assert _connections(server) == 0


def test_approval_gate_reason_and_hash_chained_ledger(page, logs):
    server = logs
    ledger = server["project_root"] / ".neuconn" / "audit" / "fastsurfer_approvals.jsonl"
    _sign_in(page, server["base_url"], "admin1")
    _open_dmri_preprocessing(page)
    _select_page(page, "FastSurfer Upload & T1 Prep")

    assert ledger.is_file()
    before = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]

    reason = page.get_by_role("textbox", name="Approval reason")
    reason.wait_for(timeout=30_000)
    reason.fill("short")
    page.get_by_role("button", name="Approve FastSurfer geometry", exact=True).click()
    expect(
        page.get_by_text("reason must document at least 10 characters", exact=False).first
    ).to_be_visible(timeout=30_000)
    after_short = [
        json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()
    ]
    assert len(after_short) == len(before)

    reason.fill("Reviewed the synthetic T1 runs for this pilot")
    page.get_by_role("button", name="Approve FastSurfer geometry", exact=True).click()
    expect(page.get_by_text("Approval recorded or reused", exact=False)).to_be_visible(
        timeout=30_000
    )
    events = [
        json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()
    ]
    # An identical payload is reused without appending; a different payload appends.
    assert len(events) in (len(before), len(before) + 1)
    for index, event in enumerate(events):
        assert "event_hash" in event
        assert "prev_hash" in event
        if index:
            assert event["prev_hash"] == events[index - 1]["event_hash"]
    assert events[-1]["kind"] in ("geometry_input", "identity_input")
    assert _exceptions(page) == 0
    assert _connections(server) == 0


def test_processing_capability_gate_blocks_execution(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "analyst1")
    _open_dmri_preprocessing(page)
    _select_page(page, "FastSurfer Processing")
    expect(page.get_by_text("Real execution is blocked", exact=False)).to_be_visible(
        timeout=30_000
    )

    page.get_by_role("textbox", name="Remote SIF path").fill(
        "/srv/synthetic-long/software/fastsurfer-synth.sif"
    )
    page.get_by_role("textbox", name="SIF digest value").fill("b" * 64)
    page.get_by_role("textbox", name="Image target reason").fill(
        "Synthetic E2E image target for the gate test"
    )
    page.get_by_role("button", name="Record FastSurfer image target", exact=True).click()
    expect(page.get_by_text("Image target recorded", exact=False)).to_be_visible(
        timeout=30_000
    )

    from tests.test_fastsurfer_ui_helpers import rs_image_metadata  # local import

    metadata = rs_image_metadata(
        yaml.safe_load((server["root"] / "longevity_config.yaml").read_text())
    )
    page.get_by_role("textbox", name="Evidence image digest").fill(
        metadata["image_sha256"]
    )
    page.get_by_role("textbox", name="Evidence SIF digest").fill("b" * 64)
    kind_box = page.locator('[data-testid="stSelectbox"]').filter(
        has_text="Select evidence kind"
    )
    kind_box.click()
    page.get_by_role("option", name="synthetic", exact=True).click()
    page.get_by_role("textbox", name="Verification bundle digest").fill("a" * 64)
    page.get_by_role("textbox", name="Verification timestamp").fill(
        "2026-01-01T00:00:00+00:00"
    )
    page.get_by_role("textbox", name="Capability reason").fill(
        "Synthetic E2E capability evidence for the gate test"
    )
    page.get_by_role("button", name="Record FastSurfer capability evidence", exact=True).click()
    expect(
        page.get_by_text("Synthetic capability evidence is present", exact=False)
    ).to_be_visible(timeout=30_000)
    expect(page.get_by_text("Real execution is blocked", exact=False)).to_be_visible(
        timeout=30_000
    )
    assert _exceptions(page) == 0
    assert _connections(server) == 0


def test_cleanup_preview_needs_the_exact_token_and_stays_local(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "admin1")
    _open_dmri_preprocessing(page)
    _select_page(page, "FastSurfer Cleanup")

    execute = page.get_by_role("button", name="Clean up HPC work files", exact=True)
    expect(execute).to_be_disabled(timeout=30_000)

    page.get_by_role("textbox", name="Approval reference value").fill("cl-e2e-1")
    page.get_by_role("textbox", name="Action decision reason").fill(
        "Synthetic E2E cleanup preview reason"
    )
    page.get_by_role("textbox", name="Confirmation text").fill("WRONG TOKEN")
    page.get_by_role("button", name="Preview staging removal plan", exact=True).click()
    expect(page.get_by_text("cleanup_token_invalid", exact=False)).to_be_visible(
        timeout=30_000
    )
    expect(execute).to_be_disabled(timeout=30_000)

    assert _exceptions(page) == 0
    assert _connections(server) == 0
    assert not [item for item in _commands(server) if "rm -rf" in item]


def test_analyst_is_denied_an_admin_cleanup_preview(page, logs):
    server = logs
    _sign_in(page, server["base_url"], "analyst1")
    _open_dmri_preprocessing(page)
    _select_page(page, "FastSurfer Cleanup")

    page.get_by_role("textbox", name="Approval reference value").fill("cl-e2e-2")
    page.get_by_role("textbox", name="Action decision reason").fill(
        "Synthetic E2E cleanup preview reason"
    )
    page.get_by_role("textbox", name="Confirmation text").fill("CLEANUP anything")
    page.get_by_role("button", name="Preview staging removal plan", exact=True).click()
    expect(page.get_by_text("approval_actor_forbidden", exact=False)).to_be_visible(
        timeout=30_000
    )
    expect(
        page.get_by_role("button", name="Clean up HPC work files", exact=True)
    ).to_be_disabled(timeout=30_000)
    assert _connections(server) == 0
