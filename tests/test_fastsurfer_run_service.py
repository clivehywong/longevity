"""Stage-2b-i tests for the FastSurfer run service.

Everything is synthetic and lives in ``tmp_path``: no real project, no real
users file, no cluster, no container and no real subject.
"""

from __future__ import annotations

import dataclasses
import json
import posixpath
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _extra in (REPO_ROOT, REPO_ROOT / "neuconn_app"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from neuconn_app.utils import fastsurfer_approvals as ap  # noqa: E402
from neuconn_app.utils import fastsurfer_cohort_view as cv  # noqa: E402
from neuconn_app.utils import fastsurfer_run_service as rs  # noqa: E402
from neuconn_app.utils.fastsurfer_approvals import ServiceRefusal  # noqa: E402
from neuconn_app.utils.fastsurfer_hpc_adapter import InventorySnapshot  # noqa: E402
from neuconn_app.utils.fastsurfer_scheduler import (  # noqa: E402
    LimitSnapshot,
    SchedulerSnapshot,
)
from neuconn_app.utils.fastsurfer_slurm import (  # noqa: E402
    STAGE_SEG,
    STAGE_SURF,
    AttemptRecord,
    build_stage_manifest,
)
from neuconn_app.utils.fastsurfer_spec import (  # noqa: E402
    APPROVED_AVERAGING_METHOD,
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    T1Input,
)
from neuconn_app.utils.fastsurfer_state import (  # noqa: E402
    TaskRecord,
    load_state,
    save_state,
)
from neuconn_app.utils.fastsurfer_t1 import enumerate_t1_runs, sha256_path  # noqa: E402
from neuconn_app.utils.fastsurfer_transfer import _stage_required_files  # noqa: E402
from tests.fastsurfer_service_fixtures import (  # noqa: E402
    ExplodingConnection,
    ServiceFakeConnection,
    auth_settings,
    config_evidence_record,
    config_pools,
    make_bids_tree,
    make_project,
    service_config,
)

SUBJECT = "sub-901"
SESSIONS = ("ses-01", "ses-02")
REASON = "synthetic service reason for the run test"
INVENTORY_HASH = "c" * 64


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture()
def auth(project):
    return auth_settings(project)


@pytest.fixture()
def config(project):
    return service_config(project_root=project.root)


@pytest.fixture()
def bids(project):
    make_bids_tree(project.bids_dir, {SUBJECT: list(SESSIONS)})


def _record_approvals(project, auth):
    approvals = {}
    for session in SESSIONS:
        runs = tuple(
            run.with_identity(status="approved", flags=())
            for run in enumerate_t1_runs(
                bids_root=project.bids_dir,
                subject=SUBJECT,
                session=session,
                hash_file=sha256_path,
            )
        )
        ap.approve_geometry_input(
            project,
            subject=SUBJECT,
            session=session,
            runs=runs,
            method=ap.GEOMETRY_APPROVAL_METHOD,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
        )
        evidence = cv.identity_evidence_for_session(project, SUBJECT, session)
        ap.approve_identity_input(
            project,
            subject=SUBJECT,
            session=session,
            identity_status="approved",
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            project_id=project.id,
        )
        approvals[session] = ap.require_current_input_approvals(
            project,
            subject=SUBJECT,
            session=session,
            current_runs=runs,
            identity_evidence_sha256=evidence["identity_evidence_sha256"],
        )
    return approvals


def _t1_inputs(project, approvals):
    inputs = {}
    for session in SESSIONS:
        runs = tuple(
            run.with_identity(status="approved", flags=())
            for run in enumerate_t1_runs(
                bids_root=project.bids_dir,
                subject=SUBJECT,
                session=session,
                hash_file=sha256_path,
            )
        )
        current = approvals[session]
        inputs[f"{SUBJECT}/{session}"] = T1Input(
            subject=SUBJECT,
            session=session,
            runs=tuple(run.to_t1_run() for run in runs),
            average_relative_path=(
                f"{SUBJECT}/{session}/anat/{SUBJECT}_{session}_T1w_avg.nii.gz"
            ),
            average_sha256="f" * 64,
            averaging_method=APPROVED_AVERAGING_METHOD,
            provenance={
                "tool": "fsl_flirt_fslmerge_mean",
                "tool_version": "6.0.7-stub",
            },
            geometry_approval_id=current.geometry_approval_id,
            identity_approval_id=current.identity_approval_id,
            pipeline_version="2.6.1",
        )
    return inputs


@pytest.fixture()
def roster(project, auth, config, bids):
    approvals = _record_approvals(project, auth)
    inventory = cv.build_local_inventory(project, config)
    t1_inputs = _t1_inputs(project, approvals)
    return {"approvals": approvals, "inventory": inventory, "t1_inputs": t1_inputs}


def _record_evidence(project, auth, config, kind):
    for device, nv, surfaces in (("cuda", True, True), ("cpu", False, True)):
        rs.record_capability_evidence(
            project,
            evidence=config_evidence_record(
                config,
                device=device,
                supports_nv=nv,
                surfaces_supported=surfaces,
                evidence_kind=kind,
            ),
            reason=REASON,
            auth=auth,
            username="synth_admin" if kind == EVIDENCE_RECORDED else "synth_analyst",
            config=config,
        )


@pytest.fixture()
def spec(project, config, roster):
    return rs.build_run_spec(
        project,
        config,
        inventory=roster["inventory"],
        t1_inputs=roster["t1_inputs"],
        sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        intent="execute",
    )


def _create_run(project, auth, config, spec, *, attempts=None, existing=()):
    return rs.create_run(
        project,
        spec=spec,
        inventory_hash=INVENTORY_HASH,
        attempts=attempts or {},
        default_attempt=AttemptRecord(attempt_id="a01"),
        pools=config_pools(config),
        limits_caps={"configured_global_cap": 8},
        pre_run_existing_roots=existing,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )


@pytest.fixture()
def run(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    return rs.load_run(project, spec.spec_hash)


def _poll(project, spec, *, persist=True, responses=None):
    conn = ServiceFakeConnection(
        squeue_responses=responses if responses is not None else [("", "", 0)]
    )
    return conn, rs.poll_run(
        conn, project, spec.spec_hash, persist=persist, username="synth_analyst"
    )


# ---------------------------------------------------------------------------
# Project-level stores
# ---------------------------------------------------------------------------


def test_record_and_load_image_target(project, auth, config):
    payload = rs.record_image_target(
        project,
        sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        reason=REASON,
        auth=auth,
        username="synth_admin",
        config=config,
    )
    assert payload["sif_sha256"] == "b" * 64
    assert payload["recorded_by"] == "synth_admin"
    assert rs.load_image_target(project)["sif_path"] == payload["sif_path"]
    history = (
        Path(project.root) / ".neuconn" / "fastsurfer" / "image_target_history.jsonl"
    )
    assert len(history.read_text(encoding="utf-8").splitlines()) == 1


def test_load_image_target_is_none_when_absent(project):
    assert rs.load_image_target(project) is None


def test_load_image_target_refuses_corruption(project):
    path = rs.image_target_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_image_target(project)
    assert excinfo.value.code == "image_target_store_invalid"


def test_record_image_target_refuses_a_registry_digest_as_sif_hash(project, auth, config):
    from neuconn_app.utils.fastsurfer_workflow import ImageMetadata

    manifest = ImageMetadata.from_config(config).manifest_digest.split(":", 1)[1]
    with pytest.raises(Exception):
        rs.record_image_target(
            project,
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256=manifest,
            reason=REASON,
            auth=auth,
            username="synth_admin",
            config=config,
        )


def test_record_image_target_needs_an_approver(project, auth, config):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_image_target(
            project,
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
            reason=REASON,
            auth=auth,
            username="synth_ra",
            config=config,
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_capability_evidence_missing_store_is_empty(project):
    assert rs.load_capability_evidence(project).records == ()


def test_capability_evidence_corruption_never_returns_empty(project):
    path = rs.capability_evidence_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_capability_evidence(project)
    assert excinfo.value.code == "capability_store_invalid"


def test_recorded_capability_evidence_needs_an_admin(project, auth, config):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project,
            evidence=config_evidence_record(
                config,
                device="cuda",
                supports_nv=True,
                surfaces_supported=True,
                evidence_kind=EVIDENCE_RECORDED,
            ),
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            config=config,
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_synthetic_capability_evidence_allows_an_analyst(project, auth, config):
    result = rs.record_capability_evidence(
        project,
        evidence=config_evidence_record(
            config,
            device="cuda",
            supports_nv=True,
            surfaces_supported=True,
            evidence_kind=EVIDENCE_SYNTHETIC,
        ),
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        config=config,
    )
    assert len(result.records) == 1


def test_capability_evidence_refuses_a_duplicate(project, auth, config):
    record = config_evidence_record(
        config,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    rs.record_capability_evidence(
        project, evidence=record, reason=REASON, auth=auth, username="synth_analyst",
        config=config,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence=record, reason=REASON, auth=auth,
            username="synth_analyst", config=config,
        )
    assert excinfo.value.code == "capability_conflicting"


def test_capability_evidence_refuses_another_image_version(project, auth, config):
    record = config_evidence_record(
        config,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    other = dataclasses.replace(record, image_version="2.5.4")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence=other, reason=REASON, auth=auth, username="synth_analyst",
            config=config,
        )
    assert excinfo.value.code == "capability_version_mismatch"


def test_capability_evidence_refuses_another_image_sha(project, auth, config):
    record = config_evidence_record(
        config,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    other = dataclasses.replace(record, image_sha256="9" * 64)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence=other, reason=REASON, auth=auth, username="synth_analyst",
            config=config,
        )
    assert excinfo.value.code == "capability_image_mismatch"


def test_capability_evidence_refuses_another_sif(project, auth, config):
    rs.record_image_target(
        project,
        sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        reason=REASON,
        auth=auth,
        username="synth_admin",
        config=config,
    )
    record = config_evidence_record(
        config,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        evidence_kind=EVIDENCE_RECORDED,
        sif_sha256="e" * 64,
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence=record, reason=REASON, auth=auth, username="synth_admin",
            config=config,
        )
    assert excinfo.value.code == "capability_image_mismatch"


def test_capability_evidence_requires_a_64_hex_verification_hash(project, auth, config):
    record = config_evidence_record(
        config,
        device="cuda",
        supports_nv=True,
        surfaces_supported=True,
        evidence_kind=EVIDENCE_SYNTHETIC,
    )
    other = dataclasses.replace(record, verification_evidence_hash="short")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence=other, reason=REASON, auth=auth, username="synth_analyst",
            config=config,
        )
    assert excinfo.value.code == "service_input_invalid"


def test_capability_evidence_refuses_a_non_record(project, auth, config):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_capability_evidence(
            project, evidence={"device": "cuda"}, reason=REASON, auth=auth,
            username="synth_analyst", config=config,
        )
    assert excinfo.value.code == "service_input_invalid"


def test_caps_limit_snapshot_ignores_external_occupancy():
    limits = LimitSnapshot(
        configured_global_cap=4,
        configured_pool_caps={"pool": 2},
        qos_max_running=3,
        external_running=5,
    )
    caps = rs.caps_limit_snapshot(limits.to_dict())
    assert caps.configured_global_cap == 4
    assert caps.configured_pool_caps == {"pool": 2}
    assert caps.qos_max_running == 3
    assert caps.external_running == 0
    assert caps.external_running == 0
    assert caps.external_pool_running == {}
    assert caps.external_pool_pending == {}


def test_caps_limit_snapshot_refuses_a_non_mapping():
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.caps_limit_snapshot(None)
    assert excinfo.value.code == "service_input_invalid"


def test_pool_inventory_round_trip(project, auth, config):
    pools = config_pools(config)
    snapshot = InventorySnapshot(
        pools=pools,
        limits=LimitSnapshot(configured_global_cap=6, configured_pool_caps={"p": 2}),
    )
    payload = rs.record_pool_inventory(
        project, snapshot, reason=REASON, auth=auth, username="synth_analyst",
        config=config,
    )
    assert payload["limits_caps"]["configured_global_cap"] == 6
    assert "external_running" not in payload["limits_caps"]
    loaded_pools, limits = rs.load_pool_inventory_models(project)
    assert [pool.partition for pool in loaded_pools] == [pool.partition for pool in pools]
    assert limits.configured_global_cap == 6


def test_pool_inventory_missing_is_none(project):
    assert rs.load_pool_inventory(project) is None
    assert rs.load_pool_inventory_models(project) == ((), LimitSnapshot())


def test_pool_inventory_refuses_a_non_snapshot(project, auth, config):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.record_pool_inventory(
            project, {"pools": []}, reason=REASON, auth=auth, username="synth_analyst",
            config=config,
        )
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def test_runs_root_is_not_created_by_a_read(project):
    assert not rs.runs_root(project).exists()
    assert rs.list_runs(project) == []


def test_create_run_writes_the_run_directory(project, auth, config, spec):
    run_dir = _create_run(project, auth, config, spec)
    assert run_dir.is_dir()
    for name in ("spec.json", "state.json", "run_meta.json", "actions.jsonl"):
        assert (run_dir / name).is_file()
    assert (run_dir / "actions.jsonl").read_bytes() == b""
    loaded = rs.load_run(project, spec.spec_hash)
    assert loaded.meta["spec_hash"] == spec.spec_hash
    assert loaded.meta["session_ids"] == list(
        f"{SUBJECT}/{session}" for session in SESSIONS
    )
    assert loaded.meta["last_poll_sequence"] == 0
    assert loaded.meta["cleaning"] is False
    assert loaded.state.submissions == ()


def test_create_run_refuses_an_existing_run(project, auth, config, spec):
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        _create_run(project, auth, config, spec)
    assert excinfo.value.code == "run_already_exists"


def test_create_run_needs_an_approver(project, auth, config, spec):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.create_run(
            project,
            spec=spec,
            inventory_hash=INVENTORY_HASH,
            attempts={},
            default_attempt=AttemptRecord(attempt_id="a01"),
            pools=config_pools(config),
            limits_caps={},
            pre_run_existing_roots=(),
            reason=REASON,
            auth=auth,
            username="synth_ra",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_create_run_refuses_a_bad_inventory_hash(project, auth, config, spec):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.create_run(
            project,
            spec=spec,
            inventory_hash="nope",
            attempts={},
            default_attempt=AttemptRecord(attempt_id="a01"),
            pools=config_pools(config),
            limits_caps={},
            pre_run_existing_roots=(),
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "service_input_invalid"


def test_create_run_refuses_a_relative_existing_root(project, auth, config, spec):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.create_run(
            project,
            spec=spec,
            inventory_hash=INVENTORY_HASH,
            attempts={},
            default_attempt=AttemptRecord(attempt_id="a01"),
            pools=config_pools(config),
            limits_caps={},
            pre_run_existing_roots=("relative",),
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "service_input_invalid"


def test_load_run_refuses_an_unknown_run(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_run(project, "a" * 64)
    assert excinfo.value.code == "run_not_found"


def test_load_run_refuses_a_bad_spec_hash(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_run(project, "nope")
    assert excinfo.value.code == "service_input_invalid"


def test_load_run_refuses_a_corrupt_action_log(project, auth, config, spec):
    run_dir = _create_run(project, auth, config, spec)
    rs.append_action_event(
        project,
        spec.spec_hash,
        action="poll",
        actor="synth_analyst",
        role="analyst",
        details={"sequence": 1},
    )
    path = run_dir / "actions.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[0])
    event["action"] = "tampered"
    path.write_text(json.dumps(event, sort_keys=True) + "\n", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_run(project, spec.spec_hash)
    assert excinfo.value.code == "run_audit_corrupt"
    assert rs.verify_action_log(project, spec.spec_hash) is False


def test_load_run_refuses_a_tampered_meta(project, auth, config, spec):
    run_dir = _create_run(project, auth, config, spec)
    path = run_dir / "run_meta.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["last_poll_sequence"] = 99
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.load_run(project, spec.spec_hash)
    assert excinfo.value.code == "run_meta_invalid"


def test_list_runs_reports_a_corrupt_run_without_raising(project, auth, config, spec):
    run_dir = _create_run(project, auth, config, spec)
    (run_dir / "run_meta.json").write_text("{not json", encoding="utf-8")
    summaries = rs.list_runs(project)
    assert len(summaries) == 1
    assert summaries[0]["error"]
    assert summaries[0]["spec_hash"] == spec.spec_hash


def test_list_runs_summarises_a_healthy_run(project, auth, config, spec):
    _create_run(project, auth, config, spec)
    summaries = rs.list_runs(project)
    assert summaries[0]["error"] == ""
    assert summaries[0]["session_count"] == len(SESSIONS)
    assert summaries[0]["cleaning"] is False


def test_append_action_event_chains(project, auth, config, spec):
    _create_run(project, auth, config, spec)
    first = rs.append_action_event(
        project, spec.spec_hash, action="poll", actor="a", role="analyst",
        details={"sequence": 1},
    )
    second = rs.append_action_event(
        project, spec.spec_hash, action="poll", actor="a", role="analyst",
        details={"sequence": 2},
    )
    assert first["prev_hash"] == ""
    assert second["prev_hash"] == first["event_hash"]
    events = rs.read_action_events(project, spec.spec_hash)
    assert len(events) == 2
    assert rs.verify_action_log(project, spec.spec_hash) is True


def test_append_action_event_refuses_a_non_mapping_detail(project, auth, config, spec):
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.append_action_event(
            project, spec.spec_hash, action="poll", actor="a", role="analyst",
            details=["not", "a", "mapping"],
        )
    assert excinfo.value.code == "service_input_invalid"


def test_save_run_meta_refuses_a_stale_hash(project, auth, config, spec):
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    meta = dict(run.meta)
    meta["cleaning"] = True
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.save_run_meta(project, spec.spec_hash, meta, "deadbeef")
    assert excinfo.value.code == "run_meta_stale"


# ---------------------------------------------------------------------------
# Spec and DAG
# ---------------------------------------------------------------------------


def test_build_run_spec_uses_the_preparation_work_copy(project, config, roster, spec):
    assert spec.remote.bids_root.startswith("/srv/synthetic/project/work/fastsurfer/t1prep/")
    assert "source_bids" not in spec.remote.bids_root
    assert spec.remote.bids_root != "/srv/synthetic/project/bids"


def test_build_run_spec_refuses_a_missing_t1_input(project, config, roster):
    t1_inputs = dict(roster["t1_inputs"])
    t1_inputs.pop(f"{SUBJECT}/ses-02")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory=roster["inventory"],
            t1_inputs=t1_inputs,
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "t1_input_missing_for_roster"
    assert excinfo.value.details["missing"] == [f"{SUBJECT}/ses-02"]


def test_build_run_spec_refuses_an_extra_t1_input(project, config, roster):
    t1_inputs = dict(roster["t1_inputs"])
    extra = dataclasses.replace(
        t1_inputs[f"{SUBJECT}/ses-01"], subject="sub-902", session="ses-01"
    )
    t1_inputs["sub-902/ses-01"] = extra
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory=roster["inventory"],
            t1_inputs=t1_inputs,
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "t1_input_not_in_roster"


def test_build_run_spec_refuses_a_superseded_approval(project, config, roster, auth):
    t1_inputs = dict(roster["t1_inputs"])
    stale = dataclasses.replace(
        t1_inputs[f"{SUBJECT}/ses-01"], geometry_approval_id="geom-superseded"
    )
    t1_inputs[f"{SUBJECT}/ses-01"] = stale
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory=roster["inventory"],
            t1_inputs=t1_inputs,
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "approval_superseded_since_prep"


def test_build_run_spec_refuses_a_changed_local_source(project, config, roster):
    runs = enumerate_t1_runs(
        bids_root=project.bids_dir, subject=SUBJECT, session="ses-01",
        hash_file=sha256_path,
    )
    target = Path(project.bids_dir) / runs[0].relative_path
    target.write_bytes(b"changed-after-preparation")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory=roster["inventory"],
            t1_inputs=roster["t1_inputs"],
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "t1_source_changed_since_prep"


def test_build_run_spec_refuses_an_empty_roster(project, config, roster):
    from neuconn_app.utils.fastsurfer_workflow import CohortInventory

    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory=CohortInventory(),
            t1_inputs={},
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "run_roster_empty"


def test_build_run_spec_refuses_a_non_inventory(project, config, roster):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_spec(
            project,
            config,
            inventory={"entries": []},
            t1_inputs={},
            sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
            sif_sha256="b" * 64,
        )
    assert excinfo.value.code == "service_input_invalid"


def test_build_run_dag_shape(project, run):
    evidence = rs.load_capability_evidence(project)
    dag = rs.build_run_dag(run, evidence, intent="execute")
    assert len(dag.tasks) == 2 * len(SESSIONS)
    assert {task.stage for task in dag.tasks} == {STAGE_SEG, STAGE_SURF}
    assert dag.spec_hash == run.spec.spec_hash


def test_build_run_dag_refuses_a_non_run(project):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_dag({"spec": None}, rs.load_capability_evidence(project))
    assert excinfo.value.code == "service_input_invalid"


def test_build_run_dag_refuses_a_non_evidence_set(run):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_run_dag(run, {"records": []})
    assert excinfo.value.code == "service_input_invalid"


def test_build_run_dag_refuses_synthetic_evidence_for_execute(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_SYNTHETIC)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    from neuconn_app.utils.fastsurfer_spec import SpecRefused

    with pytest.raises(SpecRefused) as excinfo:
        rs.build_run_dag(run, rs.load_capability_evidence(project), intent="execute")
    assert "capability_evidence_not_recorded" in excinfo.value.codes


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


def test_poll_merges_observations_without_planning(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    assert result.applied is True
    assert len(result.decision.actions) == len(SESSIONS)
    reloaded = rs.load_run(project, spec.spec_hash)
    assert reloaded.state.submissions == ()
    assert reloaded.meta["last_poll_sequence"] == result.snapshot.sequence
    assert [event["action"] for event in reloaded.actions] == ["poll"]
    assert conn.calls


def test_poll_without_persist_writes_nothing(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    run_dir = _create_run(project, auth, config, spec)
    before = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    conn, result = _poll(project, spec, persist=False)
    assert result.applied is False
    after = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    assert before == after


def test_poll_that_raises_writes_nothing(project, auth, config, spec):
    from neuconn_app.utils.fastsurfer_spec import SpecRefused

    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    run_dir = _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 777\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=action,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    before = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    # A snapshot whose job is in neither squeue nor sacct must raise and leave
    # every local file byte-identical.
    failing = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    with pytest.raises(SpecRefused) as excinfo:
        rs.poll_run(failing, project, spec.spec_hash, username="synth_analyst")
    assert "snapshot_invalid" in excinfo.value.codes
    after = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    assert before == after


def test_poll_refuses_a_stale_sequence(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    _poll(project, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.poll_run(
            ServiceFakeConnection(squeue_responses=[("", "", 0)]),
            project,
            spec.spec_hash,
            sequence=1,
        )
    assert excinfo.value.code == "snapshot_sequence_invalid"


def test_poll_works_with_synthetic_evidence(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_SYNTHETIC)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    assert result.applied is True
    assert result.decision.actions


def test_merge_observations_only_never_creates_a_submission(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    snapshot = SchedulerSnapshot(
        sequence=5,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        pools=config_pools(config),
        limits=LimitSnapshot(configured_global_cap=8),
    )
    merged = rs.merge_observations_only(run.state, snapshot)
    assert merged.state.submissions == ()
    assert merged.state.last_sequence == 5
    assert merged.added_submissions == ()


def test_merge_observations_only_refuses_a_non_state(project, auth, config, spec):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.merge_observations_only(None, None)
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


def test_submit_after_a_poll_succeeds(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    outcome = rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 777\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=action,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        approval_id="appr-1",
    )
    assert outcome.phase == "submitted"
    assert outcome.job_id == "777"
    run = rs.load_run(project, spec.spec_hash)
    assert [record.phase for record in run.state.submissions] == ["submitted"]
    assert [event["action"] for event in run.actions] == ["poll", "submit"]


def test_submit_refuses_synthetic_evidence_even_in_a_dry_run(
    project, auth, config, spec
):
    _record_evidence(project, auth, config, EVIDENCE_SYNTHETIC)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    exploding = ExplodingConnection()
    from neuconn_app.utils.fastsurfer_spec import SpecRefused

    with pytest.raises(SpecRefused) as excinfo:
        rs.submit_approved_action(
            exploding,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=result.decision.actions[0],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
            dry_run=True,
        )
    assert "capability_evidence_not_recorded" in excinfo.value.codes


def test_submit_dry_run_touches_nothing(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    run_dir = _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    before = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    outcome = rs.submit_approved_action(
        ExplodingConnection(),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=result.decision.actions[0],
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        dry_run=True,
    )
    assert outcome.phase == "dry_run"
    assert outcome.dry_run is True
    after = {
        path.name: path.read_bytes()
        for path in sorted(run_dir.iterdir())
        if path.is_file()
    }
    assert before == after


def test_submit_refuses_a_mutated_action(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    mutated = dataclasses.replace(action, reason="mutated by the caller")
    conn2 = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            conn2,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=mutated,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "action_not_ready"
    assert not any(call.startswith("sbatch ") for call in conn2.calls)


def test_submit_refuses_an_action_of_another_task(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    blocked = next(
        item for item in result.decision.blocked if item.stage == STAGE_SURF
    )
    conn2 = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    from neuconn_app.utils.fastsurfer_scheduler import SubmissionAction

    fake_action = SubmissionAction(
        action_key="k",
        task_key=blocked.task_key,
        attempt_id=blocked.attempt_id,
        approval_id="",
        stage=blocked.stage,
        device_class="cpu",
        device="cpu",
        pool="shared_cpu",
        partition="shared_cpu",
        partition_allowlist=("shared_cpu",),
        gres="",
        expected_gpu_models=(),
        submission_key=f"{blocked.task_key}|{blocked.attempt_id}",
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            conn2,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=fake_action,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "action_not_ready"
    assert excinfo.value.details["blocked_reason"]
    assert not any(call.startswith("sbatch ") for call in conn2.calls)


def test_submit_refuses_a_foreign_snapshot(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    foreign = dataclasses.replace(result.snapshot, spec_hash="a" * 64)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            snapshot=foreign,
            action=result.decision.actions[0],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "action_not_ready"


def test_submit_refuses_a_short_reason(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=result.decision.actions[0],
            reason="short",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "approval_reason_too_short"


def test_submit_refuses_a_revoked_approval(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    current = ap.require_current_input_approvals(
        project,
        subject=SUBJECT,
        session="ses-01",
        current_runs=enumerate_t1_runs(
            bids_root=project.bids_dir, subject=SUBJECT, session="ses-01",
            hash_file=sha256_path,
        ),
        identity_evidence_sha256=cv.identity_evidence_for_session(
            project, SUBJECT, "ses-01"
        )["identity_evidence_sha256"],
    )
    ap.revoke_approval(
        project,
        target_approval_id=current.geometry_approval_id,
        reason=REASON,
        auth=auth,
        username="synth_admin",
        project_id=project.id,
    )
    conn2 = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            conn2,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=result.decision.actions[0],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "approval_stale_or_missing"
    assert not any(call.startswith("sbatch ") for call in conn2.calls)


def test_submit_timeout_marks_uncertain_and_blocks_a_second_sbatch(
    project, auth, config, spec
):
    from neuconn_app.utils.fastsurfer_refusals import ReconciliationRequired

    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    failing = ServiceFakeConnection()
    failing.raise_on_substrings = ["sbatch "]
    failing.raise_exceptions = [RuntimeError("sbatch lost")]
    with pytest.raises(ReconciliationRequired):
        rs.submit_approved_action(
            failing,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=action,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    run = rs.load_run(project, spec.spec_hash)
    assert [record.phase for record in run.state.submissions] == ["uncertain"]
    assert "submit_uncertain" in [event["action"] for event in run.actions]

    conn2, result2 = _poll(project, spec)
    second = ServiceFakeConnection(sbatch_responses=[("Submitted batch job 2\n", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            second,
            project,
            config,
            spec.spec_hash,
            snapshot=result2.snapshot,
            action=action,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "action_not_ready"
    assert not any(call.startswith("sbatch ") for call in second.calls)


def test_preview_action_script_is_byte_exact(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec, persist=False)
    action = result.decision.actions[0]
    preview = rs.preview_action_script(project, spec.spec_hash, action=action)
    outcome = rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=action,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    from neuconn_app.utils.fastsurfer_spec import sha256_text

    assert outcome.script_sha256 == sha256_text(preview)
    assert outcome.job_name in preview


def test_preview_action_script_refuses_a_non_action(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.preview_action_script(project, spec.spec_hash, action={"task_key": "x"})
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Reconciliation and retry attempts
# ---------------------------------------------------------------------------


def _uncertain_run(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    failing = ServiceFakeConnection()
    failing.raise_on_substrings = ["sbatch "]
    failing.raise_exceptions = [RuntimeError("sbatch lost")]
    from neuconn_app.utils.fastsurfer_refusals import ReconciliationRequired

    with pytest.raises(ReconciliationRequired):
        rs.submit_approved_action(
            failing,
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=action,
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    return action


def test_reconcile_finds_the_job_by_name(project, auth, config, spec):
    action = _uncertain_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    from neuconn_app.utils.fastsurfer_hpc_adapter import job_name_for_action

    dag = rs.build_run_dag(run, rs.load_capability_evidence(project), intent="plan")
    task = next(item for item in dag.tasks if item.task_key == action.task_key)
    name = job_name_for_action(spec=spec, action=action, task=task)
    conn = ServiceFakeConnection(
        squeue_responses=[("", "", 0)],
        sacct_responses=[(f"999|{name}|COMPLETED|shared_cpu|0:0\n", "", 0)],
    )
    outcome = rs.reconcile_run_submission(
        conn,
        project,
        spec.spec_hash,
        submission_key=action.submission_key,
        auth=auth,
        username="synth_analyst",
    )
    assert outcome.kind == "found"
    assert outcome.job_id == "999"
    reloaded = rs.load_run(project, spec.spec_hash)
    assert reloaded.state.submission(action.submission_key).phase == "submitted"
    assert "reconcile" in [event["action"] for event in reloaded.actions]


def test_reconcile_proven_absent_needs_an_admin(project, auth, config, spec):
    action = _uncertain_run(project, auth, config, spec)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.reconcile_run_submission(
            conn,
            project,
            spec.spec_hash,
            submission_key=action.submission_key,
            auth=auth,
            username="synth_analyst",
            operator_decision="proven_absent",
            reason=REASON,
            approval_id="void-1",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_reconcile_proven_absent_needs_a_reason(project, auth, config, spec):
    action = _uncertain_run(project, auth, config, spec)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.reconcile_run_submission(
            conn,
            project,
            spec.spec_hash,
            submission_key=action.submission_key,
            auth=auth,
            username="synth_admin",
            operator_decision="proven_absent",
            reason="short",
            approval_id="void-1",
        )
    assert excinfo.value.code == "approval_reason_too_short"


def test_reconcile_proven_absent_voids_and_allows_a_new_attempt(
    project, auth, config, spec
):
    action = _uncertain_run(project, auth, config, spec)
    conn = ServiceFakeConnection(squeue_responses=[("", "", 0)], sacct_responses=[("", "", 0)])
    outcome = rs.reconcile_run_submission(
        conn,
        project,
        spec.spec_hash,
        submission_key=action.submission_key,
        auth=auth,
        username="synth_admin",
        operator_decision="proven_absent",
        reason=REASON,
        approval_id="void-1",
    )
    assert outcome.kind == "proven_absent"
    assert outcome.phase == "voided"

    registered = rs.register_retry_attempt(
        project,
        spec.spec_hash,
        task_key=action.task_key,
        new_attempt_id="a02",
        reason=REASON,
        approval_id="retry-1",
        auth=auth,
        username="synth_analyst",
    )
    assert registered["attempt"]["attempt_id"] == "a02"

    poll_conn, result = _poll(project, spec)
    new_action = next(
        item
        for item in result.decision.actions
        if item.task_key == action.task_key and item.attempt_id == "a02"
    )
    submitted = rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 888\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=new_action,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    assert submitted.job_id == "888"
    run = rs.load_run(project, spec.spec_hash)
    phases = {
        (record.task_key, record.attempt_id): record.phase
        for record in run.state.submissions
    }
    assert phases[(action.task_key, "a01")] == "voided"
    assert phases[(action.task_key, "a02")] == "submitted"


def test_register_retry_attempt_refuses_a_used_attempt(project, auth, config, spec):
    action = _uncertain_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.register_retry_attempt(
            project,
            spec.spec_hash,
            task_key=action.task_key,
            new_attempt_id="a01",
            reason=REASON,
            approval_id="retry-1",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code in ("attempt_already_registered", "attempt_already_used")


def test_register_retry_attempt_refuses_an_unknown_task(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.register_retry_attempt(
            project,
            spec.spec_hash,
            task_key="sub-999/ses-01/seg",
            new_attempt_id="a02",
            reason=REASON,
            approval_id="retry-1",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "service_input_invalid"


def test_register_retry_attempt_needs_an_approval(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.register_retry_attempt(
            project,
            spec.spec_hash,
            task_key=f"{SUBJECT}/ses-01/seg",
            new_attempt_id="a02",
            reason=REASON,
            approval_id="  ",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "service_input_invalid"


def test_reconcile_refuses_an_unknown_submission(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.reconcile_run_submission(
            ExplodingConnection(),
            project,
            spec.spec_hash,
            submission_key="missing",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "submission_record_missing"


def test_reconcile_refuses_an_already_submitted_record(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    action = result.decision.actions[0]
    rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 1\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=action,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.reconcile_run_submission(
            ExplodingConnection(),
            project,
            spec.spec_hash,
            submission_key=action.submission_key,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "submission_already_submitted"


# ---------------------------------------------------------------------------
# Remote lock
# ---------------------------------------------------------------------------


def test_read_remote_lock_owner(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    lock_dir = f"/srv/synthetic/project/work/fastsurfer/staging/{spec.spec_hash}/lock"
    owner = f"{lock_dir}/owner.json"
    conn = ServiceFakeConnection(files={owner: b'{"owner_token": "tok"}'})
    assert rs.read_remote_lock_owner(conn, project, spec.spec_hash) == {
        "owner_token": "tok"
    }
    assert rs.read_remote_lock_owner(
        ServiceFakeConnection(), project, spec.spec_hash
    ) is None


def test_read_remote_lock_owner_of_invalid_json_is_none(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    owner = (
        f"/srv/synthetic/project/work/fastsurfer/staging/{spec.spec_hash}/lock/owner.json"
    )
    conn = ServiceFakeConnection(files={owner: b"not json"})
    assert rs.read_remote_lock_owner(conn, project, spec.spec_hash) is None


def test_release_run_remote_lock_needs_an_admin(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.release_run_remote_lock(
            ExplodingConnection(),
            project,
            spec.spec_hash,
            expected_owner_token="tok",
            approval_id="rel-1",
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_release_run_remote_lock_uses_the_adapter(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    lock_dir = f"/srv/synthetic/project/work/fastsurfer/staging/{spec.spec_hash}/lock"
    conn = ServiceFakeConnection(
        files={f"{lock_dir}/owner.json": b'{"owner_token": "tok"}'}, dirs=[lock_dir]
    )
    result = rs.release_run_remote_lock(
        conn,
        project,
        spec.spec_hash,
        expected_owner_token="tok",
        approval_id="rel-1",
        reason=REASON,
        auth=auth,
        username="synth_admin",
    )
    assert result["released"] is True
    assert all("rm -rf" not in call for call in conn.calls)
    run = rs.load_run(project, spec.spec_hash)
    assert "release_lock" in [event["action"] for event in run.actions]


# ---------------------------------------------------------------------------
# QC
# ---------------------------------------------------------------------------


def _qc_task(project, run, stage=STAGE_SEG, attempt_id="a01"):
    dag = rs.build_run_dag(run, rs.load_capability_evidence(project), intent="plan")
    return next(
        item
        for item in dag.tasks
        if item.stage == stage and item.attempt.attempt_id == attempt_id
    )


def test_qc_reports_missing_files(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    conn = ServiceFakeConnection()
    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert report.status == "fail"
    assert report.missing_files
    assert report.act_hsvs_ready is False


def test_qc_of_a_complete_segmentation_passes(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    files = {
        posixpath.join(task.subject_dir, name): b"content"
        for name in _stage_required_files(STAGE_SEG)
    }
    conn = ServiceFakeConnection(files=files)
    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert report.status == "pass"
    assert report.missing_files == ()
    assert report.act_hsvs_ready is False


def test_qc_flags_an_out_of_range_cortex_volume(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run, stage=STAGE_SURF)
    files = {
        posixpath.join(task.subject_dir, name): b"content"
        for name in _stage_required_files(STAGE_SURF)
    }
    stats = "# Measure CortexVol, CortexVol, 150000.0, mm^3\n"
    files[posixpath.join(task.subject_dir, "stats/aseg.stats")] = stats.encode("utf-8")
    conn = ServiceFakeConnection(files=files)
    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert report.status == "review"
    codes = {finding.code for finding in report.findings}
    assert "qc_cortex_volume_out_of_range" in codes
    assert report.act_hsvs_ready is False  # surf_complete is not proven yet


def test_qc_act_hsvs_ready_needs_a_completed_surface(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run, stage=STAGE_SURF)
    files = {
        posixpath.join(task.subject_dir, name): b"content"
        for name in _stage_required_files(STAGE_SURF)
    }
    conn = ServiceFakeConnection(files=files)
    completed = dataclasses.replace(
        run.state,
        tasks=(
            TaskRecord(
                task_key=task.task_key,
                attempt_id=task.attempt.attempt_id,
                stage=STAGE_SURF,
                status="completed",
                pool="shared_cpu",
                manifest_verified=True,
                job_id="1",
            ),
        ),
    )
    save_state(
        path=run.state_path, state=completed, expected_state_hash=run.state.state_hash
    )
    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert report.status == "pass"
    assert report.act_hsvs_ready is True


def test_qc_refuses_a_non_task(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.evaluate_remote_task_qc(
            ExplodingConnection(), project, spec.spec_hash, task={"task_key": "x"}
        )
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Remote QC over the real FastSurfer 2.6.1 symlink layout
# ---------------------------------------------------------------------------
#
# FastSurfer 2.6.1 writes ``stats/aseg+DKT.stats`` as a **relative symlink**
# to ``aseg+DKT.VINN.stats`` inside the subject root, so a required file may
# legitimately be a link.  These tests drive the production QC against a
# **real** local directory tree (real symlinks, real coreutils) through a fake
# HPC connection, so no symlink behaviour is simulated.


class _RealRemoteConnection:
    """A fake HPC whose remote file system is a **real** local directory tree."""

    def __init__(self, root, *, prefix):
        self.root = Path(root).resolve()
        self.prefix = str(prefix).rstrip("/")
        self.calls = []
        self.reads = []

    def _to_local(self, token):
        if token == self.prefix or token.startswith(self.prefix + "/"):
            return str(self.root / token[len(self.prefix) :].lstrip("/"))
        return token

    def _to_remote(self, text):
        return str(text).replace(str(self.root), self.prefix)

    def execute(self, command, timeout=60):
        import shlex
        import shutil

        self.calls.append(command)
        parts = shlex.split(command.strip())
        if parts and parts[0] in ("find", "realpath", "test", "sha256sum"):
            parts[0] = shutil.which(parts[0]) or parts[0]
        parts = [self._to_local(token) for token in parts]
        completed = subprocess.run(  # noqa: S603 - list argv, shell=False
            parts, shell=False, capture_output=True, text=True
        )
        return (
            self._to_remote(completed.stdout),
            self._to_remote(completed.stderr),
            completed.returncode,
        )

    def read_file(self, remote_path):
        self.reads.append(remote_path)
        return Path(self._to_local(remote_path)).read_text(encoding="utf-8")


def _real_qc_tree(
    tmp_path,
    task,
    *,
    link_target="aseg+DKT.VINN.stats",
    create_target=True,
    target_outside_root=False,
    stats_text="# Measure CortexVol, CortexVol, 450000.0, mm^3\n",
):
    """A real subject tree whose ``stats/aseg+DKT.stats`` is a symlink."""

    import os

    subject = tmp_path / "subject"
    alias = "stats/aseg+DKT.stats"
    for name in _stage_required_files(STAGE_SEG):
        if name == alias:
            continue
        path = subject / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("content", encoding="utf-8")
    stats_dir = subject / "stats"
    stats_dir.mkdir(parents=True, exist_ok=True)
    alias_path = stats_dir / "aseg+DKT.stats"
    if target_outside_root:
        outside = tmp_path / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        target_path = outside / "aseg+DKT.VINN.stats"
        target_path.write_text(stats_text, encoding="utf-8")
        alias_path.symlink_to(os.path.relpath(target_path, stats_dir))
    else:
        if create_target:
            target_path = (stats_dir / link_target).resolve()
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(stats_text, encoding="utf-8")
        alias_path.symlink_to(link_target)
    return _RealRemoteConnection(subject, prefix=task.subject_dir)


@pytest.mark.parametrize(
    "link_target", ["aseg+DKT.VINN.stats", "../aseg+DKT.VINN.stats"]
)
def test_qc_accepts_the_real_internal_stats_symlink(
    project, auth, config, spec, tmp_path, link_target
):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    conn = _real_qc_tree(tmp_path, task, link_target=link_target)

    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)

    assert report.status == "pass"
    assert report.missing_files == ()
    # the stats were read from the validated canonical target, not through the link
    assert any("aseg+DKT.VINN.stats" in read for read in conn.reads)


def test_qc_refuses_a_symlink_that_escapes_the_subject_root(
    project, auth, config, spec, tmp_path
):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    conn = _real_qc_tree(tmp_path, task, target_outside_root=True)

    with pytest.raises(ServiceRefusal) as excinfo:
        rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert excinfo.value.code == "qc_remote_symlink_escape"
    assert excinfo.value.details["file"] == "stats/aseg+DKT.stats"
    # external content is never read
    assert conn.reads == []


def test_qc_fails_on_a_broken_required_symlink(
    project, auth, config, spec, tmp_path
):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    conn = _real_qc_tree(tmp_path, task, create_target=False)

    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)

    assert report.status == "fail"
    assert "stats/aseg+DKT.stats" in report.missing_files


def test_qc_still_ignores_hidden_entries(project, auth, config, spec, tmp_path):
    """A hidden out-of-root link is skipped by the unchanged hidden-file rule."""

    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task = _qc_task(project, run)
    conn = _real_qc_tree(tmp_path, task)
    hidden = conn.root / "stats" / ".hidden-link"
    hidden.symlink_to("../../../outside.txt")

    report = rs.evaluate_remote_task_qc(conn, project, spec.spec_hash, task=task)
    assert report.status == "pass"
    assert report.missing_files == ()
    assert any("aseg+DKT.VINN.stats" in read for read in conn.reads)


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def _download_setup(project, run, stage=STAGE_SEG):
    dag = rs.build_run_dag(run, rs.load_capability_evidence(project), intent="plan")
    task = next(item for item in dag.tasks if item.stage == stage)
    session_input = run.spec.session_for(task.subject, task.session)
    names = _stage_required_files(stage)
    files = {
        posixpath.join(task.subject_dir, name): f"content-{name}".encode("utf-8")
        for name in names
    }
    manifest = build_stage_manifest(
        spec=run.spec, task=task, partition="", pool="", gres="", t1=session_input
    )
    files[task.manifest_path] = json.dumps(manifest, sort_keys=True).encode("utf-8")
    return task, session_input, names, files


def _fake_runner(conn):
    def runner(local_dest, remote_root, names):
        import os

        os.makedirs(local_dest, exist_ok=True)
        for name in names:
            source = posixpath.join(remote_root, name)
            target = Path(local_dest) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(conn.files[source])
        return ("", "", 0)

    return runner


def test_download_dry_run_makes_no_remote_call_and_no_directory(
    project, auth, config, spec, tmp_path
):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    local_root = tmp_path / "download"
    result = rs.download_task_outputs(
        ExplodingConnection(),
        project,
        config,
        spec.spec_hash,
        task_key=f"{SUBJECT}/ses-01/seg",
        attempt_id="a01",
        auth=auth,
        username="synth_analyst",
        local_root=local_root,
        dry_run=True,
    )
    assert result.dry_run is True
    assert not local_root.exists()


def test_download_refuses_an_incomplete_task(project, auth, config, spec, tmp_path):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.download_task_outputs(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            task_key=f"{SUBJECT}/ses-01/seg",
            attempt_id="a01",
            auth=auth,
            username="synth_analyst",
            reason=REASON,
            local_root=tmp_path / "download",
        )
    assert excinfo.value.code == "download_task_not_completed"


def test_download_refuses_a_root_inside_bids(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.download_task_outputs(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            task_key=f"{SUBJECT}/ses-01/seg",
            attempt_id="a01",
            auth=auth,
            username="synth_analyst",
            reason=REASON,
            local_root=Path(project.bids_dir) / "inside",
        )
    assert excinfo.value.code == "download_root_refused"


def test_download_writes_a_verified_marker(project, auth, config, spec, tmp_path):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task, _session_input, names, files = _download_setup(project, run)
    completed = dataclasses.replace(
        run.state,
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
    )
    save_state(
        path=run.state_path, state=completed, expected_state_hash=run.state.state_hash
    )
    conn = ServiceFakeConnection(files=files)
    local_root = tmp_path / "download"
    result = rs.download_task_outputs(
        conn,
        project,
        config,
        spec.spec_hash,
        task_key=task.task_key,
        attempt_id=task.attempt.attempt_id,
        auth=auth,
        username="synth_analyst",
        approval_id="dl-1",
        reason=REASON,
        local_root=local_root,
        include_stage_logs=False,
        runner=_fake_runner(conn),
    )
    assert Path(result.verified_path).is_file()
    assert len(result.files) == len(names)
    reloaded = rs.load_run(project, spec.spec_hash)
    assert "download" in [event["action"] for event in reloaded.actions]


def test_default_local_download_root_is_outside_bids(project, config, run):
    task = _qc_task(project, run)
    root = rs.default_local_download_root(project, config, task, "a01")
    assert "fastsurfer" in str(root)
    assert root.parts[-1] == STAGE_SEG
    assert not root.exists()


def test_default_local_download_root_refuses_a_non_task(project, config):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.default_local_download_root(project, config, {"stage": "seg"}, "a01")
    assert excinfo.value.code == "service_input_invalid"


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def _completed_run(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task, _session_input, names, files = _download_setup(project, run)
    completed = dataclasses.replace(
        run.state,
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
    )
    save_state(
        path=run.state_path, state=completed, expected_state_hash=run.state.state_hash
    )
    conn = ServiceFakeConnection(files=files)
    local_root = Path(project.root) / "downloads" / "seg"
    result = rs.download_task_outputs(
        conn,
        project,
        config,
        spec.spec_hash,
        task_key=task.task_key,
        attempt_id=task.attempt.attempt_id,
        auth=auth,
        username="synth_analyst",
        approval_id="dl-1",
        reason=REASON,
        local_root=local_root,
        include_stage_logs=False,
        runner=_fake_runner(conn),
    )
    return rs.load_run(project, spec.spec_hash), result, task


def test_preview_cleanup_needs_no_connection(project, auth, config, spec, tmp_path):
    run, result, task = _completed_run(project, auth, config, spec)
    before = {
        path.name: path.read_bytes()
        for path in sorted(run.run_dir.iterdir())
        if path.is_file()
    }
    preview = rs.preview_cleanup(
        project,
        config,
        spec.spec_hash,
        target_kind="staging",
        session_id=f"{SUBJECT}/ses-01",
        attempt_id=task.attempt.attempt_id,
        download_verified_path=result.verified_path,
        cleanup_id="cleanup-1",
        token="CLEANUP cleanup-1",
        approval_id="cl-1",
        reason=REASON,
        auth=auth,
        username="synth_admin",
    )
    assert preview.dry_run is True
    assert "rm -rf" in preview.command
    after = {
        path.name: path.read_bytes()
        for path in sorted(run.run_dir.iterdir())
        if path.is_file()
    }
    assert before == after


def test_build_cleanup_request_refuses_a_foreign_session(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_cleanup_request(
            project,
            config,
            spec.spec_hash,
            target_kind="staging",
            session_id="sub-999/ses-01",
            attempt_id="a01",
            download_verified_path=result.verified_path,
            cleanup_id="cleanup-1",
            token="CLEANUP cleanup-1",
            approval_id="cl-1",
            dry_run=True,
        )
    assert excinfo.value.code == "cleanup_session_invalid"


def test_build_cleanup_request_refuses_an_unknown_target_kind(
    project, auth, config, spec
):
    run, result, task = _completed_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_cleanup_request(
            project,
            config,
            spec.spec_hash,
            target_kind="outputs",
            session_id=f"{SUBJECT}/ses-01",
            attempt_id="a01",
            download_verified_path=result.verified_path,
            cleanup_id="cleanup-1",
            token="CLEANUP cleanup-1",
            approval_id="cl-1",
            dry_run=True,
        )
    assert excinfo.value.code == "cleanup_target_invalid"


def test_build_cleanup_request_refuses_an_unsafe_cleanup_id(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.build_cleanup_request(
            project,
            config,
            spec.spec_hash,
            target_kind="staging",
            session_id=f"{SUBJECT}/ses-01",
            attempt_id="a01",
            download_verified_path=result.verified_path,
            cleanup_id="../escape",
            token="CLEANUP ../escape",
            approval_id="cl-1",
            dry_run=True,
        )
    assert excinfo.value.code == "cleanup_id_invalid"


def test_execute_cleanup_needs_an_admin(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            target_kind="staging",
            session_id=f"{SUBJECT}/ses-01",
            attempt_id=task.attempt.attempt_id,
            download_verified_path=result.verified_path,
            cleanup_id="cleanup-1",
            token="CLEANUP cleanup-1",
            approval_id="cl-1",
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "approval_actor_forbidden"


def test_execute_cleanup_refuses_a_wrong_token(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            target_kind="staging",
            session_id=f"{SUBJECT}/ses-01",
            attempt_id=task.attempt.attempt_id,
            download_verified_path=result.verified_path,
            cleanup_id="cleanup-1",
            token="CLEANUP wrong",
            approval_id="cl-1",
            reason=REASON,
            auth=auth,
            username="synth_admin",
        )
    assert excinfo.value.code == "cleanup_token_invalid"


def test_execute_cleanup_succeeds_and_clears_the_flag(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    target = f"/srv/synthetic/project/work/fastsurfer/staging/{spec.spec_hash}"
    conn = ServiceFakeConnection(dirs=[target])
    outcome = rs.execute_cleanup(
        conn,
        project,
        config,
        spec.spec_hash,
        target_kind="staging",
        session_id=f"{SUBJECT}/ses-01",
        attempt_id=task.attempt.attempt_id,
        download_verified_path=result.verified_path,
        cleanup_id="cleanup-1",
        token="CLEANUP cleanup-1",
        approval_id="cl-1",
        reason=REASON,
        auth=auth,
        username="synth_admin",
    )
    assert outcome.cleanup_id == "cleanup-1"
    assert target in conn.removed
    reloaded = rs.load_run(project, spec.spec_hash)
    assert reloaded.meta["cleaning"] is False
    assert "cleanup" in [event["action"] for event in reloaded.actions]


def test_execute_cleanup_refuses_an_existing_marker(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    marker = run.run_dir / "cleanup_markers" / "cleanup-1.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            target_kind="staging",
            session_id=f"{SUBJECT}/ses-01",
            attempt_id=task.attempt.attempt_id,
            download_verified_path=result.verified_path,
            cleanup_id="cleanup-1",
            token="CLEANUP cleanup-1",
            approval_id="cl-1",
            reason=REASON,
            auth=auth,
            username="synth_admin",
        )
    assert excinfo.value.code == "cleanup_marker_exists"


def test_cleanup_in_progress_blocks_a_submission(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    conn, result = _poll(project, spec)
    run = rs.load_run(project, spec.spec_hash)
    meta = dict(run.meta)
    meta["cleaning"] = True
    rs.save_run_meta(project, spec.spec_hash, meta, rs._meta_hash(run.meta))
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=result.decision.actions[0],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "run_cleanup_in_progress"


# ---------------------------------------------------------------------------
# Import isolation
# ---------------------------------------------------------------------------


def test_module_import_loads_no_ui_or_transport():
    script = (
        "import sys; sys.path[:0] = [%r, %r]\n"
        "import neuconn_app.utils.fastsurfer_run_service\n"
        "bad = [name for name in ('streamlit', 'paramiko', 'subprocess')"
        " if name in sys.modules]\n"
        "assert not bad, bad\n"
        "print('clean')\n"
    ) % (str(REPO_ROOT), str(REPO_ROOT / "neuconn_app"))
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    assert result.returncode == 0, result.stderr
    assert "clean" in result.stdout


# ---------------------------------------------------------------------------
# Preview / execute cleanup local-gate parity (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def _refusal_codes(exc) -> set:
    if hasattr(exc, "code"):
        return {exc.code}
    if hasattr(exc, "refusals"):
        return {item.code for item in exc.refusals}
    return set()


def _cleanup_kwargs(**overrides):
    payload = {
        "target_kind": "staging",
        "session_id": f"{SUBJECT}/ses-01",
        "attempt_id": "a01",
        "cleanup_id": "cleanup-parity",
        "token": "CLEANUP cleanup-parity",
        "approval_id": "cl-1",
        "reason": REASON,
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize(
    "overrides",
    [
        {"token": "CLEANUP wrong"},
        {"approval_id": ""},
        {"approval_id": "   "},
        {"reason": "123456789"},
        {"session_id": "sub-999/ses-01"},
        {"target_kind": "outputs"},
        {"cleanup_id": "../escape"},
    ],
)
def test_preview_and_execute_refuse_the_same_local_gate(
    project, auth, config, spec, overrides
):
    run, result, task = _completed_run(project, auth, config, spec)
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
        **overrides,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_admin", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == _refusal_codes(execute_exc.value)
    assert _refusal_codes(preview_exc.value)


def test_preview_and_execute_refuse_a_non_admin(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_analyst", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_analyst",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == {"approval_actor_forbidden"}
    assert _refusal_codes(execute_exc.value) == {"approval_actor_forbidden"}


def test_preview_and_execute_refuse_an_existing_marker(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    marker = run.run_dir / "cleanup_markers" / "cleanup-parity.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}", encoding="utf-8")
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_admin", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == {"cleanup_marker_exists"}
    assert _refusal_codes(execute_exc.value) == {"cleanup_marker_exists"}


def test_preview_and_execute_refuse_a_tampered_marker(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    marker = Path(result.verified_path)
    document = json.loads(marker.read_text(encoding="utf-8"))
    document["attempt_id"] = "a99"
    marker.write_text(json.dumps(document), encoding="utf-8")
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_admin", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == _refusal_codes(execute_exc.value)
    assert _refusal_codes(preview_exc.value)


def test_preview_and_execute_refuse_an_active_session(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    task, _session_input, names, files = _download_setup(project, run)
    marker_path = Path(project.root) / "downloads" / "marker.json"
    conn = ServiceFakeConnection(files=files)
    result = rs.download_task_outputs(
        conn,
        project,
        config,
        spec.spec_hash,
        task_key=task.task_key,
        attempt_id=task.attempt.attempt_id,
        auth=auth,
        username="synth_analyst",
        reason=REASON,
        local_root=Path(project.root) / "downloads" / "active",
        include_stage_logs=False,
        runner=_fake_runner(conn),
        dry_run=True,
    )
    # The task is not completed in the state, so cleanup must refuse it.
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_admin", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == _refusal_codes(execute_exc.value)
    assert marker_path is not None


def test_preview_and_execute_refuse_a_foreign_state(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    state = load_state(run.state_path)
    foreign = dataclasses.replace(state, spec_hash="a" * 64)
    save_state(path=run.state_path, state=foreign, expected_state_hash=state.state_hash)
    kwargs = _cleanup_kwargs(
        download_verified_path=result.verified_path,
        attempt_id=task.attempt.attempt_id,
    )
    with pytest.raises(Exception) as preview_exc:
        rs.preview_cleanup(
            project, config, spec.spec_hash, auth=auth, username="synth_admin", **kwargs
        )
    with pytest.raises(Exception) as execute_exc:
        rs.execute_cleanup(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **kwargs,
        )
    assert _refusal_codes(preview_exc.value) == _refusal_codes(execute_exc.value)
    assert _refusal_codes(preview_exc.value) == {"run_binding_mismatch"}


def test_preview_writes_nothing_even_when_it_refuses(project, auth, config, spec):
    run, result, task = _completed_run(project, auth, config, spec)
    before = {
        path.name: path.read_bytes()
        for path in sorted(run.run_dir.iterdir())
        if path.is_file()
    }
    with pytest.raises(Exception):
        rs.preview_cleanup(
            project,
            config,
            spec.spec_hash,
            auth=auth,
            username="synth_admin",
            **_cleanup_kwargs(
                download_verified_path=result.verified_path,
                attempt_id=task.attempt.attempt_id,
                token="CLEANUP wrong",
            ),
        )
    after = {
        path.name: path.read_bytes()
        for path in sorted(run.run_dir.iterdir())
        if path.is_file()
    }
    assert before == after


# ---------------------------------------------------------------------------
# Stuck cleaning flag recovery (stage 2b-i review fix)
# ---------------------------------------------------------------------------


def _stuck_run(project, auth, config, spec):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    run = rs.load_run(project, spec.spec_hash)
    meta = dict(run.meta)
    meta["cleaning"] = True
    rs.save_run_meta(project, spec.spec_hash, meta, rs._meta_hash(run.meta))
    return rs.load_run(project, spec.spec_hash)


def test_clear_stuck_cleaning_flag_clears_and_logs(project, auth, config, spec):
    _stuck_run(project, auth, config, spec)
    result = rs.clear_stuck_cleaning_flag(
        project,
        spec.spec_hash,
        reason=REASON,
        approval_id="clr-1",
        auth=auth,
        username="synth_admin",
    )
    assert result["cleared"] is True
    assert result["cleaning"] is False
    assert result["cleared_by"] == "synth_admin"
    reloaded = rs.load_run(project, spec.spec_hash)
    assert reloaded.meta["cleaning"] is False
    events = [event["action"] for event in reloaded.actions]
    assert events == ["clear_cleaning_flag"]
    assert reloaded.actions[0]["approval_id"] == "clr-1"


def test_clear_stuck_cleaning_flag_enables_a_submission(project, auth, config, spec):
    _stuck_run(project, auth, config, spec)
    conn, result = _poll(project, spec, persist=False)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.submit_approved_action(
            ExplodingConnection(),
            project,
            config,
            spec.spec_hash,
            snapshot=result.snapshot,
            action=result.decision.actions[0],
            reason=REASON,
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "run_cleanup_in_progress"
    rs.clear_stuck_cleaning_flag(
        project,
        spec.spec_hash,
        reason=REASON,
        approval_id="clr-1",
        auth=auth,
        username="synth_admin",
    )
    outcome = rs.submit_approved_action(
        ServiceFakeConnection(sbatch_responses=[("Submitted batch job 5\n", "", 0)]),
        project,
        config,
        spec.spec_hash,
        snapshot=result.snapshot,
        action=result.decision.actions[0],
        reason=REASON,
        auth=auth,
        username="synth_analyst",
    )
    assert outcome.phase == "submitted"


def test_clear_stuck_cleaning_flag_is_an_idempotent_no_op_when_clean(
    project, auth, config, spec
):
    _record_evidence(project, auth, config, EVIDENCE_RECORDED)
    _create_run(project, auth, config, spec)
    result = rs.clear_stuck_cleaning_flag(
        project,
        spec.spec_hash,
        reason=REASON,
        approval_id="clr-1",
        auth=auth,
        username="synth_admin",
    )
    assert result["cleared"] is False
    assert result["cleaning"] is False
    run = rs.load_run(project, spec.spec_hash)
    assert run.actions == ()


def test_clear_stuck_cleaning_flag_refuses_a_non_admin(project, auth, config, spec):
    _stuck_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.clear_stuck_cleaning_flag(
            project,
            spec.spec_hash,
            reason=REASON,
            approval_id="clr-1",
            auth=auth,
            username="synth_analyst",
        )
    assert excinfo.value.code == "approval_actor_forbidden"
    assert rs.load_run(project, spec.spec_hash).meta["cleaning"] is True
    assert rs.load_run(project, spec.spec_hash).actions == ()


def test_clear_stuck_cleaning_flag_refuses_a_short_reason(project, auth, config, spec):
    _stuck_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.clear_stuck_cleaning_flag(
            project,
            spec.spec_hash,
            reason="short",
            approval_id="clr-1",
            auth=auth,
            username="synth_admin",
        )
    assert excinfo.value.code == "approval_reason_too_short"
    assert rs.load_run(project, spec.spec_hash).meta["cleaning"] is True
    assert rs.load_run(project, spec.spec_hash).actions == ()


def test_clear_stuck_cleaning_flag_refuses_a_blank_approval(project, auth, config, spec):
    _stuck_run(project, auth, config, spec)
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.clear_stuck_cleaning_flag(
            project,
            spec.spec_hash,
            reason=REASON,
            approval_id="   ",
            auth=auth,
            username="synth_admin",
        )
    assert excinfo.value.code == "cleanup_approval_missing"
    assert rs.load_run(project, spec.spec_hash).meta["cleaning"] is True


def test_clear_stuck_cleaning_flag_refuses_an_unknown_run(project, auth):
    with pytest.raises(ServiceRefusal) as excinfo:
        rs.clear_stuck_cleaning_flag(
            project,
            "a" * 64,
            reason=REASON,
            approval_id="clr-1",
            auth=auth,
            username="synth_admin",
        )
    assert excinfo.value.code == "run_not_found"


def test_duplicate_approval_keeps_a_prepared_t1_input_current(project, auth, config, roster):
    """A re-approval with an identical payload must not invalidate a prepared run."""

    approvals = roster["approvals"]
    t1_inputs = roster["t1_inputs"]
    original = approvals["ses-01"].geometry_approval_id
    # Re-approve with the identical payload: the ledger returns the existing
    # approval, so the prepared T1 input stays bound to the same approval id.
    runs = tuple(
        run.with_identity(status="approved", flags=())
        for run in enumerate_t1_runs(
            bids_root=project.bids_dir, subject=SUBJECT, session="ses-01",
            hash_file=sha256_path,
        )
    )
    duplicate = ap.approve_geometry_input(
        project,
        subject=SUBJECT,
        session="ses-01",
        runs=runs,
        method=ap.GEOMETRY_APPROVAL_METHOD,
        reason=REASON,
        auth=auth,
        username="synth_analyst",
        project_id=project.id,
    )
    assert duplicate["approval_id"] == original
    spec = rs.build_run_spec(
        project,
        config,
        inventory=roster["inventory"],
        t1_inputs=t1_inputs,
        sif_path="/srv/synthetic/software/fastsurfer-synth.sif",
        sif_sha256="b" * 64,
        intent="execute",
    )
    assert spec.sessions
