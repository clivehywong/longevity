"""Focused, synthetic-only tests for ``neuconn_app.utils.fastsurfer_state``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_state as st  # noqa: E402
from neuconn_app.utils.fastsurfer_scheduler import (  # noqa: E402
    LimitSnapshot,
    ObservedTask,
    SchedulerSnapshot,
    plan_submissions,
)
from neuconn_app.utils.fastsurfer_slurm import AttemptRecord, build_stage_dag  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import STAGE_SEG, SpecRefused  # noqa: E402
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    SYNTH_GPU_A,
    synthetic_evidence,
    synthetic_pools,
    synthetic_spec,
)


def _codes(exc: SpecRefused):
    return set(exc.codes)


def _dag():
    return build_stage_dag(
        spec=synthetic_spec(),
        pools=synthetic_pools(),
        evidence=synthetic_evidence(),
        attempts={},
        default_attempt=AttemptRecord(attempt_id="a01"),
    )


def _snapshot(*, sequence=1, spec=None, tasks=()):
    target = spec if spec is not None else synthetic_spec()
    return SchedulerSnapshot(
        sequence=sequence,
        spec_hash=target.spec_hash,
        config_hash=target.config_hash,
        pools=synthetic_pools(),
        limits=LimitSnapshot(configured_global_cap=8),
        tasks=tuple(tasks),
    )


def _initial_state():
    spec = synthetic_spec()
    return st.new_state(spec_hash=spec.spec_hash, config_hash=spec.config_hash)


def _action(task_key="sub-001/ses-01/seg", attempt="a01", partition=SYNTH_GPU_A):
    from neuconn_app.utils.fastsurfer_scheduler import SubmissionAction

    return SubmissionAction(
        action_key="action-key",
        task_key=task_key,
        attempt_id=attempt,
        approval_id="",
        stage=STAGE_SEG,
        device_class="gpu",
        device="cuda",
        pool=partition,
        partition=partition,
        partition_allowlist=(partition,),
        gres="gpu:1",
        expected_gpu_models=(),
        submission_key=f"{task_key}|{attempt}",
    )


# ---------------------------------------------------------------------------
# Construction and serialisation
# ---------------------------------------------------------------------------


def test_new_state_requires_a_spec_hash():
    with pytest.raises(SpecRefused) as excinfo:
        st.new_state(spec_hash="", config_hash="c")
    assert "state_invalid" in _codes(excinfo.value)


def test_new_state_requires_a_config_hash():
    with pytest.raises(SpecRefused) as excinfo:
        st.new_state(spec_hash="s", config_hash="")
    assert "state_invalid" in _codes(excinfo.value)


@pytest.mark.parametrize("spec_hash", [None, 5, ["s"], "", "   "])
def test_new_state_refuses_a_non_string_or_empty_spec_hash(spec_hash):
    with pytest.raises(SpecRefused) as excinfo:
        st.new_state(spec_hash=spec_hash, config_hash="c")
    assert "state_invalid" in _codes(excinfo.value)


def test_new_state_accepts_a_non_empty_string_spec_hash():
    state = st.new_state(spec_hash="spec-hash-1", config_hash="c")
    assert state.spec_hash == "spec-hash-1"


def test_state_round_trips_and_verifies_its_hash():
    state = _initial_state()
    rebuilt = st.SchedulerState.from_dict(state.to_dict())
    assert rebuilt.state_hash == state.state_hash


def test_state_from_dict_refuses_a_tampered_document():
    payload = _initial_state().to_dict()
    payload["paused"] = True
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(payload)
    assert "state_hash_mismatch" in _codes(excinfo.value)


def test_state_from_dict_refuses_an_unsupported_schema_version():
    payload = _initial_state().to_dict()
    payload["schema_version"] = st.STATE_SCHEMA_VERSION + 1
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(payload)
    assert "state_schema_unsupported" in _codes(excinfo.value)


def test_state_from_dict_refuses_a_non_mapping():
    with pytest.raises(SpecRefused) as excinfo:
        st.SchedulerState.from_dict(["not", "a", "mapping"])
    assert "state_invalid" in _codes(excinfo.value)


def test_state_hash_is_order_independent_for_submissions():
    first = st.SubmissionRecord(
        submission_key="a|1", task_key="a", attempt_id="1", stage=STAGE_SEG,
        pool=SYNTH_GPU_A, partition=SYNTH_GPU_A, action_key="k1", sequence=1,
    )
    second = st.SubmissionRecord(
        submission_key="b|1", task_key="b", attempt_id="1", stage=STAGE_SEG,
        pool=SYNTH_GPU_A, partition=SYNTH_GPU_A, action_key="k2", sequence=1,
    )
    spec = synthetic_spec()
    left = st.SchedulerState(
        schema_version=st.STATE_SCHEMA_VERSION,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        last_sequence=1,
        last_snapshot_hash="h",
        submissions=(first, second),
    )
    right = st.SchedulerState(
        schema_version=st.STATE_SCHEMA_VERSION,
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        last_sequence=1,
        last_snapshot_hash="h",
        submissions=(second, first),
    )
    assert left.state_hash == right.state_hash


def test_an_unknown_submission_phase_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        st.SubmissionRecord(
            submission_key="a|1", task_key="a", attempt_id="1", stage=STAGE_SEG,
            pool=SYNTH_GPU_A, partition=SYNTH_GPU_A, action_key="k", sequence=1,
            phase="launched",
        )
    assert "submission_phase_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Two-phase submission
# ---------------------------------------------------------------------------


def test_begin_submission_records_a_planned_record_without_a_job_id():
    state = _initial_state()
    result = st.begin_submission(
        state=state,
        action=_action(),
        sequence=1,
        expected_state_hash=state.state_hash,
    )
    assert result.changed is True
    record = result.state.submission("sub-001/ses-01/seg|a01")
    assert record.phase == "planned"
    assert record.job_id == ""


def test_begin_submission_is_idempotent():
    state = _initial_state()
    first = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    second = st.begin_submission(
        state=first.state,
        action=_action(),
        sequence=2,
        expected_state_hash=first.state.state_hash,
    )
    assert second.changed is False
    assert len(second.state.submissions) == 1


def test_begin_submission_refuses_a_duplicate_with_a_different_payload():
    state = _initial_state()
    first = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    conflicting = _action(partition="other_pool")
    with pytest.raises(SpecRefused) as excinfo:
        st.begin_submission(
            state=first.state,
            action=conflicting,
            sequence=2,
            expected_state_hash=first.state.state_hash,
        )
    assert "duplicate_submission" in _codes(excinfo.value)


def test_mark_submitted_requires_a_safe_non_empty_job_id():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    for bad in ("", "   ", "12 34", "12;rm -rf /"):
        with pytest.raises(SpecRefused) as excinfo:
            st.mark_submitted(
                state=planned.state,
                submission_key="sub-001/ses-01/seg|a01",
                job_id=bad,
                expected_state_hash=planned.state.state_hash,
            )
        assert "job_id_invalid" in _codes(excinfo.value)


def test_mark_submitted_records_the_job_id():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    submitted = st.mark_submitted(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        job_id="12345",
        expected_state_hash=planned.state.state_hash,
    )
    record = submitted.state.submission("sub-001/ses-01/seg|a01")
    assert record.phase == "submitted"
    assert record.job_id == "12345"


def test_mark_submitted_refuses_an_unknown_submission():
    state = _initial_state()
    with pytest.raises(SpecRefused) as excinfo:
        st.mark_submitted(
            state=state,
            submission_key="nope|a01",
            job_id="1",
            expected_state_hash=state.state_hash,
        )
    assert "submission_phase_invalid" in _codes(excinfo.value)


def test_mark_submitted_refuses_a_second_different_job_id():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    submitted = st.mark_submitted(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        job_id="12345",
        expected_state_hash=planned.state.state_hash,
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.mark_submitted(
            state=submitted.state,
            submission_key="sub-001/ses-01/seg|a01",
            job_id="99999",
            expected_state_hash=submitted.state.state_hash,
        )
    assert "duplicate_submission" in _codes(excinfo.value)


def test_reconcile_found_marks_the_record_submitted():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    result = st.reconcile_unconfirmed(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=st.ReconcileEvidence(kind="found", job_id="777"),
        expected_state_hash=planned.state.state_hash,
    )
    record = result.state.submission("sub-001/ses-01/seg|a01")
    assert record.phase == "submitted"
    assert record.job_id == "777"


def test_reconcile_found_without_a_job_id_is_refused():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.reconcile_unconfirmed(
            state=planned.state,
            submission_key="sub-001/ses-01/seg|a01",
            evidence=st.ReconcileEvidence(kind="found"),
            expected_state_hash=planned.state.state_hash,
        )
    assert "job_id_invalid" in _codes(excinfo.value)


def test_reconcile_proven_absent_needs_an_operator_approval():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.reconcile_unconfirmed(
            state=planned.state,
            submission_key="sub-001/ses-01/seg|a01",
            evidence=st.ReconcileEvidence(kind="proven_absent"),
            expected_state_hash=planned.state.state_hash,
        )
    assert "reconcile_approval_missing" in _codes(excinfo.value)


def test_reconcile_proven_absent_voids_and_never_resubmits():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    voided = st.reconcile_unconfirmed(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=st.ReconcileEvidence(kind="proven_absent", approval_id="approval-1"),
        expected_state_hash=planned.state.state_hash,
    )
    record = voided.state.submission("sub-001/ses-01/seg|a01")
    assert record.phase == "voided"
    assert record.job_id == ""
    with pytest.raises(SpecRefused) as excinfo:
        st.mark_submitted(
            state=voided.state,
            submission_key="sub-001/ses-01/seg|a01",
            job_id="1",
            expected_state_hash=voided.state.state_hash,
        )
    assert "submission_phase_invalid" in _codes(excinfo.value)


def test_reconcile_unknown_leaves_the_record_uncertain():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    uncertain = st.reconcile_unconfirmed(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=st.ReconcileEvidence(kind="unknown"),
        expected_state_hash=planned.state.state_hash,
    )
    assert uncertain.state.submission("sub-001/ses-01/seg|a01").phase == "uncertain"


def test_reconcile_refuses_an_already_submitted_record():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    submitted = st.mark_submitted(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        job_id="1",
        expected_state_hash=planned.state.state_hash,
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.reconcile_unconfirmed(
            state=submitted.state,
            submission_key="sub-001/ses-01/seg|a01",
            evidence=st.ReconcileEvidence(kind="unknown"),
            expected_state_hash=submitted.state.state_hash,
        )
    assert "submission_phase_invalid" in _codes(excinfo.value)


def test_an_unknown_reconcile_kind_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        st.ReconcileEvidence(kind="maybe")
    assert "reconcile_evidence_invalid" in _codes(excinfo.value)


def test_no_transition_ever_deletes_a_planned_record():
    state = _initial_state()
    planned = st.begin_submission(
        state=state, action=_action(), sequence=1, expected_state_hash=state.state_hash
    )
    uncertain = st.reconcile_unconfirmed(
        state=planned.state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=st.ReconcileEvidence(kind="unknown"),
        expected_state_hash=planned.state.state_hash,
    )
    voided = st.reconcile_unconfirmed(
        state=uncertain.state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=st.ReconcileEvidence(kind="proven_absent", approval_id="approval-1"),
        expected_state_hash=uncertain.state.state_hash,
    )
    assert len(voided.state.submissions) == 1
    assert voided.state.submission("sub-001/ses-01/seg|a01") is not None


# ---------------------------------------------------------------------------
# apply_decision
# ---------------------------------------------------------------------------


def test_apply_decision_records_planned_submissions():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    result = st.apply_decision(
        state=state,
        decision=decision,
        snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    assert result.changed is True
    assert set(result.added_submissions)
    assert all(
        record.phase == "planned" for record in result.state.submissions
    )
    assert result.state.last_sequence == snapshot.sequence


def test_replaying_the_same_snapshot_changes_nothing():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    first = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    second = st.apply_decision(
        state=first.state, decision=decision, snapshot=snapshot,
        expected_state_hash=first.state.state_hash,
    )
    assert second.changed is False
    assert second.state.state_hash == first.state.state_hash


def test_an_older_snapshot_is_refused():
    spec = synthetic_spec()
    dag = _dag()
    first_snapshot = _snapshot(spec=spec, sequence=2)
    decision = plan_submissions(snapshot=first_snapshot, dag=dag)
    state = _initial_state()
    applied = st.apply_decision(
        state=state, decision=decision, snapshot=first_snapshot,
        expected_state_hash=state.state_hash,
    )
    older = _snapshot(spec=spec, sequence=1)
    older_decision = plan_submissions(snapshot=older, dag=dag)
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=applied.state, decision=older_decision, snapshot=older,
            expected_state_hash=applied.state.state_hash,
        )
    assert "stale_snapshot" in _codes(excinfo.value)


def test_reusing_a_sequence_with_different_content_is_refused():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec, sequence=2)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    applied = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    different = _snapshot(
        spec=spec,
        sequence=2,
        tasks=(
            ObservedTask(
                task_key="sub-001/ses-01/seg",
                attempt_id="a01",
                stage=STAGE_SEG,
                status="running",
                pool=SYNTH_GPU_A,
            ),
        ),
    )
    different_decision = plan_submissions(snapshot=different, dag=dag)
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=applied.state, decision=different_decision, snapshot=different,
            expected_state_hash=applied.state.state_hash,
        )
    assert "stale_snapshot" in _codes(excinfo.value)


def test_a_stale_expected_hash_refuses_and_produces_nothing():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=state, decision=decision, snapshot=snapshot,
            expected_state_hash="0" * 64,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_a_decision_for_another_spec_is_refused():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    other = st.SchedulerState(
        schema_version=st.STATE_SCHEMA_VERSION,
        spec_hash="0" * 64,
        config_hash=spec.config_hash,
        last_sequence=0,
        last_snapshot_hash="",
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=other, decision=decision, snapshot=snapshot,
            expected_state_hash=other.state_hash,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_a_decision_for_another_configuration_is_refused():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    other = st.SchedulerState(
        schema_version=st.STATE_SCHEMA_VERSION,
        spec_hash=spec.spec_hash,
        config_hash="0" * 64,
        last_sequence=0,
        last_snapshot_hash="",
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=other, decision=decision, snapshot=snapshot,
            expected_state_hash=other.state_hash,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_a_snapshot_for_another_spec_is_refused():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    foreign = SchedulerSnapshot(
        sequence=5,
        spec_hash="0" * 64,
        config_hash=spec.config_hash,
        pools=synthetic_pools(),
        limits=LimitSnapshot(configured_global_cap=8),
    )
    with pytest.raises(SpecRefused) as excinfo:
        st.apply_decision(
            state=state, decision=decision, snapshot=foreign,
            expected_state_hash=state.state_hash,
        )
    assert "stale_state" in _codes(excinfo.value)


def test_observed_task_states_are_merged_into_the_state():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec, sequence=3)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    applied = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    later = _snapshot(
        spec=spec,
        sequence=4,
        tasks=(
            ObservedTask(
                task_key="sub-001/ses-01/seg",
                attempt_id="a01",
                stage=STAGE_SEG,
                status="completed",
                pool=SYNTH_GPU_A,
                manifest_verified=True,
            ),
        ),
    )
    later_decision = plan_submissions(snapshot=later, dag=dag, state=applied.state)
    result = st.apply_decision(
        state=applied.state, decision=later_decision, snapshot=later,
        expected_state_hash=applied.state.state_hash,
    )
    records = {(item.task_key, item.attempt_id): item for item in result.state.tasks}
    assert records[("sub-001/ses-01/seg", "a01")].status == "completed"
    assert records[("sub-001/ses-01/seg", "a01")].manifest_verified is True


def test_a_paused_decision_is_recorded():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(
        spec=spec,
        tasks=(
            ObservedTask(
                task_key="sub-001/ses-01/seg",
                attempt_id="a01",
                stage=STAGE_SEG,
                status="failed",
                pool=SYNTH_GPU_A,
                error_kind="systemic_image",
            ),
        ),
    )
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    result = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    assert result.state.paused is True
    assert result.state.pause_reason
    assert result.added_submissions == ()


def test_transition_result_serialises():
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    result = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    payload = result.to_dict()
    assert payload["changed"] is True
    assert payload["state"]["state_hash"] == result.state.state_hash


# ---------------------------------------------------------------------------
# Persistence: compare-and-swap under a lock
# ---------------------------------------------------------------------------


def test_save_state_creates_the_document_on_the_documented_create_case(tmp_path: Path):
    state = _initial_state()
    path = tmp_path / "state.json"
    new_hash = st.save_state(path=path, state=state, expected_state_hash="")
    assert new_hash == state.state_hash
    assert st.load_state(path).state_hash == state.state_hash


def test_save_state_refuses_a_stale_expected_hash(tmp_path: Path):
    state = _initial_state()
    path = tmp_path / "state.json"
    st.save_state(path=path, state=state, expected_state_hash="")
    with pytest.raises(SpecRefused) as excinfo:
        st.save_state(path=path, state=state, expected_state_hash="0" * 64)
    assert "stale_state" in _codes(excinfo.value)
    assert st.load_state(path).state_hash == state.state_hash


def test_save_state_round_trips_a_transition(tmp_path: Path):
    spec = synthetic_spec()
    dag = _dag()
    snapshot = _snapshot(spec=spec)
    decision = plan_submissions(snapshot=snapshot, dag=dag)
    state = _initial_state()
    path = tmp_path / "state.json"
    st.save_state(path=path, state=state, expected_state_hash="")
    result = st.apply_decision(
        state=state, decision=decision, snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )
    st.save_state(
        path=path, state=result.state, expected_state_hash=state.state_hash
    )
    reloaded = st.load_state(path)
    assert reloaded.state_hash == result.state.state_hash
    assert reloaded.submission_keys() == result.state.submission_keys()


def test_load_state_refuses_a_missing_document(tmp_path: Path):
    with pytest.raises(SpecRefused) as excinfo:
        st.load_state(tmp_path / "absent.json")
    assert "state_invalid" in _codes(excinfo.value)


def test_load_state_refuses_a_tampered_document(tmp_path: Path):
    state = _initial_state()
    path = tmp_path / "state.json"
    st.save_state(path=path, state=state, expected_state_hash="")
    payload = state.to_dict()
    payload["paused"] = True
    import json

    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(SpecRefused) as excinfo:
        st.load_state(path)
    assert "state_hash_mismatch" in _codes(excinfo.value)


def test_save_state_takes_a_lock_file(tmp_path: Path):
    state = _initial_state()
    path = tmp_path / "state.json"
    st.save_state(path=path, state=state, expected_state_hash="")
    assert (tmp_path / "state.json.lock").exists()
