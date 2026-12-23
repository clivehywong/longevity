"""Malformed-input boundary tests for the four FastSurfer backend modules.

Every public boundary (``from_dict`` / ``build_spec`` / snapshot construction)
must turn a malformed payload into a structured :class:`SpecRefused` carrying the
original cause, and must never let a raw ``TypeError`` / ``ValueError`` /
``KeyError`` / ``AttributeError`` escape -- while never swallowing an
already-structured refusal.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_scheduler as sch  # noqa: E402
from neuconn_app.utils import fastsurfer_slurm as sl  # noqa: E402
from neuconn_app.utils import fastsurfer_spec as fs  # noqa: E402
from neuconn_app.utils import fastsurfer_state as st  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import SpecRefused  # noqa: E402
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    synthetic_config,
    synthetic_pin,
    synthetic_session,
    synthetic_spec,
)


def _codes(exc: SpecRefused):
    return set(exc.codes)


def _base_spec_payload():
    return synthetic_spec().to_dict()


# ---------------------------------------------------------------------------
# Spec boundaries
# ---------------------------------------------------------------------------


def test_spec_image_is_a_list():
    payload = _base_spec_payload()
    payload["image"] = [1, 2]
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_spec_image_is_none():
    payload = _base_spec_payload()
    payload["image"] = None
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_spec_stage_is_none():
    payload = _base_spec_payload()
    payload["stages"]["seg"] = None
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_spec_sessions_contain_none():
    payload = _base_spec_payload()
    payload["sessions"] = [None]
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_t1_provenance_is_a_number():
    payload = _base_spec_payload()
    payload["sessions"][0]["provenance"] = 5
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_t1_runs_are_a_number():
    payload = _base_spec_payload()
    payload["sessions"][0]["runs"] = 7
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_spec_payload_is_a_list():
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict([1, 2, 3])
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_build_spec_with_a_none_session():
    with pytest.raises(SpecRefused) as excinfo:
        fs.build_spec(
            config=synthetic_config(),
            stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
            pipeline_version="2.6.1",
            image=synthetic_pin(),
            sessions=(None,),
            geometry_ledger_id="g",
            identity_ledger_id="i",
        )
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_build_spec_with_a_none_image():
    with pytest.raises(SpecRefused) as excinfo:
        fs.build_spec(
            config=synthetic_config(),
            stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
            pipeline_version="2.6.1",
            image=None,
            sessions=(synthetic_session(),),
            geometry_ledger_id="g",
            identity_ledger_id="i",
        )
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_build_spec_with_a_non_mapping_config():
    with pytest.raises(SpecRefused) as excinfo:
        fs.build_spec(
            config=["not", "a", "mapping"],
            stream=fs.FREESURFER_STREAM_CROSS_SECTIONAL,
            pipeline_version="2.6.1",
            image=synthetic_pin(),
            sessions=(synthetic_session(),),
            geometry_ledger_id="g",
            identity_ledger_id="i",
        )
    assert "config_value_invalid" in _codes(excinfo.value)


def test_config_projection_with_a_scalar_hpc_block():
    config = synthetic_config()
    config["hpc"] = 5
    with pytest.raises(SpecRefused) as excinfo:
        fs.backend_config_projection(config)
    assert "config_value_invalid" in _codes(excinfo.value)


def test_pool_payload_is_none():
    with pytest.raises(SpecRefused) as excinfo:
        fs.PoolCapability.from_dict(None)
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_evidence_payload_is_a_list():
    with pytest.raises(SpecRefused) as excinfo:
        fs.ImageCapabilityEvidence.from_dict([1, 2])
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_a_structured_refusal_is_never_hidden_by_the_boundary_guard():
    """A refusal raised inside a guarded function must keep its own code."""

    with pytest.raises(SpecRefused) as excinfo:
        fs.PoolCapability.from_dict({"partition": "bad partition", "device_class": "cpu"})
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_boundary_chains_the_original_exception():
    @fs.boundary("spec_field_invalid", "test_boundary_chain")
    def fails():
        raise ValueError("bad value")

    with pytest.raises(SpecRefused) as excinfo:
        fails()
    assert isinstance(excinfo.value.__cause__, ValueError)
    assert str(excinfo.value.__cause__) == "bad value"


def test_boundary_passes_a_structured_refusal_through_unchanged():
    original = SpecRefused(
        (fs.Refusal(code="spec_field_invalid", message="structured boom"),)
    )

    @fs.boundary("spec_field_invalid", "test_boundary_passthrough")
    def fails():
        raise original

    with pytest.raises(SpecRefused) as excinfo:
        fails()
    assert excinfo.value is original
    assert excinfo.value.__cause__ is None


def test_the_boundary_refusal_records_the_original_cause():
    payload = _base_spec_payload()
    payload["image"] = [1, 2]
    with pytest.raises(SpecRefused) as excinfo:
        fs.FastSurferSpec.from_dict(payload)
    details = excinfo.value.refusals[0].details
    # The innermost guarded boundary reports itself; the outer ones never hide it.
    assert details["context"].endswith("from_dict")
    assert details["error"] in {"TypeError", "ValueError", "KeyError", "AttributeError"}
    assert details["cause"]


# ---------------------------------------------------------------------------
# Snapshot boundaries
# ---------------------------------------------------------------------------


def test_snapshot_pools_contain_none():
    with pytest.raises(SpecRefused) as excinfo:
        sch.SchedulerSnapshot.from_dict({"sequence": 1, "pools": [None]})
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_snapshot_tasks_contain_a_number():
    with pytest.raises(SpecRefused) as excinfo:
        sch.SchedulerSnapshot.from_dict({"sequence": 1, "tasks": [7]})
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_snapshot_is_a_list():
    with pytest.raises(SpecRefused) as excinfo:
        sch.SchedulerSnapshot.from_dict([1, 2])
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_snapshot_limits_are_a_number():
    with pytest.raises(SpecRefused) as excinfo:
        sch.SchedulerSnapshot.from_dict({"sequence": 1, "limits": 5})
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_plan_submissions_with_a_none_dag():
    snapshot = sch.SchedulerSnapshot(
        sequence=1, spec_hash="s", config_hash="c",
        limits=sch.LimitSnapshot(configured_global_cap=1),
    )
    with pytest.raises(SpecRefused) as excinfo:
        sch.plan_submissions(snapshot=snapshot, dag=None)
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_a_snapshot_refusal_is_never_hidden_by_the_boundary_guard():
    with pytest.raises(SpecRefused) as excinfo:
        sch.ObservedTask.from_dict(
            {"task_key": "x", "attempt_id": "a", "stage": "seg", "status": "exploded"}
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# State boundaries
# ---------------------------------------------------------------------------


def test_state_submissions_contain_none():
    payload = st.new_state(spec_hash="s", config_hash="c").to_dict()
    payload["submissions"] = [None]
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(payload)
    assert "state_invalid" in _codes(excinfo.value)


def test_state_tasks_contain_a_number():
    payload = st.new_state(spec_hash="s", config_hash="c").to_dict()
    payload["tasks"] = [3]
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(payload)
    assert "state_invalid" in _codes(excinfo.value)


def test_state_is_a_list():
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict([1, 2])
    assert "state_invalid" in _codes(excinfo.value)


def test_mark_submitted_with_a_none_job_id():
    from neuconn_app.utils.fastsurfer_scheduler import SubmissionAction

    state = st.new_state(spec_hash="s", config_hash="c")
    action = SubmissionAction(
        action_key="k",
        task_key="x",
        attempt_id="a",
        approval_id="",
        stage="seg",
        device_class="gpu",
        device="cuda",
        pool="p",
        partition="p",
        partition_allowlist=("p",),
        gres="gpu:1",
        expected_gpu_models=(),
        submission_key="x|a",
    )
    planned = st.begin_submission(
        state=state, action=action, sequence=1, expected_state_hash=state.state_hash
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.mark_submitted(
            state=planned.state,
            submission_key="x|a",
            job_id=None,
            expected_state_hash=planned.state.state_hash,
        )
    assert "job_id_invalid" in _codes(excinfo.value)


def test_a_state_refusal_is_never_hidden_by_the_boundary_guard():
    payload = st.new_state(spec_hash="s", config_hash="c").to_dict()
    payload["schema_version"] = 99
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(payload)
    assert "state_schema_unsupported" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Attempt boundaries
# ---------------------------------------------------------------------------


def test_attempt_record_with_a_none_attempt_id():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord(attempt_id=None)
    assert "attempt_id_invalid" in _codes(excinfo.value)


def test_attempt_record_with_a_numeric_reason():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord(attempt_id="a01", reason=7)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_attempt_record_from_dict_with_a_none_payload():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord.from_dict(None)
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_attempt_record_from_dict_with_a_list_payload():
    with pytest.raises(SpecRefused) as excinfo:
        sl.AttemptRecord.from_dict([1, 2])
    assert "spec_field_invalid" in _codes(excinfo.value)


def test_attempt_record_from_dict_round_trips():
    record = sl.AttemptRecord(attempt_id="a01", reason="initial", approval_id="")
    assert sl.AttemptRecord.from_dict(record.to_dict()) == record


def test_resolve_task_output_root_with_a_none_stage():
    spec = synthetic_spec()
    with pytest.raises(SpecRefused) as excinfo:
        sl.resolve_task_output_root(spec, spec.sessions[0], "a01", None)
    assert "stage_command_invalid" in _codes(excinfo.value) or "spec_field_invalid" in _codes(
        excinfo.value
    )
