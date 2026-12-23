"""Focused, synthetic-only tests for ``neuconn_app.utils.fastsurfer_scheduler``.

The controller is a pure function over snapshots, so every test builds a literal
snapshot.  No SSH, no subprocess, no SLURM command, no real pool.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from neuconn_app.utils import fastsurfer_scheduler as sch  # noqa: E402
from neuconn_app.utils.fastsurfer_scheduler import (  # noqa: E402
    LimitSnapshot,
    ObservedTask,
    SchedulerSnapshot,
    effective_caps,
    plan_submissions,
    render_action_script,
)
from neuconn_app.utils.fastsurfer_slurm import AttemptRecord, build_stage_dag  # noqa: E402
from neuconn_app.utils.fastsurfer_spec import STAGE_SEG, STAGE_SURF, SpecRefused  # noqa: E402
from neuconn_app.utils.fastsurfer_state import (  # noqa: E402
    ReconcileEvidence,
    SubmissionRecord,
    new_state,
    reconcile_unconfirmed,
)
from tests.fastsurfer_backend_fixtures import (  # noqa: E402
    SYNTH_CPU_A,
    SYNTH_GPU_A,
    SYNTH_GPU_B,
    synthetic_evidence,
    synthetic_pools,
    synthetic_session,
    synthetic_spec,
)


def _codes(exc: SpecRefused):
    return set(exc.codes)


def _dag(*, pools=None, sessions=None, attempts=None, default="a01", spec=None):
    return build_stage_dag(
        spec=spec if spec is not None else synthetic_spec(sessions=sessions),
        pools=pools if pools is not None else synthetic_pools(),
        evidence=synthetic_evidence(),
        attempts=attempts or {},
        default_attempt=AttemptRecord(attempt_id=default),
    )


def _snapshot(*, sequence=1, spec=None, dag=None, pools=None, limits=None, tasks=()):
    target = spec if spec is not None else synthetic_spec()
    return SchedulerSnapshot(
        sequence=sequence,
        spec_hash=(dag.spec_hash if dag is not None else target.spec_hash),
        config_hash=(dag.config_hash if dag is not None else target.config_hash),
        pools=pools if pools is not None else synthetic_pools(),
        limits=limits if limits is not None else LimitSnapshot(configured_global_cap=8),
        tasks=tuple(tasks),
    )


def _limits(**kwargs):
    base = {"configured_global_cap": 8}
    base.update(kwargs)
    return LimitSnapshot(**base)


def _seg_observed(spec, *, attempt="a01", status="completed", verified=True, pool=SYNTH_GPU_A):
    return tuple(
        ObservedTask(
            task_key=f"{session.subject_label}/{session.session_label}/{STAGE_SEG}",
            attempt_id=attempt,
            stage=STAGE_SEG,
            status=status,
            pool=pool,
            manifest_verified=verified,
        )
        for session in spec.sessions
    )


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


def test_caps_are_the_minimum_of_every_verified_limit():
    snapshot = _snapshot(
        limits=LimitSnapshot(
            configured_global_cap=10,
            qos_max_running=6,
            account_max_running=4,
            group_max_running=9,
        )
    )
    _pool_caps, global_cap = effective_caps(snapshot)
    assert global_cap == 4


def test_workload_max_concurrent_bounds_the_cap():
    snapshot = _snapshot(limits=LimitSnapshot(configured_global_cap=8))
    _pool_caps, global_cap = effective_caps(snapshot, workload_max_concurrent=3)
    assert global_cap == 3


def test_no_cap_at_all_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        effective_caps(_snapshot(limits=LimitSnapshot()))
    assert "config_key_missing" in _codes(excinfo.value)


def test_non_positive_cap_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        effective_caps(_snapshot(limits=LimitSnapshot(configured_global_cap=0)))
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_pool_cap_is_bounded_by_the_global_cap():
    snapshot = _snapshot(
        limits=LimitSnapshot(
            configured_global_cap=3,
            configured_pool_caps={SYNTH_GPU_A: 10, SYNTH_CPU_A: 2},
        )
    )
    pool_caps, global_cap = effective_caps(snapshot)
    assert global_cap == 3
    assert pool_caps[SYNTH_GPU_A] == 3
    assert pool_caps[SYNTH_CPU_A] == 2


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def test_default_initial_pool_is_the_verified_gpu_pool_only():
    dag = _dag()
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    assert {action.pool for action in decision.actions} == {SYNTH_GPU_A}
    assert SYNTH_GPU_B not in {action.pool for action in decision.actions}


def test_second_gpu_pool_is_refused_before_its_own_smoke_evidence():
    dag = _dag(pools=synthetic_pools(gpu_b_verified=False))
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    assert all(action.pool != SYNTH_GPU_B for action in decision.actions)


def test_second_gpu_pool_is_used_once_it_is_verified():
    pools = synthetic_pools(gpu_b_verified=True)
    dag = _dag(pools=pools)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            pools=pools,
            limits=_limits(configured_pool_caps={SYNTH_GPU_A: 1, SYNTH_GPU_B: 4}),
        ),
        dag=dag,
    )
    assert SYNTH_GPU_B in {action.pool for action in decision.actions}


def test_each_action_is_one_task_on_one_partition():
    dag = _dag()
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    assert decision.actions
    for action in decision.actions:
        assert action.partition_allowlist == (action.partition,)
        assert isinstance(action.task_key, str)
        assert action.submission_key == f"{action.task_key}|{action.attempt_id}"
        assert "nodelist" not in action.to_dict()


def test_a_gpu_task_is_never_placed_on_a_cpu_pool():
    dag = _dag()
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    for action in decision.actions:
        if action.stage == STAGE_SEG:
            assert action.pool != SYNTH_CPU_A
            assert action.gres == "gpu:1"


def test_action_carries_the_approval_id_of_a_retry():
    spec = synthetic_spec()
    dag = _dag(
        spec=spec,
        attempts={
            "sub-001/ses-01/seg": AttemptRecord(
                attempt_id="a02", reason="retry", approval_id="approval-1"
            )
        },
    )
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=(
                ObservedTask(
                    task_key="sub-001/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind="case",
                ),
            ),
        ),
        dag=dag,
    )
    retry_actions = [
        action for action in decision.actions if action.task_key == "sub-001/ses-01/seg"
    ]
    assert retry_actions
    assert retry_actions[0].attempt_id == "a02"
    assert retry_actions[0].approval_id == "approval-1"


# ---------------------------------------------------------------------------
# Work conservation, caps and external occupancy
# ---------------------------------------------------------------------------


def test_work_conservation_fills_the_second_pool_when_the_first_is_full():
    pools = synthetic_pools(gpu_b_verified=True)
    sessions = tuple(
        synthetic_session(subject=f"sub-{index:03d}") for index in range(1, 5)
    )
    dag = _dag(pools=pools, sessions=sessions)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            pools=pools,
            limits=_limits(
                configured_global_cap=8,
                configured_pool_caps={SYNTH_GPU_A: 2, SYNTH_GPU_B: 4},
            ),
        ),
        dag=dag,
    )
    per_pool: dict = {}
    for action in decision.actions:
        per_pool[action.pool] = per_pool.get(action.pool, 0) + 1
    assert per_pool.get(SYNTH_GPU_A) == 2
    assert per_pool.get(SYNTH_GPU_B) == 2


def test_caps_are_never_exceeded():
    dag = _dag()
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag, limits=_limits(configured_pool_caps={SYNTH_GPU_A: 1})
        ),
        dag=dag,
    )
    assert len(decision.submitted_task_keys) <= 1
    assert any(item.reason == "cap_exhausted" for item in decision.blocked)


def test_workload_max_concurrent_bounds_the_number_of_actions():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec, limits=_limits(configured_global_cap=8)),
        dag=dag,
    )
    assert len(decision.actions) <= spec.stage(STAGE_SEG).max_concurrent


def test_external_occupancy_is_counted_globally():
    dag = _dag()
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            limits=_limits(
                configured_global_cap=2,
                external_running=1,
                external_pending=1,
            ),
        ),
        dag=dag,
    )
    assert decision.global_occupancy == 2
    assert decision.actions == ()
    assert any(item.reason == "cap_exhausted" for item in decision.blocked)


def test_external_occupancy_never_assumes_other_users_are_absent():
    dag = _dag()
    free = plan_submissions(
        snapshot=_snapshot(dag=dag, limits=_limits(configured_global_cap=2)), dag=dag
    )
    busy = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            limits=_limits(configured_global_cap=2, external_running=2),
        ),
        dag=dag,
    )
    assert len(free.submitted_task_keys) == 2
    assert busy.actions == ()


def test_external_pool_occupancy_counts_globally_not_per_stage():
    """External load must never be attributed to a stage, only to the global cap."""

    dag = _dag()
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            limits=_limits(
                configured_pool_caps={SYNTH_GPU_A: 4},
                external_pool_running={SYNTH_GPU_A: 1},
                external_pool_pending={SYNTH_GPU_A: 1},
            ),
        ),
        dag=dag,
    )
    # Per-pool occupancy reports this run only ...
    assert decision.pool_occupancy[SYNTH_GPU_A] == 0
    # ... while the global figure includes the external load.
    assert decision.global_occupancy == 2
    # A pool cap of 4 leaves room for both segmentation tasks.
    assert len(decision.submitted_task_keys) == 2


def test_scalar_and_per_pool_external_occupancy_are_mutually_exclusive():
    with pytest.raises(SpecRefused) as excinfo:
        LimitSnapshot(
            configured_global_cap=8,
            external_running=1,
            external_pool_running={SYNTH_GPU_A: 1},
        )
    assert "config_value_invalid" in _codes(excinfo.value)


def test_from_dict_refuses_both_external_occupancy_representations():
    with pytest.raises(SpecRefused) as excinfo:
        LimitSnapshot.from_dict(
            {
                "configured_global_cap": 8,
                "external_pending": 2,
                "external_pool_pending": {SYNTH_GPU_A: 2},
            }
        )
    assert "config_value_invalid" in _codes(excinfo.value)


def test_zero_valued_external_occupancy_representations_may_coexist():
    limits = LimitSnapshot.from_dict(
        {
            "configured_global_cap": 8,
            "external_running": 0,
            "external_pending": 0,
            "external_pool_running": {SYNTH_GPU_A: 0},
            "external_pool_pending": {},
        }
    )
    assert limits.external_pool_running == {SYNTH_GPU_A: 0}


def test_running_tasks_occupy_slots():
    dag = _dag()
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            limits=_limits(configured_pool_caps={SYNTH_GPU_A: 1}),
            tasks=(
                ObservedTask(
                    task_key="other/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="running",
                    pool=SYNTH_GPU_A,
                ),
            ),
        ),
        dag=dag,
    )
    assert decision.actions == ()
    assert any(item.reason == "cap_exhausted" for item in decision.blocked)


def test_completed_and_failed_tasks_free_their_slots():
    dag = _dag()
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            limits=_limits(configured_pool_caps={SYNTH_GPU_A: 1}),
            tasks=(
                ObservedTask(
                    task_key="other/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="completed",
                    pool=SYNTH_GPU_A,
                ),
                ObservedTask(
                    task_key="another/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind="case",
                ),
            ),
        ),
        dag=dag,
    )
    assert decision.actions


# ---------------------------------------------------------------------------
# Downstream gating on the DECLARED upstream attempt
# ---------------------------------------------------------------------------


def test_surf_waits_for_the_upstream_stage():
    dag = _dag()
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    assert all(action.stage == STAGE_SEG for action in decision.actions)
    assert all(item.reason == "waiting_upstream" for item in decision.blocked)


def test_surf_is_refused_until_the_manifest_is_verified():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=_seg_observed(spec, verified=False),
        ),
        dag=dag,
    )
    assert all(action.stage == STAGE_SEG for action in decision.actions)
    assert any(item.reason == "manifest_unverified" for item in decision.blocked)


def test_surf_is_submitted_once_the_declared_manifest_is_verified():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec, tasks=_seg_observed(spec)), dag=dag
    )
    surf_actions = [action for action in decision.actions if action.stage == STAGE_SURF]
    assert surf_actions
    for action in surf_actions:
        assert action.manifest_gate.endswith("/seg/logs/manifest.json")
        assert action.upstream_attempt_id == "a01"


def test_surf_is_blocked_when_the_declared_upstream_attempt_failed():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=_seg_observed(spec, status="failed", verified=False),
        ),
        dag=dag,
    )
    assert any(item.reason == "upstream_failed" for item in decision.blocked)


def test_a_seg_retry_unblocks_surf_after_verified_completion():
    """A newer approved attempt is the declared upstream, so old failures do not block."""

    spec = synthetic_spec()
    retry = AttemptRecord(attempt_id="a02", reason="retry", approval_id="approval-1")
    dag = _dag(
        spec=spec,
        attempts={
            "sub-001/ses-01/seg": retry,
            "sub-001/ses-01/surf": retry,
        },
    )
    tasks = (
        # The old attempt failed -- it must NOT block the new declared attempt.
        ObservedTask(
            task_key="sub-001/ses-01/seg",
            attempt_id="a01",
            stage=STAGE_SEG,
            status="failed",
            pool=SYNTH_GPU_A,
            error_kind="case",
        ),
        # The new declared attempt completed with a verified manifest.
        ObservedTask(
            task_key="sub-001/ses-01/seg",
            attempt_id="a02",
            stage=STAGE_SEG,
            status="completed",
            pool=SYNTH_GPU_A,
            manifest_verified=True,
        ),
    )
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec, tasks=tasks), dag=dag
    )
    surf_actions = [
        action
        for action in decision.actions
        if action.stage == STAGE_SURF and action.task_key == "sub-001/ses-01/surf"
    ]
    assert surf_actions
    assert surf_actions[0].upstream_attempt_id == "a02"


def test_a_failed_history_of_an_unrelated_attempt_never_blocks_permanently():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    tasks = _seg_observed(spec, status="completed", verified=True) + (
        ObservedTask(
            task_key="sub-001/ses-01/seg",
            attempt_id="a00",
            stage=STAGE_SEG,
            status="failed",
            pool=SYNTH_GPU_A,
            error_kind="case",
        ),
    )
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec, tasks=tasks), dag=dag
    )
    assert any(action.stage == STAGE_SURF for action in decision.actions)


# ---------------------------------------------------------------------------
# Failures, retries and pauses
# ---------------------------------------------------------------------------


def test_a_failed_task_is_never_resubmitted_automatically():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=(
                ObservedTask(
                    task_key="sub-001/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind="case",
                ),
            ),
        ),
        dag=dag,
    )
    assert "sub-001/ses-01/seg" not in set(decision.submitted_task_keys)
    assert any(
        item.task_key == "sub-001/ses-01/seg" and item.reason == "failed_no_auto_retry"
        for item in decision.blocked
    )


def test_a_case_failure_leaves_unrelated_tasks_running():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=(
                ObservedTask(
                    task_key="sub-001/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind="case",
                ),
            ),
        ),
        dag=dag,
    )
    assert decision.paused is False
    assert "sub-002/ses-01/seg" in set(decision.submitted_task_keys)


def test_reusing_a_failed_attempt_id_is_blocked():
    spec = synthetic_spec()
    dag = _dag(
        spec=spec,
        attempts={
            "sub-001/ses-01/seg": AttemptRecord(
                attempt_id="a01", reason="retry", approval_id="approval-1"
            )
        },
    )
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=(
                ObservedTask(
                    task_key="sub-001/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind="case",
                ),
            ),
        ),
        dag=dag,
    )
    assert "sub-001/ses-01/seg" not in set(decision.submitted_task_keys)
    assert any(item.reason == "attempt_duplicate" for item in decision.blocked)


@pytest.mark.parametrize("error_kind", ["systemic_image", "systemic_identity"])
def test_a_systemic_error_pauses_every_submission(error_kind: str):
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            tasks=(
                ObservedTask(
                    task_key="sub-001/ses-01/seg",
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="failed",
                    pool=SYNTH_GPU_A,
                    error_kind=error_kind,
                ),
            ),
        ),
        dag=dag,
    )
    assert decision.paused is True
    assert decision.actions == ()
    assert any(item.reason == "systemic_pause" for item in decision.blocked)


def test_unknown_task_status_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        ObservedTask(task_key="x", attempt_id="a01", stage=STAGE_SEG, status="exploded")
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_unknown_error_kind_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        ObservedTask(
            task_key="x", attempt_id="a01", stage=STAGE_SEG, status="failed",
            error_kind="weird",
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Two-phase records
# ---------------------------------------------------------------------------


def _state_with(records):
    spec = synthetic_spec()
    state = new_state(spec_hash=spec.spec_hash, config_hash=spec.config_hash)
    from neuconn_app.utils.fastsurfer_state import SchedulerState

    return SchedulerState(
        schema_version=state.schema_version,
        spec_hash=state.spec_hash,
        config_hash=state.config_hash,
        last_sequence=0,
        last_snapshot_hash="",
        submissions=tuple(records),
    )


def _record(task_key, attempt_id, phase):
    return SubmissionRecord(
        submission_key=f"{task_key}|{attempt_id}",
        task_key=task_key,
        attempt_id=attempt_id,
        stage=STAGE_SEG,
        pool=SYNTH_GPU_A,
        partition=SYNTH_GPU_A,
        action_key="k",
        sequence=1,
        phase=phase,
    )


@pytest.mark.parametrize(
    "phase,reason",
    [
        ("planned", "submission_unconfirmed"),
        ("uncertain", "submission_unconfirmed"),
        ("submitted", "already_submitted"),
        ("voided", "submission_voided"),
    ],
)
def test_an_existing_submission_record_blocks_replanning(phase: str, reason: str):
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    state = _state_with([_record("sub-001/ses-01/seg", "a01", phase)])
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec), dag=dag, state=state
    )
    assert "sub-001/ses-01/seg" not in set(decision.submitted_task_keys)
    assert any(
        item.task_key == "sub-001/ses-01/seg" and item.reason == reason
        for item in decision.blocked
    )


def test_an_uncertain_record_keeps_blocking_until_reconciled():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    state = _state_with([_record("sub-001/ses-01/seg", "a01", "planned")])
    uncertain = reconcile_unconfirmed(
        state=state,
        submission_key="sub-001/ses-01/seg|a01",
        evidence=ReconcileEvidence(kind="unknown"),
        expected_state_hash=state.state_hash,
    )
    decision = plan_submissions(
        snapshot=_snapshot(dag=dag, spec=spec), dag=dag, state=uncertain.state
    )
    assert "sub-001/ses-01/seg" not in set(decision.submitted_task_keys)


# ---------------------------------------------------------------------------
# Binding, staleness and payload validation
# ---------------------------------------------------------------------------


def test_a_dag_from_another_spec_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    foreign = SchedulerSnapshot(
        sequence=1,
        spec_hash="0" * 64,
        config_hash=spec.config_hash,
        pools=synthetic_pools(),
        limits=_limits(),
    )
    with pytest.raises(SpecRefused) as excinfo:
        plan_submissions(snapshot=foreign, dag=dag)
    assert "dag_spec_mismatch" in _codes(excinfo.value)


def test_a_dag_from_another_configuration_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    foreign = SchedulerSnapshot(
        sequence=1,
        spec_hash=dag.spec_hash,
        config_hash="0" * 64,
        pools=synthetic_pools(),
        limits=_limits(),
    )
    with pytest.raises(SpecRefused) as excinfo:
        plan_submissions(snapshot=foreign, dag=dag)
    assert "dag_spec_mismatch" in _codes(excinfo.value)


def test_a_stale_snapshot_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    state = _state_with([])
    from neuconn_app.utils.fastsurfer_state import SchedulerState

    stale_state = SchedulerState(
        schema_version=state.schema_version,
        spec_hash=state.spec_hash,
        config_hash=state.config_hash,
        last_sequence=5,
        last_snapshot_hash="f" * 64,
    )
    with pytest.raises(SpecRefused) as excinfo:
        plan_submissions(
            snapshot=_snapshot(dag=dag, spec=spec, sequence=3), dag=dag, state=stale_state
        )
    assert "stale_snapshot" in _codes(excinfo.value)


def test_a_state_from_another_spec_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    from neuconn_app.utils.fastsurfer_state import SchedulerState

    state = SchedulerState(
        schema_version=2,
        spec_hash="0" * 64,
        config_hash=spec.config_hash,
        last_sequence=0,
        last_snapshot_hash="",
    )
    with pytest.raises(SpecRefused) as excinfo:
        plan_submissions(snapshot=_snapshot(dag=dag, spec=spec), dag=dag, state=state)
    assert "stale_state" in _codes(excinfo.value)


def test_a_state_from_another_configuration_is_refused():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    from neuconn_app.utils.fastsurfer_state import SchedulerState

    state = SchedulerState(
        schema_version=2,
        spec_hash=spec.spec_hash,
        config_hash="0" * 64,
        last_sequence=0,
        last_snapshot_hash="",
    )
    with pytest.raises(SpecRefused) as excinfo:
        plan_submissions(snapshot=_snapshot(dag=dag, spec=spec), dag=dag, state=state)
    assert "stale_state" in _codes(excinfo.value)


def test_replaying_the_same_snapshot_plans_no_duplicate_submission():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    snapshot = _snapshot(dag=dag, spec=spec)
    first = plan_submissions(snapshot=snapshot, dag=dag)
    state = _state_with(
        [
            _record(action.task_key, action.attempt_id, "submitted")
            for action in first.actions
        ]
    )
    second = plan_submissions(snapshot=snapshot, dag=dag, state=state)
    assert second.actions == ()


def test_snapshot_round_trips_and_hashes_deterministically():
    snapshot = _snapshot(limits=_limits())
    rebuilt = SchedulerSnapshot.from_dict(snapshot.to_dict())
    assert rebuilt.snapshot_hash == snapshot.snapshot_hash


def test_an_invalid_snapshot_payload_is_wrapped_in_spec_refused():
    with pytest.raises(SpecRefused) as excinfo:
        SchedulerSnapshot.from_dict({"sequence": "not-a-number"})
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_an_invalid_limit_payload_is_wrapped_in_spec_refused():
    with pytest.raises(SpecRefused) as excinfo:
        LimitSnapshot.from_dict({"configured_global_cap": "many"})
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_a_negative_snapshot_sequence_is_refused():
    with pytest.raises(SpecRefused) as excinfo:
        SchedulerSnapshot(sequence=-1, spec_hash="s", config_hash="c")
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_an_action_may_not_widen_its_partition_allowlist():
    with pytest.raises(SpecRefused) as excinfo:
        sch.SubmissionAction(
            action_key="k",
            task_key="t",
            attempt_id="a01",
            approval_id="",
            stage=STAGE_SEG,
            device_class="gpu",
            device="cuda",
            pool=SYNTH_GPU_A,
            partition=SYNTH_GPU_A,
            partition_allowlist=(SYNTH_GPU_A, SYNTH_GPU_B),
            gres="gpu:1",
            expected_gpu_models=(),
            submission_key="t|a01",
        )
    assert "snapshot_invalid" in _codes(excinfo.value)


# ---------------------------------------------------------------------------
# Rendering from an action
# ---------------------------------------------------------------------------


def test_render_action_script_uses_exactly_the_action_partition():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(snapshot=_snapshot(dag=dag, spec=spec), dag=dag)
    action = decision.actions[0]
    task = dag.task(action.task_key)
    script = render_action_script(spec=spec, action=action, task=task)
    assert f"#SBATCH --partition={action.partition}" in script
    assert f"#SBATCH --gres={action.gres}" in script


def test_render_action_script_refuses_a_mismatched_task():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(snapshot=_snapshot(dag=dag, spec=spec), dag=dag)
    action = decision.actions[0]
    other = dag.tasks[-1]
    with pytest.raises(SpecRefused) as excinfo:
        render_action_script(spec=spec, action=action, task=other)
    assert "snapshot_invalid" in _codes(excinfo.value)


def test_decision_serialises_for_inspection():
    dag = _dag()
    decision = plan_submissions(snapshot=_snapshot(dag=dag), dag=dag)
    payload = decision.to_dict()
    assert payload["actions"]
    assert payload["pool_caps"]
    assert payload["global_cap"] == 8


# ---------------------------------------------------------------------------
# Stage cap versus global cap
# ---------------------------------------------------------------------------


def test_the_stage_cap_uses_that_stage_occupancy_only():
    """A stage at its own cap is blocked even when the global cap has room."""

    spec = synthetic_spec()
    dag = _dag(spec=spec)
    seg_keys = [task.task_key for task in dag.by_stage(STAGE_SEG)]
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            limits=_limits(
                configured_global_cap=8,
                configured_pool_caps={SYNTH_GPU_A: 1},
            ),
            tasks=(
                ObservedTask(
                    task_key=seg_keys[0],
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="running",
                    pool=SYNTH_GPU_A,
                ),
            ),
        ),
        dag=dag,
    )
    assert decision.actions == ()
    assert any(item.reason == "cap_exhausted" for item in decision.blocked)


def test_a_stage_at_its_cap_does_not_block_the_other_stage():
    """Segmentation at its cap must not consume the surface stage's CPU slots."""

    spec = synthetic_spec()
    dag = _dag(spec=spec)
    seg_keys = [task.task_key for task in dag.by_stage(STAGE_SEG)]
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            limits=_limits(
                configured_global_cap=8,
                configured_pool_caps={SYNTH_GPU_A: 1, SYNTH_CPU_A: 4},
            ),
            tasks=(
                # Segmentation is at its own pool cap ...
                ObservedTask(
                    task_key=seg_keys[0],
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="running",
                    pool=SYNTH_GPU_A,
                ),
                # ... and both upstream manifests are verified, so surface is ready.
                ObservedTask(
                    task_key=seg_keys[0],
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="completed",
                    pool=SYNTH_GPU_A,
                    manifest_verified=True,
                ),
                ObservedTask(
                    task_key=seg_keys[1],
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="completed",
                    pool=SYNTH_GPU_A,
                    manifest_verified=True,
                ),
            ),
        ),
        dag=dag,
    )
    surf_actions = [action for action in decision.actions if action.stage == STAGE_SURF]
    assert len(surf_actions) == 2
    assert all(action.pool == SYNTH_CPU_A for action in surf_actions)


def test_high_external_occupancy_blocks_the_global_cap_without_exempting_stages():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            limits=_limits(configured_global_cap=4, external_running=4),
        ),
        dag=dag,
    )
    assert decision.global_occupancy == 4
    assert decision.actions == ()
    seg_blocked = [item for item in decision.blocked if item.stage == STAGE_SEG]
    assert seg_blocked
    assert all(item.reason == "cap_exhausted" for item in seg_blocked)


def test_a_stage_cap_never_goes_negative():
    spec = synthetic_spec()
    dag = _dag(spec=spec)
    seg_keys = [task.task_key for task in dag.by_stage(STAGE_SEG)]
    decision = plan_submissions(
        snapshot=_snapshot(
            dag=dag,
            spec=spec,
            limits=_limits(
                configured_global_cap=8,
                configured_pool_caps={SYNTH_GPU_A: 1},
            ),
            tasks=tuple(
                ObservedTask(
                    task_key=key,
                    attempt_id="a01",
                    stage=STAGE_SEG,
                    status="running",
                    pool=SYNTH_GPU_A,
                )
                for key in seg_keys
            ),
        ),
        dag=dag,
    )
    assert decision.actions == ()
