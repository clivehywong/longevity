"""Unit tests for the pure FastSurfer UI helper module.

Everything is synthetic and lives in ``tmp_path``: no real project, no real
users file, no cluster, no container and no real subject.  The module under test
never imports Streamlit and never creates a widget, which is asserted here.
"""

from __future__ import annotations

import ast
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from utils import fastsurfer_ui_helpers as ui  # noqa: E402
from utils import fastsurfer_approvals as ap  # noqa: E402
from utils import fastsurfer_cohort_view as cv  # noqa: E402
from utils import fastsurfer_run_service as rs  # noqa: E402
from utils.fastsurfer_approvals import ServiceRefusal  # noqa: E402
from utils.fastsurfer_qc import evaluate_fastsurfer_qc  # noqa: E402
from utils.fastsurfer_refusals import (  # noqa: E402
    AdapterRefused,
    AdapterRefusal,
    ReconciliationRequired,
    WorkflowRefused,
    WorkflowRefusal,
)
from utils.fastsurfer_scheduler import (  # noqa: E402
    BlockedTask,
    SchedulerDecision,
    SubmissionAction,
)
from utils.fastsurfer_slurm import (  # noqa: E402
    STAGE_SEG,
    STAGE_SURF,
    AttemptRecord,
    build_stage_dag,
)
from utils.fastsurfer_spec import (  # noqa: E402
    APPROVED_AVERAGING_METHOD,
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    ImageCapabilityEvidence,
    NodeCapability,
    PoolCapability,
    Refusal,
    SpecRefused,
    T1Input,
)
from utils.fastsurfer_state import TaskRecord, save_state  # noqa: E402
from utils.fastsurfer_t1 import enumerate_t1_runs, sha256_path  # noqa: E402
from utils.fastsurfer_t1_runner import (  # noqa: E402
    T1PrepReconciliationRequired,
    T1PrepSubmissionOutcome,
    T1UploadReport,
)
from utils.fastsurfer_transfer import DOWNLOAD_VERIFIED_FILENAME  # noqa: E402
from utils.projects import Project  # noqa: E402

SUBJECTS = ("sub-901", "sub-902")
SESSIONS = ("ses-01", "ses-02")
REASON = "synthetic ui helper reason for the test"
SIF_PATH = "/srv/synthetic/software/fastsurfer-synth.sif"
SIF_SHA = "b" * 64
INVENTORY_HASH = "c" * 64
HELPER_PATH = REPO_ROOT / "neuconn_app" / "utils" / "fastsurfer_ui_helpers.py"


# ---------------------------------------------------------------------------
# Synthetic project, configuration and accounts
# ---------------------------------------------------------------------------


def _deep_merge(base, overlay):
    merged = dict(copy.deepcopy(dict(base)))
    for key, value in dict(overlay).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _real_config():
    config_dir = REPO_ROOT / "neuconn_app" / "config"
    default = yaml.safe_load((config_dir / "default_config.yaml").read_text()) or {}
    project = yaml.safe_load((config_dir / "longevity_config.yaml").read_text()) or {}
    return _deep_merge(default, project)


def _make_config(project_root, base="/srv/synthetic/project"):
    config = _real_config()
    config["project_root"] = str(project_root)
    hpc = config.setdefault("hpc", {})
    hpc["host"] = "synthetic-host"
    hpc["user"] = "synthuser"
    hpc["port"] = 2222
    hpc["ssh_key"] = None
    remote = hpc.setdefault("remote_paths", {})
    remote["base"] = base
    remote["bids"] = "${base}/bids"
    remote["work"] = "${base}/work"
    images = hpc.setdefault("singularity_images", {})
    images["fastsurfer"] = SIF_PATH
    images["freesurfer_license"] = "/srv/synthetic/software/license.txt"
    slurm = hpc.setdefault("slurm", {})
    slurm["account"] = "synth_account"
    slurm["file_group"] = "synth_group"
    slurm["umask"] = "002"
    paths = config.setdefault("paths", {})
    paths["temp_dir"] = "/tmp/synthetic-neuconn"
    paths["cache_dir"] = "/tmp/synthetic-neuconn-cache"
    return config


def _make_project(tmp_path):
    root = Path(tmp_path) / "project"
    project = Project(
        id="synthproj",
        label="Synthetic Project",
        root=root,
        config_path=root / "config.yaml",
        bids_dir=root / "bids",
        dicom_dir=root / "dicom",
        ingest_dir=root / ".neuconn" / "ingest",
        archive_dir=root / ".neuconn" / "dicom_archive",
        rules_path=root / "ingest_rules.yaml",
        roles=("admin", "analyst"),
        description="SYNTHETIC project for UI helper tests.",
        expected_sessions=SESSIONS,
    )
    project.ensure_layout()
    rules = REPO_ROOT / "neuconn_app" / "config" / "ingest_rules_longevity.yaml"
    if rules.is_file():
        project.rules_path.write_text(rules.read_text(encoding="utf-8"), encoding="utf-8")
    return project


def _make_auth(project):
    users = {
        "synth_admin": {"role": "admin", "projects": [], "display_name": "Admin",
                        "disabled": False, "permissions": []},
        "synth_analyst": {"role": "analyst", "projects": [project.id],
                          "display_name": "Analyst", "disabled": False,
                          "permissions": []},
        "synth_ra": {"role": "ra", "projects": [project.id], "display_name": "RA",
                     "disabled": False, "permissions": []},
    }
    users_file = Path(project.auth_root) / "users.yaml"
    users_file.parent.mkdir(parents=True, exist_ok=True)
    users_file.write_text(yaml.safe_dump({"users": users}, sort_keys=True), encoding="utf-8")
    return {
        "users_file": str(users_file),
        "session_hours": 8,
        "max_failed_attempts": 5,
        "lockout_minutes": 15,
        "min_password_length": 10,
    }


def _make_bids(project, runs=2):
    lines = ["participant_id\tsession\tgroup"]
    for subject in SUBJECTS:
        for session in SESSIONS:
            anat = Path(project.bids_dir) / subject / session / "anat"
            anat.mkdir(parents=True, exist_ok=True)
            for index in range(1, runs + 1):
                name = f"{subject}_{session}_run-{index:02d}_T1w.nii.gz"
                (anat / name).write_bytes(
                    f"synthetic-{subject}-{session}-{index}".encode("utf-8")
                )
            lines.append(f"{subject}\t{session}\twalking")
    (Path(project.bids_dir) / "participants.tsv").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def _pools(config):
    resources = config["hpc"]["resources"]
    pools = []
    for name in resources["gpu_partitions"]:
        pools.append(
            PoolCapability(
                partition=str(name),
                device_class=DEVICE_CLASS_GPU,
                verified=True,
                verification_hash="d" * 64,
                time_limit="1-00:00:00",
                gres="gpu:1",
                nodes=(NodeCapability(name=f"{name}-node-01", gpu_model="SynthGPU-A",
                                      gpu_count=4, driver_version="999.99",
                                      runtime_version="12.9"),),
                notes=("SYNTHETIC pool record.",),
            )
        )
    for name in resources["cpu_partitions"]:
        pools.append(
            PoolCapability(
                partition=str(name),
                device_class=DEVICE_CLASS_CPU,
                verified=True,
                verification_hash="e" * 64,
                time_limit="2-00:00:00",
                gres="",
                nodes=(NodeCapability(name=f"{name}-node-01", gpu_model="",
                                      gpu_count=0),),
                notes=("SYNTHETIC pool record.",),
            )
        )
    return tuple(pools)


def _evidence(config, *, device, supports_nv, surfaces_supported, kind):
    metadata = rs_image_metadata(config)
    return ImageCapabilityEvidence(
        image_version=metadata["image_version"],
        image_sha256=metadata["image_sha256"],
        sif_sha256=SIF_SHA,
        device=device,
        supports_nv=supports_nv,
        surfaces_supported=surfaces_supported,
        verification_evidence_hash=ap.hash_payload({"device": device, "kind": kind}),
        evidence_kind=kind,
        verified_at="2026-01-01T00:00:00+00:00",
        notes=("SYNTHETIC test evidence.",),
    )


def rs_image_metadata(config):
    from utils.fastsurfer_workflow import ImageMetadata

    metadata = ImageMetadata.from_config(config)
    return {
        "image_version": metadata.image_version,
        "image_sha256": metadata.digest("manifest").split(":", 1)[1].lower(),
    }


def _record_approvals(project, auth):
    approvals = {}
    for subject in SUBJECTS:
        for session in SESSIONS:
            runs = tuple(
                enumerate_t1_runs(
                    bids_root=project.bids_dir,
                    subject=subject,
                    session=session,
                    hash_file=sha256_path,
                )
            )
            ap.approve_geometry_input(
                project,
                subject=subject,
                session=session,
                runs=runs,
                method=ap.GEOMETRY_APPROVAL_METHOD,
                reason=REASON,
                auth=auth,
                username="synth_analyst",
                project_id=project.id,
            )
            evidence = cv.identity_evidence_for_session(project, subject, session)
            ap.approve_identity_input(
                project,
                subject=subject,
                session=session,
                identity_status="approved",
                identity_evidence_sha256=evidence["identity_evidence_sha256"],
                reason=REASON,
                auth=auth,
                username="synth_analyst",
                project_id=project.id,
            )
            approvals[f"{subject}/{session}"] = ap.require_current_input_approvals(
                project,
                subject=subject,
                session=session,
                current_runs=runs,
                identity_evidence_sha256=evidence["identity_evidence_sha256"],
            )
    return approvals


def _t1_inputs(project, approvals):
    inputs = {}
    for subject in SUBJECTS:
        for session in SESSIONS:
            runs = tuple(
                enumerate_t1_runs(
                    bids_root=project.bids_dir,
                    subject=subject,
                    session=session,
                    hash_file=sha256_path,
                )
            )
            current = approvals[f"{subject}/{session}"]
            inputs[f"{subject}/{session}"] = T1Input(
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
    return inputs


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def project(tmp_path):
    return _make_project(tmp_path)


@pytest.fixture()
def auth(project):
    return _make_auth(project)


@pytest.fixture()
def config(project):
    return _make_config(project.root)


@pytest.fixture()
def bids(project):
    _make_bids(project)


@pytest.fixture()
def roster(project, auth, config, bids):
    approvals = _record_approvals(project, auth)
    inventory = cv.build_local_inventory(project, config)
    return {"approvals": approvals, "inventory": inventory,
            "t1_inputs": _t1_inputs(project, approvals)}


@pytest.fixture()
def spec(project, config, roster):
    return rs.build_run_spec(
        project,
        config,
        inventory=roster["inventory"],
        t1_inputs=roster["t1_inputs"],
        sif_path=SIF_PATH,
        sif_sha256=SIF_SHA,
        intent="execute",
    )


@pytest.fixture()
def run(project, auth, config, spec):
    for device, nv, surfaces in (("cuda", True, True), ("cpu", False, True)):
        rs.record_capability_evidence(
            project,
            evidence=_evidence(config, device=device, supports_nv=nv,
                               surfaces_supported=surfaces,
                               kind=EVIDENCE_RECORDED),
            reason=REASON,
            auth=auth,
            username="synth_admin",
            config=config,
        )
    rs.create_run(
        project,
        spec=spec,
        inventory_hash=INVENTORY_HASH,
        attempts={},
        default_attempt=AttemptRecord(attempt_id="a01"),
        pools=_pools(config),
        limits_caps={"configured_global_cap": 8},
        pre_run_existing_roots=(),
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    return rs.load_run(project, spec.spec_hash)


# ---------------------------------------------------------------------------
# Constants and structure
# ---------------------------------------------------------------------------


def test_page_options_are_the_six_navigation_labels():
    assert ui.PAGE_OPTIONS == (
        "FastSurfer Dashboard",
        "FastSurfer Upload & T1 Prep",
        "FastSurfer Processing",
        "FastSurfer Monitoring",
        "FastSurfer Download",
        "FastSurfer Cleanup",
    )


def test_modules_cover_every_page_option():
    assert set(ui.MODULES) == set(ui.PAGE_OPTIONS)
    for label, (module_name, filename) in ui.MODULES.items():
        assert module_name
        assert filename.endswith(".py")
        assert (REPO_ROOT / "neuconn_app" / "pages_fastsurfer" / filename).is_file(), label


def test_badges_follow_the_documented_traffic_light():
    assert ui.BADGE_NOT_STARTED == "⚪ not started"
    assert ui.BADGE_IN_PROGRESS == "🔄 in progress"
    assert ui.BADGE_COMPLETED == "✅ completed"
    assert ui.BADGE_FAILED == "❌ failed"


def test_session_key_is_stable():
    assert ui.SESSION_KEY_SPEC_HASH == "fastsurfer_selected_spec_hash"


def test_helper_module_never_imports_streamlit_or_creates_widgets():
    tree = ast.parse(HELPER_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("streamlit"), alias.name
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("streamlit"), node.module
        if isinstance(node, ast.Attribute):
            assert node.attr not in {
                "button", "selectbox", "multiselect", "checkbox", "radio",
                "text_input", "text_area", "number_input", "slider",
                "form_submit_button", "download_button",
            }, node.attr


def test_helper_module_import_does_not_load_the_transport():
    code = (
        "import sys; sys.path.insert(0, %r);"
        "import utils.fastsurfer_ui_helpers;"
        "assert 'utils.hpc' not in sys.modules;"
        "assert 'streamlit' not in sys.modules;"
        "print('ok')" % str(REPO_ROOT / "neuconn_app")
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


# ---------------------------------------------------------------------------
# open_hpc_connection
# ---------------------------------------------------------------------------


class _FakeConnection:
    def __init__(self, config, *, fail=False):
        self.config = config
        self.fail = fail
        self.connected = False
        self.disconnected = False

    def connect(self):
        if self.fail:
            raise ConnectionError("synthetic connect failure")
        self.connected = True
        return True

    def disconnect(self):
        self.disconnected = True


def test_open_hpc_connection_connects_and_disconnects(monkeypatch):
    from utils import hpc

    created = {}

    def factory(config):
        created["config"] = config
        created["connection"] = _FakeConnection(config)
        return created["connection"]

    monkeypatch.setattr(hpc, "HPCConnection", factory)
    monkeypatch.setattr(
        hpc.HPCConfig, "from_config", classmethod(lambda cls, cfg: {"raw": cfg})
    )

    with ui.open_hpc_connection({"hpc": {"host": "synthetic"}}) as connection:
        assert connection is created["connection"]
        assert connection.connected is True
    assert created["connection"].disconnected is True


def test_open_hpc_connection_disconnects_after_a_failed_connect(monkeypatch):
    from utils import hpc

    holder = {}

    def factory(config):
        holder["connection"] = _FakeConnection(config, fail=True)
        return holder["connection"]

    monkeypatch.setattr(hpc, "HPCConnection", factory)
    monkeypatch.setattr(
        hpc.HPCConfig, "from_config", classmethod(lambda cls, cfg: {"raw": cfg})
    )

    with pytest.raises(ConnectionError):
        with ui.open_hpc_connection({"hpc": {}}):
            pass
    assert holder["connection"].disconnected is True


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "user,expected",
    [
        ({"username": "synth_admin"}, "synth_admin"),
        ({"username": "  spaced  "}, "spaced"),
        ({"username": None}, ""),
        ({}, ""),
        (None, ""),
        ("not a mapping", ""),
    ],
)
def test_session_username(user, expected):
    assert ui.session_username(user) == expected


def test_short_hash():
    assert ui.short_hash("abcdef0123456789") == "abcdef012345"
    assert ui.short_hash("abc", 2) == "ab"
    assert ui.short_hash("") == ""
    assert ui.short_hash(None) == ""


@pytest.mark.parametrize("bad", [0, -1, True, "3", 1.5])
def test_short_hash_rejects_a_non_positive_length(bad):
    with pytest.raises(ValueError):
        ui.short_hash("abc", bad)


def test_safe_error_text_for_a_service_refusal():
    text = ui.safe_error_text(ServiceRefusal("approval_stale_or_missing", "no approval"))
    assert text == "[approval_stale_or_missing] no approval"


def test_safe_error_text_includes_nested_refusals():
    refusal = ServiceRefusal(
        "service_input_invalid",
        "bad input",
        refusals=(Refusal(code="snapshot_invalid", message="job missing", details={}),),
    )
    text = ui.safe_error_text(refusal)
    assert "[service_input_invalid] bad input" in text
    assert "[snapshot_invalid] job missing" in text


def test_safe_error_text_for_spec_workflow_and_adapter_refusals():
    spec_text = ui.safe_error_text(
        SpecRefused((Refusal(code="snapshot_invalid", message="bad", details={}),))
    )
    assert "[snapshot_invalid] bad" in spec_text

    workflow_text = ui.safe_error_text(
        WorkflowRefused((WorkflowRefusal(code="cohort_session_absent",
                                         message="absent", details={}),))
    )
    assert "[cohort_session_absent] absent" in workflow_text

    adapter_text = ui.safe_error_text(
        AdapterRefused((AdapterRefusal(code="adapter_command_failed",
                                       message="failed", details={}),))
    )
    assert "[adapter_command_failed] failed" in adapter_text


def test_safe_error_text_prepends_the_uncertain_banner():
    outcome = T1PrepSubmissionOutcome(
        record_key="k", plan_hash="p", phase="uncertain", job_name="fs_t1p_x"
    )
    text = ui.safe_error_text(
        T1PrepReconciliationRequired("sbatch did not return", outcome=outcome)
    )
    assert text.startswith("UNCERTAIN SUBMISSION")
    assert "Do NOT resubmit" in text

    text2 = ui.safe_error_text(ReconciliationRequired("sbatch did not return"))
    assert text2.startswith("UNCERTAIN SUBMISSION")


def test_safe_error_text_for_permission_and_generic_errors():
    assert "denied" in ui.safe_error_text(PermissionError("denied"))
    generic = ui.safe_error_text(ValueError("plain\x00error"))
    assert generic == "ValueError: plain error"
    assert "\x00" not in generic


def test_safe_error_text_is_capped():
    text = ui.safe_error_text(ServiceRefusal("service_input_invalid", "x" * 5000))
    assert len(text) <= 2000
    assert text.endswith("...")


def test_safe_error_text_accepts_a_non_exception():
    assert ui.safe_error_text("plain text") == "plain text"


@pytest.mark.parametrize(
    "status,expected",
    [
        ("completed", ui.BADGE_COMPLETED),
        ("COMPLETED", ui.BADGE_COMPLETED),
        ("running", ui.BADGE_IN_PROGRESS),
        ("PENDING", ui.BADGE_IN_PROGRESS),
        ("submitted", ui.BADGE_IN_PROGRESS),
        ("planned", ui.BADGE_IN_PROGRESS),
        ("queued", ui.BADGE_IN_PROGRESS),
        ("failed", ui.BADGE_FAILED),
        ("FAILED", ui.BADGE_FAILED),
        ("cancelled", ui.BADGE_FAILED),
        ("TIMEOUT", ui.BADGE_FAILED),
        ("", ui.BADGE_NOT_STARTED),
        ("unknown-state", ui.BADGE_NOT_STARTED),
    ],
)
def test_session_status_badge_mapping(status, expected):
    assert ui.session_status_badge(status) == expected


def test_session_status_badge_marks_an_excluded_session():
    badge = ui.session_status_badge(
        "completed", excluded_reason="bids_excluded_subject_dir"
    )
    assert "Excluded" in badge
    assert "bids_excluded_subject_dir" in badge


def test_session_status_badge_ignores_identity_for_the_badge():
    assert ui.session_status_badge(
        "completed", identity_status="review_required"
    ) == ui.BADGE_COMPLETED


def test_session_status_badge_for_a_non_included_session():
    assert ui.session_status_badge("completed", included=False) == ui.BADGE_NOT_STARTED


@pytest.mark.parametrize(
    "statuses,expected",
    [
        ((), "not_started"),
        (("completed", "completed"), "completed"),
        (("completed", "failed"), "failed"),
        (("completed", "running"), "running"),
        (("completed", "pending"), "running"),
    ],
)
def test_aggregate_session_status(statuses, expected):
    assert ui.aggregate_session_status(list(statuses)) == expected


# ---------------------------------------------------------------------------
# Cleanup identifiers and signatures
# ---------------------------------------------------------------------------


def test_new_cleanup_id_shape_and_validation():
    for kind in ("staging", "t1prep"):
        value = ui.new_cleanup_id(kind)
        assert value.startswith(f"cl-{kind}-")
        assert len(value) == len(f"cl-{kind}-") + 12
    with pytest.raises(ValueError):
        ui.new_cleanup_id("outputs")
    assert ui.new_cleanup_id("staging") != ui.new_cleanup_id("staging")


def _signature(**overrides):
    values = {
        "spec_hash": "a" * 64,
        "target_kind": "staging",
        "session_id": "sub-901/ses-01",
        "attempt_id": "a01",
        "download_verified_path": "/tmp/marker.json",
        "cleanup_id": "cl-staging-1",
        "token": "CLEANUP cl-staging-1",
        "approval_id": "cl-1",
        "reason": REASON,
    }
    values.update(overrides)
    return ui.cleanup_preview_signature(**values)


def test_cleanup_preview_signature_is_stable_and_field_sensitive():
    base = _signature()
    assert base == _signature()
    for field, value in (
        ("spec_hash", "b" * 64),
        ("target_kind", "t1prep"),
        ("session_id", "sub-901/ses-02"),
        ("attempt_id", "a02"),
        ("download_verified_path", "/tmp/other.json"),
        ("cleanup_id", "cl-staging-2"),
        ("token", "CLEANUP cl-staging-2"),
        ("approval_id", "cl-2"),
        ("reason", REASON + " changed"),
    ):
        assert _signature(**{field: value}) != base, field


def test_verified_t1_bundle_path_requires_a_hash():
    project = _make_project(Path("/tmp/does-not-matter"))
    path = ui.verified_t1_bundle_path(project, "A" * 64)
    assert path.name == ("a" * 64) + ".json"
    assert path.parent.name == "t1_verified"
    assert not path.exists()
    for bad in ("", "abc", "z" * 64, "a" * 63):
        with pytest.raises(ValueError):
            ui.verified_t1_bundle_path(project, bad)


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def test_dashboard_rows_cover_every_inventory_session(project, config, roster):
    inventory = roster["inventory"]
    rows = ui.dashboard_rows(project, config, inventory, {})
    assert len(rows) == len(inventory.entries)
    assert {row["Subject"] for row in rows} == set(SUBJECTS)
    assert all(row["Approvals current"] == "yes" for row in rows)
    assert all(row["Status"] == ui.BADGE_NOT_STARTED for row in rows)


def test_dashboard_rows_report_a_missing_approval(project, config, roster):
    inventory = roster["inventory"]
    rows = ui.dashboard_rows(project, config, inventory, {})
    target = f"{SUBJECTS[0]}/{SESSIONS[0]}"
    for key, event in list(ap.current_state(project).active.items()):
        if key[1] == SUBJECTS[0] and key[2] == SESSIONS[0]:
            ap.revoke_approval(
                project,
                target_approval_id=event[-1]["approval_id"],
                reason=REASON,
                auth=_make_auth(project),
                username="synth_analyst",
                project_id=project.id,
            )
    rows = ui.dashboard_rows(project, config, inventory, {})
    row = next(item for item in rows if item["Session id"] == target)
    assert row["Approvals current"] == "no"
    assert row["Approval status"] == "approval_stale_or_missing"


def test_dashboard_rows_label_an_excluded_session(project, config, roster):
    inventory = roster["inventory"]
    excluded = {f"{SUBJECTS[0]}/{SESSIONS[0]}": "bids_excluded_session_dir"}
    rows = ui.dashboard_rows(project, config, inventory, excluded)
    row = next(
        item for item in rows if item["Session id"] == f"{SUBJECTS[0]}/{SESSIONS[0]}"
    )
    assert "Excluded" in row["Status"]
    assert row["Excluded reason"] == "bids_excluded_session_dir"


def test_pool_rows(config):
    rows = ui.pool_rows(_pools(config))
    assert rows
    assert {row["Device class"] for row in rows} == {DEVICE_CLASS_GPU, DEVICE_CLASS_CPU}
    assert all(row["Verified"] == "yes" for row in rows)
    assert all(isinstance(row["Nodes"], int) for row in rows)


def test_pool_rows_of_nothing():
    assert ui.pool_rows(()) == []


def test_refusal_summary_rows_handles_objects_and_dicts():
    rows = ui.refusal_summary_rows(
        [
            Refusal(code="snapshot_invalid", message="first", details={}),
            {"code": "b", "message": "second"},
            object(),
        ]
    )
    assert rows[0] == {"Code": "snapshot_invalid", "Message": "first"}
    assert rows[1] == {"Code": "b", "Message": "second"}
    assert rows[2] == {"Code": "", "Message": ""}


def test_action_and_blocked_rows():
    action = SubmissionAction(
        action_key="act-1",
        task_key="sub-901/ses-01/seg",
        attempt_id="a01",
        approval_id="",
        stage="seg",
        device_class="gpu",
        device="cuda",
        pool="shared_gpu_l40",
        partition="shared_gpu_l40",
        partition_allowlist=("shared_gpu_l40",),
        gres="gpu:1",
        expected_gpu_models=("SynthGPU-A",),
        submission_key="submission-key-1",
        upstream_task_key="",
        upstream_attempt_id="",
        manifest_gate="",
        reason="",
    )
    blocked = BlockedTask(
        task_key="sub-901/ses-01/surf",
        attempt_id="a01",
        stage="surf",
        reason="waiting_upstream",
        detail="waiting",
    )
    decision = SchedulerDecision(
        sequence=1,
        spec_hash="a" * 64,
        config_hash="b" * 64,
        snapshot_hash="c" * 64,
        actions=(action,),
        blocked=(blocked,),
        pool_caps={},
        pool_occupancy={},
        global_cap=1,
        global_occupancy=0,
        paused=False,
        pause_reason="",
    )
    action_table = ui.action_rows(decision)
    assert action_table[0]["Action key"] == "act-1"
    assert action_table[0]["GRES"] == "gpu:1"
    blocked_table = ui.blocked_rows(decision)
    assert blocked_table[0]["Reason"] == "waiting_upstream"


def test_qc_rows():
    report = evaluate_fastsurfer_qc(stage="seg", present_files=())
    rows = ui.qc_rows(report)
    assert rows
    assert {"Severity", "Code", "Message"} == set(rows[0])


def test_capability_rows_handles_records_and_junk(config):
    from utils.fastsurfer_spec import CapabilityEvidenceSet

    record = _evidence(config, device="cuda", supports_nv=True,
                       surfaces_supported=False, kind=EVIDENCE_SYNTHETIC)
    rows = ui.capability_rows(CapabilityEvidenceSet(records=(record,)))
    assert rows[0]["Device"] == "cuda"
    assert rows[0]["Kind"] == EVIDENCE_SYNTHETIC
    assert rows[0]["NV"] == "yes"
    junk = ui.capability_rows(CapabilityEvidenceSet(records=("not a record",)))
    assert junk[0]["Version"] == ""


def test_prep_state_rows():
    state = {
        "records": {
            "k1": {
                "session_id": "sub-901/ses-01",
                "plan_hash": "a" * 64,
                "prep_attempt_id": "p01",
                "phase": "submitted",
                "job_id": "12",
                "job_name": "fs_t1p_x",
                "note": "",
            },
            "bad": "not a mapping",
        }
    }
    rows = ui.prep_state_rows(state)
    assert len(rows) == 1
    assert rows[0]["Record"] == "k1"
    assert rows[0]["Phase"] == "submitted"
    assert ui.prep_state_rows({"records": None}) == []


def test_upload_report_rows():
    report = T1UploadReport(
        source_bids_root="/srv/synthetic/work",
        entries=(
            {
                "session_id": "sub-901/ses-01",
                "relative_path": "sub-901/ses-01/anat/x.nii.gz",
                "remote_path": "/srv/synthetic/work/sub-901/ses-01/anat/x.nii.gz",
                "sha256": "a" * 64,
                "size_bytes": 12,
                "status": "dry_run",
            },
            "not a mapping",
        ),
        remote_sha_verified=False,
    )
    rows = ui.upload_report_rows(report)
    assert len(rows) == 1
    assert rows[0]["Status"] == "dry_run"
    assert rows[0]["SHA-256"] == "a" * 12


def test_t1_plan_rows(project, config, roster):
    plan = ui.build_approved_t1_plan(
        project, config, SUBJECTS[0], SESSIONS[0], inventory_hash=INVENTORY_HASH
    )
    rows = ui.t1_plan_rows([plan])
    assert rows[0]["Session"] == f"{SUBJECTS[0]}/{SESSIONS[0]}"
    assert rows[0]["Runs"] == 2
    assert rows[0]["Mode"]


# ---------------------------------------------------------------------------
# Run-derived rows
# ---------------------------------------------------------------------------


def test_task_status_rows_cover_every_task(run):
    rows = ui.task_status_rows(run)
    assert len(rows) == len(run.spec.sessions) * 2
    assert {row["Stage"] for row in rows} == {STAGE_SEG, STAGE_SURF}
    assert all(row["Attempt"] == "a01" for row in rows)
    assert all(row["Badge"] == ui.BADGE_NOT_STARTED for row in rows)


def test_task_status_rows_reflect_a_recorded_task(project, run):
    task_key = f"{SUBJECTS[0]}/{SESSIONS[0]}/{STAGE_SEG}"
    updated = run.state.__class__(
        schema_version=run.state.schema_version,
        spec_hash=run.state.spec_hash,
        config_hash=run.state.config_hash,
        last_sequence=run.state.last_sequence,
        last_snapshot_hash=run.state.last_snapshot_hash,
        submissions=run.state.submissions,
        tasks=(
            TaskRecord(
                task_key=task_key,
                attempt_id="a01",
                stage=STAGE_SEG,
                status="completed",
                pool="shared_gpu_l40",
                manifest_verified=True,
                job_id="77",
            ),
        ),
        paused=run.state.paused,
        pause_reason=run.state.pause_reason,
    )
    save_state(
        path=run.state_path, state=updated, expected_state_hash=run.state.state_hash
    )
    reloaded = rs.load_run(project, run.spec.spec_hash)
    row = next(item for item in ui.task_status_rows(reloaded) if item["Task"] == task_key)
    assert row["Badge"] == ui.BADGE_COMPLETED
    assert row["Manifest verified"] == "yes"
    assert row["Job ID"] == "77"


def test_unconfirmed_rows_is_empty_without_submissions(run):
    assert ui.unconfirmed_rows(run) == []


def test_current_attempt_map_and_attempt_id_for_task(run):
    mapping = ui.current_attempt_map(run)
    assert set(mapping) == {
        f"{session.session_id}/{stage}"
        for session in run.spec.sessions
        for stage in (STAGE_SEG, STAGE_SURF)
    }
    assert all(value == "a01" for value in mapping.values())
    key = f"{SUBJECTS[0]}/{SESSIONS[0]}/{STAGE_SEG}"
    assert ui.attempt_id_for_task(run, key) == "a01"
    assert ui.attempt_id_for_task(run, "unknown/task/seg") == ""


def test_attempt_rows_is_empty_for_a_fresh_run(run):
    assert ui.attempt_rows(run) == []


def test_run_pools_and_limits_and_sequence(run, config):
    pools = ui.run_pools(run)
    assert {pool.partition for pool in pools} == {
        pool.partition for pool in _pools(config)
    }
    limits = ui.run_limits(run)
    assert limits.configured_global_cap == 8
    assert ui.next_snapshot_sequence(run) == 1
    assert ui.next_snapshot_sequence(run, floor=5) == 6


def test_run_selector_labels_and_summary_rows(project, run):
    mapping, labels = ui.run_selector_labels(project)
    assert len(labels) == 1
    assert mapping[labels[0]] == run.spec.spec_hash
    assert ui.short_hash(run.spec.spec_hash) in labels[0]
    rows = ui.run_summary_rows(project)
    assert rows[0]["Spec"] == ui.short_hash(run.spec.spec_hash)
    assert rows[0]["Error"] == ""


def test_run_selector_labels_skips_a_corrupt_run_directory(project, run):
    broken = Path(project.root) / ".neuconn" / "fastsurfer" / "runs" / "not-a-hash"
    broken.mkdir(parents=True, exist_ok=True)
    (broken / "run_meta.json").write_text("{}", encoding="utf-8")
    mapping, labels = ui.run_selector_labels(project)
    assert len(labels) == 1
    assert all(value != "not-a-hash" for value in mapping.values())


def test_run_selector_labels_is_empty_without_runs(project):
    assert ui.run_selector_labels(project) == ({}, [])
    assert ui.run_summary_rows(project) == []


def test_local_session_status_map(project, run):
    mapping = ui.local_session_status_map(project)
    assert set(mapping) == {session.session_id for session in run.spec.sessions}
    assert set(mapping.values()) == {"not_started"}


# ---------------------------------------------------------------------------
# Download marker paths
# ---------------------------------------------------------------------------


def test_default_download_marker_path_matches_the_service(project, config, run):
    dag = build_stage_dag(
        spec=run.spec,
        pools=ui.run_pools(run),
        evidence=rs.load_capability_evidence(project),
        attempts={},
        default_attempt=AttemptRecord(attempt_id="a01"),
        intent="plan",
    )
    task = dag.tasks[0]
    expected = (
        Path(rs.default_local_download_root(project, config, task, "a01"))
        / DOWNLOAD_VERIFIED_FILENAME
    )
    from utils.fastsurfer_workflow import ImageMetadata

    version = ImageMetadata.from_config(config).image_version
    actual = ui.default_download_marker_path(
        project, config, version, task.session_hash, "a01", task.stage
    )
    assert actual == expected


def test_find_download_verified_path_prefers_an_override(project, config, run):
    task_key = f"{SUBJECTS[0]}/{SESSIONS[0]}/{STAGE_SEG}"
    path = ui.find_download_verified_path(
        project, config, run.spec.spec_hash, task_key, "a01", override_root="/tmp/x"
    )
    assert path == str(Path("/tmp/x") / DOWNLOAD_VERIFIED_FILENAME)


def test_find_download_verified_path_derives_the_default(project, config, run):
    task_key = f"{SUBJECTS[0]}/{SESSIONS[0]}/{STAGE_SURF}"
    path = ui.find_download_verified_path(
        project, config, run.spec.spec_hash, task_key, "a01"
    )
    assert path.endswith(DOWNLOAD_VERIFIED_FILENAME)
    assert "cross_sectional" in path


def test_find_download_verified_path_of_an_unknown_task(project, config, run):
    assert (
        ui.find_download_verified_path(
            project, config, run.spec.spec_hash, "sub-999/ses-01/seg", "a01"
        )
        == ""
    )
    assert (
        ui.find_download_verified_path(
            project, config, run.spec.spec_hash, "no-stage", "a01"
        )
        == ""
    )


# ---------------------------------------------------------------------------
# build_approved_t1_plan
# ---------------------------------------------------------------------------


def test_build_approved_t1_plan_refuses_without_approvals(project, config, bids):
    with pytest.raises(ServiceRefusal):
        ui.build_approved_t1_plan(
            project, config, SUBJECTS[0], SESSIONS[0], inventory_hash=INVENTORY_HASH
        )


def test_build_approved_t1_plan_uses_the_isolated_source_copy(project, config, roster):
    plan = ui.build_approved_t1_plan(
        project, config, SUBJECTS[0], SESSIONS[0], inventory_hash=INVENTORY_HASH
    )
    from utils.fastsurfer_t1_runner import source_bids_root_for

    work_root = "/srv/synthetic/project/work"
    assert plan.source_bids_root == source_bids_root_for(
        work_root=work_root, inventory_hash=INVENTORY_HASH
    )
    assert plan.prep_bids_root.startswith(work_root)
    assert plan.prep_root.startswith(plan.prep_bids_root)
    assert plan.geometry_approval_id
    assert plan.identity_approval_id
    assert plan.single_run_exception is None
    assert plan.runs
    assert all(run.identity_status == "approved" for run in plan.runs)


def test_build_approved_t1_plan_carries_the_single_run_exception(project, auth, config):
    subject, session = "sub-903", "ses-01"
    anat = Path(project.bids_dir) / subject / session / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    (anat / f"{subject}_{session}_run-01_T1w.nii.gz").write_bytes(b"synthetic-single")
    runs = tuple(
        enumerate_t1_runs(
            bids_root=project.bids_dir, subject=subject, session=session,
            hash_file=sha256_path,
        )
    )
    ap.approve_geometry_input(
        project, subject=subject, session=session, runs=runs,
        method=ap.GEOMETRY_APPROVAL_METHOD, reason=REASON, auth=auth,
        username="synth_analyst", project_id=project.id,
    )
    evidence = cv.identity_evidence_for_session(project, subject, session)
    ap.approve_identity_input(
        project, subject=subject, session=session, identity_status="approved",
        identity_evidence_sha256=evidence["identity_evidence_sha256"], reason=REASON,
        auth=auth, username="synth_analyst", project_id=project.id,
    )
    ap.approve_single_run_exception(
        project, subject=subject, session=session, run=runs[0], reason=REASON,
        auth=auth, username="synth_analyst", project_id=project.id,
    )
    plan = ui.build_approved_t1_plan(
        project, config, subject, session, inventory_hash=INVENTORY_HASH
    )
    assert plan.single_run_exception is not None
    assert plan.mode


def test_build_approved_t1_plan_refuses_a_stale_geometry_approval(project, auth, config, roster):
    subject, session = SUBJECTS[0], SESSIONS[0]
    anat = Path(project.bids_dir) / subject / session / "anat"
    (anat / f"{subject}_{session}_run-03_T1w.nii.gz").write_bytes(b"added-run")
    with pytest.raises(ServiceRefusal) as excinfo:
        ui.build_approved_t1_plan(
            project, config, subject, session, inventory_hash=INVENTORY_HASH
        )
    assert excinfo.value.code == "approval_stale_or_missing"


# ---------------------------------------------------------------------------
# execute_capability_gate
# ---------------------------------------------------------------------------


def test_execute_capability_gate_without_a_target(project, config):
    from utils.fastsurfer_spec import CapabilityEvidenceSet

    gate = ui.execute_capability_gate(project, config, CapabilityEvidenceSet())
    assert gate["ready"] is False
    assert gate["messages"]


def test_execute_capability_gate_blocks_synthetic_evidence(project, auth, config):
    from utils.fastsurfer_spec import CapabilityEvidenceSet

    rs.record_image_target(
        project, sif_path=SIF_PATH, sif_sha256=SIF_SHA, reason=REASON,
        auth=auth, username="synth_analyst", config=config,
    )
    records = tuple(
        _evidence(config, device=device, supports_nv=nv, surfaces_supported=surfaces,
                  kind=EVIDENCE_SYNTHETIC)
        for device, nv, surfaces in (("cuda", True, True), ("cpu", False, True))
    )
    gate = ui.execute_capability_gate(
        project, config, CapabilityEvidenceSet(records=records)
    )
    assert gate["ready"] is False
    assert gate["synthetic_present"] is True


def test_execute_capability_gate_passes_with_recorded_evidence(project, auth, config):
    from utils.fastsurfer_spec import CapabilityEvidenceSet

    rs.record_image_target(
        project, sif_path=SIF_PATH, sif_sha256=SIF_SHA, reason=REASON,
        auth=auth, username="synth_analyst", config=config,
    )
    records = tuple(
        _evidence(config, device=device, supports_nv=nv, surfaces_supported=surfaces,
                  kind=EVIDENCE_RECORDED)
        for device, nv, surfaces in (("cuda", True, True), ("cpu", False, True))
    )
    gate = ui.execute_capability_gate(
        project, config, CapabilityEvidenceSet(records=records)
    )
    assert gate["ready"] is True
    assert gate["cuda_ok"] and gate["cpu_ok"]
    assert gate["synthetic_present"] is False


# ---------------------------------------------------------------------------
# json_preview
# ---------------------------------------------------------------------------


def test_json_preview_is_deterministic_and_bounded():
    text = ui.json_preview({"b": 1, "a": 2})
    assert text == '{"a": 2, "b": 1}'
    assert len(ui.json_preview({"x": "y" * 6000})) <= 4000
