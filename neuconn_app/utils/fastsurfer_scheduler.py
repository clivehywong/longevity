"""Adaptive, pure submission controller for the FastSurfer backend.

Stage 1 backend, module 3 of 4.  A **pure function over scheduler snapshots**:
no SSH, no subprocess, no clock, no filesystem, no SLURM call.  The caller
supplies the facts (pools, limits, observed task states, external occupancy) and
this module decides what may be submitted next.

Design rules
------------

* **One action, one task, one partition.**  A :class:`SubmissionAction` never
  spans several tasks or several partitions, so pool accounting is exact and a
  DAG task can never smuggle a wider allowlist past the caps.  There is no job
  array and no SLURM dependency: sessions never serialise.
* **Caps are the minimum of every known limit.**  The effective cap of a pool is
  ``min(workload max_concurrent, configured pool cap, verified QOS cap, verified
  account cap, verified group cap)``.
* **External occupancy counts.**  ``external_running`` / ``external_pending``
  and their per-pool counterparts ``external_pool_running`` /
  ``external_pool_pending`` are alternative representations of the same
  external load (global scalars **or** per-pool mappings, never both with
  non-zero values); they are added to this run's own occupancy, and the
  controller never assumes other users' jobs do not exist.
* **Adaptive fan-out.**  Pools are tried in configured priority order and the
  controller spills into the next verified pool as soon as one is full, so work
  conservation holds and every exclusion is recorded with a reason.
* **Downstream gating uses the DAG's declared attempt.**  A surface task is
  allowed only when the *declared* upstream attempt is completed **and** its
  manifest is verified.  A failed history of an unrelated, older attempt never
  permanently blocks a newer approved attempt.
* **No automatic retry.**  A failed task is never resubmitted; a retry is a new
  attempt record with a new attempt id and an explicit approval id.
* **Two-phase awareness.**  A task that already has a submission record in any
  phase (``planned`` / ``submitted`` / ``uncertain`` / ``voided``) is never
  planned again: there is no path that permits a duplicate ``sbatch``.
* **Systemic errors pause everything.**  An image or identity error that is not
  case specific pauses all new submissions; a case-specific failure only marks
  its own task failed and leaves unrelated tasks running.

Nothing here knows a real cluster, account, partition, user or path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from .fastsurfer_spec import (
    STAGE_ORDER,
    PoolCapability,
    Refusal,
    SpecRefused,
    boundary,
    hash_payload,
)
from .fastsurfer_slurm import StageDag, StageTask, render_stage_script

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an import cycle
    from .fastsurfer_state import SchedulerState
    from .fastsurfer_spec import FastSurferSpec

__all__ = [
    "TASK_STATUSES",
    "ACTIVE_STATUSES",
    "TERMINAL_STATUSES",
    "ERROR_KINDS",
    "SYSTEMIC_ERROR_KINDS",
    "BLOCKED_REASONS",
    "SUBMISSION_PHASES",
    "LimitSnapshot",
    "ObservedTask",
    "SchedulerSnapshot",
    "SubmissionAction",
    "BlockedTask",
    "SchedulerDecision",
    "effective_caps",
    "plan_submissions",
    "render_action_script",
]

TASK_STATUSES: Tuple[str, ...] = (
    "pending",
    "running",
    "completed",
    "failed",
    "cancelled",
    "unknown",
)
ACTIVE_STATUSES: Tuple[str, ...] = ("pending", "running")
TERMINAL_STATUSES: Tuple[str, ...] = ("completed", "failed", "cancelled")

ERROR_KINDS: Tuple[str, ...] = (
    "none",
    "case",
    "systemic_image",
    "systemic_identity",
)
SYSTEMIC_ERROR_KINDS: Tuple[str, ...] = ("systemic_image", "systemic_identity")

BLOCKED_REASONS: Tuple[str, ...] = (
    "systemic_pause",
    "cap_exhausted",
    "waiting_upstream",
    "upstream_failed",
    "manifest_unverified",
    "failed_no_auto_retry",
    "attempt_duplicate",
    "already_submitted",
    "already_completed",
    "submission_unconfirmed",
    "submission_voided",
    "pool_ineligible",
)

#: Two-phase submission phases.  ``planned`` exists before ``sbatch`` returns a
#: job id; ``uncertain`` is the reconcile outcome when no evidence exists.
SUBMISSION_PHASES: Tuple[str, ...] = ("planned", "submitted", "uncertain", "voided")


def _refuse(code: str, message: str, **details: Any) -> SpecRefused:
    return SpecRefused((Refusal(code=code, message=message, details=details),))


def _optional_int(value: Any, *, label: str) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise _refuse(
            "snapshot_invalid", f"{label} must be an integer or null.", label=label,
            value=str(value),
        ) from exc


def _int(value: Any, *, label: str, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise _refuse(
            "snapshot_invalid", f"{label} must be an integer.", label=label, value=str(value)
        ) from exc


def _int_mapping(value: Any, *, label: str) -> Dict[str, int]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _refuse("snapshot_invalid", f"{label} must be a mapping.", label=label)
    result: Dict[str, int] = {}
    for key, item in value.items():
        result[str(key)] = _int(item, label=f"{label}.{key}")
    return result


def _any_nonzero(values: Any) -> bool:
    """True when any occupancy value is non-zero (malformed counts as supplied)."""

    for value in values:
        try:
            if int(value) != 0:
                return True
        except (TypeError, ValueError):
            return True
    return False


# ---------------------------------------------------------------------------
# Snapshot inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LimitSnapshot:
    """Verified scheduler / QOS / account / group limits plus external load.

    ``None`` means "not verified"; an unverified limit never contributes to the
    minimum and is never treated as unlimited.

    External load has two **alternative** representations: the global scalars
    ``external_running`` / ``external_pending`` or the per-pool mappings
    ``external_pool_running`` / ``external_pool_pending``.  Supplying non-zero
    values in both would double-count the same jobs, so a snapshot that does
    so is refused with ``config_value_invalid``.
    """

    configured_global_cap: Optional[int] = None
    configured_pool_caps: Mapping[str, int] = field(default_factory=dict)
    qos_max_running: Optional[int] = None
    account_max_running: Optional[int] = None
    group_max_running: Optional[int] = None
    external_running: int = 0
    external_pending: int = 0
    external_pool_running: Mapping[str, int] = field(default_factory=dict)
    external_pool_pending: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "configured_pool_caps", dict(self.configured_pool_caps))
        object.__setattr__(
            self, "external_pool_running", dict(self.external_pool_running)
        )
        object.__setattr__(
            self, "external_pool_pending", dict(self.external_pool_pending)
        )
        scalar_used = _any_nonzero(
            (self.external_running, self.external_pending)
        )
        pool_used = _any_nonzero(
            tuple(self.external_pool_running.values())
            + tuple(self.external_pool_pending.values())
        )
        if scalar_used and pool_used:
            raise _refuse(
                "config_value_invalid",
                "external occupancy is represented either by external_running / "
                "external_pending or by external_pool_running / external_pool_pending, "
                "not both with non-zero values; supplying both would double-count the "
                "same jobs.",
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "configured_global_cap": self.configured_global_cap,
            "configured_pool_caps": dict(sorted(self.configured_pool_caps.items())),
            "qos_max_running": self.qos_max_running,
            "account_max_running": self.account_max_running,
            "group_max_running": self.group_max_running,
            "external_running": self.external_running,
            "external_pending": self.external_pending,
            "external_pool_running": dict(sorted(self.external_pool_running.items())),
            "external_pool_pending": dict(sorted(self.external_pool_pending.items())),
        }

    @classmethod
    @boundary("snapshot_invalid", "LimitSnapshot.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "LimitSnapshot":
        if not isinstance(payload, Mapping):
            raise _refuse("snapshot_invalid", "limits must be a mapping.")
        return cls(
            configured_global_cap=_optional_int(
                payload.get("configured_global_cap"), label="configured_global_cap"
            ),
            configured_pool_caps=_int_mapping(
                payload.get("configured_pool_caps"), label="configured_pool_caps"
            ),
            qos_max_running=_optional_int(
                payload.get("qos_max_running"), label="qos_max_running"
            ),
            account_max_running=_optional_int(
                payload.get("account_max_running"), label="account_max_running"
            ),
            group_max_running=_optional_int(
                payload.get("group_max_running"), label="group_max_running"
            ),
            external_running=_int(
                payload.get("external_running"), label="external_running"
            ),
            external_pending=_int(
                payload.get("external_pending"), label="external_pending"
            ),
            external_pool_running=_int_mapping(
                payload.get("external_pool_running"), label="external_pool_running"
            ),
            external_pool_pending=_int_mapping(
                payload.get("external_pool_pending"), label="external_pool_pending"
            ),
        )


@dataclass(frozen=True)
class ObservedTask:
    """One task attempt as observed in a scheduler snapshot."""

    task_key: str
    attempt_id: str
    stage: str
    status: str
    pool: str = ""
    error_kind: str = "none"
    manifest_verified: bool = False
    job_id: str = ""

    def __post_init__(self) -> None:
        if self.status not in TASK_STATUSES:
            raise _refuse(
                "snapshot_invalid",
                f"unknown task status {self.status!r}; expected one of "
                f"{list(TASK_STATUSES)}.",
                status=str(self.status),
            )
        if self.error_kind not in ERROR_KINDS:
            raise _refuse(
                "snapshot_invalid",
                f"unknown error kind {self.error_kind!r}; expected one of "
                f"{list(ERROR_KINDS)}.",
                error_kind=str(self.error_kind),
            )

    @property
    def submission_key(self) -> str:
        return f"{self.task_key}|{self.attempt_id}"

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_key": self.task_key,
            "attempt_id": self.attempt_id,
            "stage": self.stage,
            "status": self.status,
            "pool": self.pool,
            "error_kind": self.error_kind,
            "manifest_verified": self.manifest_verified,
            "job_id": self.job_id,
        }

    @classmethod
    @boundary("snapshot_invalid", "ObservedTask.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "ObservedTask":
        if not isinstance(payload, Mapping):
            raise _refuse("snapshot_invalid", "an observed task must be a mapping.")
        return cls(
            task_key=str(payload.get("task_key", "")),
            attempt_id=str(payload.get("attempt_id", "")),
            stage=str(payload.get("stage", "")),
            status=str(payload.get("status", "unknown")),
            pool=str(payload.get("pool", "")),
            error_kind=str(payload.get("error_kind", "none")),
            manifest_verified=bool(payload.get("manifest_verified", False)),
            job_id=str(payload.get("job_id", "")),
        )


@dataclass(frozen=True)
class SchedulerSnapshot:
    """One immutable observation of the scheduler and of the task states."""

    sequence: int
    spec_hash: str
    config_hash: str
    pools: Tuple[PoolCapability, ...] = ()
    limits: LimitSnapshot = field(default_factory=LimitSnapshot)
    tasks: Tuple[ObservedTask, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pools", tuple(self.pools))
        object.__setattr__(self, "tasks", tuple(self.tasks))
        if int(self.sequence) < 0:
            raise _refuse(
                "snapshot_invalid",
                f"snapshot sequence must not be negative; got {self.sequence}.",
                sequence=str(self.sequence),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sequence": self.sequence,
            "spec_hash": self.spec_hash,
            "config_hash": self.config_hash,
            "pools": [pool.to_dict() for pool in self.pools],
            "limits": self.limits.to_dict(),
            "tasks": [task.to_dict() for task in self.tasks],
        }

    @classmethod
    @boundary("snapshot_invalid", "SchedulerSnapshot.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "SchedulerSnapshot":
        if not isinstance(payload, Mapping):
            raise _refuse("snapshot_invalid", "a snapshot must be a mapping.")
        try:
            pools = tuple(
                PoolCapability.from_dict(item) for item in payload.get("pools", ()) or ()
            )
        except SpecRefused:
            raise
        except (TypeError, ValueError) as exc:
            raise _refuse("snapshot_invalid", f"pool payloads are not usable: {exc}.") from exc
        try:
            tasks = tuple(
                ObservedTask.from_dict(item) for item in payload.get("tasks", ()) or ()
            )
        except SpecRefused:
            raise
        except (TypeError, ValueError) as exc:
            raise _refuse("snapshot_invalid", f"task payloads are not usable: {exc}.") from exc
        return cls(
            sequence=_int(payload.get("sequence"), label="sequence"),
            spec_hash=str(payload.get("spec_hash", "")),
            config_hash=str(payload.get("config_hash", "")),
            pools=pools,
            limits=LimitSnapshot.from_dict(payload.get("limits", {}) or {}),
            tasks=tasks,
        )

    @property
    def snapshot_hash(self) -> str:
        return hash_payload(self.to_dict())

    def pool(self, partition: str) -> Optional[PoolCapability]:
        for pool in self.pools:
            if pool.partition == partition:
                return pool
        return None


# ---------------------------------------------------------------------------
# Decision outputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubmissionAction:
    """One submission: one task on one partition."""

    action_key: str
    task_key: str
    attempt_id: str
    approval_id: str
    stage: str
    device_class: str
    device: str
    pool: str
    partition: str
    partition_allowlist: Tuple[str, ...]
    gres: str
    expected_gpu_models: Tuple[str, ...]
    submission_key: str
    upstream_task_key: str = ""
    upstream_attempt_id: str = ""
    manifest_gate: str = ""
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "partition_allowlist", tuple(self.partition_allowlist))
        object.__setattr__(self, "expected_gpu_models", tuple(self.expected_gpu_models))
        if self.partition_allowlist != (self.partition,):
            raise _refuse(
                "snapshot_invalid",
                "an action carries exactly one partition; a DAG task may never widen "
                "the allowlist past pool accounting.",
                partition=self.partition,
                allowlist=list(self.partition_allowlist),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_key": self.action_key,
            "task_key": self.task_key,
            "attempt_id": self.attempt_id,
            "approval_id": self.approval_id,
            "stage": self.stage,
            "device_class": self.device_class,
            "device": self.device,
            "pool": self.pool,
            "partition": self.partition,
            "partition_allowlist": list(self.partition_allowlist),
            "gres": self.gres,
            "expected_gpu_models": list(self.expected_gpu_models),
            "submission_key": self.submission_key,
            "upstream_task_key": self.upstream_task_key,
            "upstream_attempt_id": self.upstream_attempt_id,
            "manifest_gate": self.manifest_gate,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class BlockedTask:
    """A task that was not submitted, with an explicit reason."""

    task_key: str
    attempt_id: str
    stage: str
    reason: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.reason not in BLOCKED_REASONS:
            raise _refuse(
                "snapshot_invalid",
                f"unknown blocked reason {self.reason!r}; expected one of "
                f"{list(BLOCKED_REASONS)}.",
                reason=str(self.reason),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_key": self.task_key,
            "attempt_id": self.attempt_id,
            "stage": self.stage,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class SchedulerDecision:
    """The ordered submission plan for one snapshot."""

    sequence: int
    spec_hash: str
    config_hash: str
    snapshot_hash: str
    actions: Tuple[SubmissionAction, ...] = ()
    blocked: Tuple[BlockedTask, ...] = ()
    pool_caps: Mapping[str, int] = field(default_factory=dict)
    pool_occupancy: Mapping[str, int] = field(default_factory=dict)
    global_cap: int = 0
    global_occupancy: int = 0
    paused: bool = False
    pause_reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "actions", tuple(self.actions))
        object.__setattr__(self, "blocked", tuple(self.blocked))
        object.__setattr__(self, "pool_caps", dict(self.pool_caps))
        object.__setattr__(self, "pool_occupancy", dict(self.pool_occupancy))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sequence": self.sequence,
            "spec_hash": self.spec_hash,
            "config_hash": self.config_hash,
            "snapshot_hash": self.snapshot_hash,
            "actions": [action.to_dict() for action in self.actions],
            "blocked": [item.to_dict() for item in self.blocked],
            "pool_caps": dict(sorted(self.pool_caps.items())),
            "pool_occupancy": dict(sorted(self.pool_occupancy.items())),
            "global_cap": self.global_cap,
            "global_occupancy": self.global_occupancy,
            "paused": self.paused,
            "pause_reason": self.pause_reason,
        }

    @property
    def submitted_task_keys(self) -> Tuple[str, ...]:
        return tuple(action.task_key for action in self.actions)


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


@boundary("snapshot_invalid", "effective_caps")
def effective_caps(
    snapshot: SchedulerSnapshot, *, workload_max_concurrent: Optional[int] = None
) -> Tuple[Dict[str, int], int]:
    """Return ``(pool_caps, global_cap)``.

    The global cap is the minimum of the configured cap and of every *verified*
    QOS / account / group limit.  A pool cap is that global cap further bounded
    by the configured pool cap and by the stage workload's ``max_concurrent``.
    """

    limits = snapshot.limits
    candidates: List[int] = []
    for label, value in (
        ("configured_global_cap", limits.configured_global_cap),
        ("qos_max_running", limits.qos_max_running),
        ("account_max_running", limits.account_max_running),
        ("group_max_running", limits.group_max_running),
    ):
        if value is None:
            continue
        number = int(value)
        if number <= 0:
            raise _refuse(
                "snapshot_invalid",
                f"{label} must be greater than zero; got {number}.",
                limit=label,
                value=number,
            )
        candidates.append(number)

    if not candidates:
        raise _refuse(
            "config_key_missing",
            "no cap is configured or verified: supply at least one of "
            "configured_global_cap, qos_max_running, account_max_running or "
            "group_max_running.",
        )

    global_cap = min(candidates)
    if workload_max_concurrent is not None:
        if int(workload_max_concurrent) <= 0:
            raise _refuse(
                "snapshot_invalid",
                "workload max_concurrent must be greater than zero.",
                value=int(workload_max_concurrent),
            )
        global_cap = min(global_cap, int(workload_max_concurrent))

    pool_caps: Dict[str, int] = {}
    for pool in snapshot.pools:
        cap = global_cap
        configured = limits.configured_pool_caps.get(pool.partition)
        if configured is not None:
            number = int(configured)
            if number <= 0:
                raise _refuse(
                    "snapshot_invalid",
                    f"the configured cap for pool {pool.partition!r} must be greater "
                    f"than zero; got {number}.",
                    partition=pool.partition,
                    value=number,
                )
            cap = min(cap, number)
        pool_caps[pool.partition] = cap

    return pool_caps, global_cap


# ---------------------------------------------------------------------------
# The controller
# ---------------------------------------------------------------------------


def _blocked(task: StageTask, reason: str, detail: str = "") -> BlockedTask:
    return BlockedTask(
        task_key=task.task_key,
        attempt_id=task.attempt.attempt_id,
        stage=task.stage,
        reason=reason,
        detail=detail,
    )


@dataclass(frozen=True)
class _TaskOutcome:
    """The controller's verdict for one task: an action, or a blocked reason."""

    action: Optional[SubmissionAction] = None
    blocked: Optional[BlockedTask] = None
    partition: str = ""


def _check_recorded_phase(task: StageTask, record: Any) -> BlockedTask:
    """Map an existing two-phase submission record to a blocked reason.

    A record blocks **only its own task**; every other task keeps being planned.
    An absent-from-``squeue`` job is not evidence of absence: the snapshot must
    also include finished jobs from ``sacct``, otherwise the record stays
    ``uncertain``.
    """

    phase = getattr(record, "phase", "submitted")
    if phase == "voided":
        return _blocked(
            task,
            "submission_voided",
            "the submission was voided; a new attempt with an explicit approval id "
            "is required. Only this task is blocked.",
        )
    if phase in ("planned", "uncertain"):
        return _blocked(
            task,
            "submission_unconfirmed",
            "a submission record exists without a confirmed job id. Reconcile it with "
            "external evidence -- include finished jobs from sacct, not only squeue -- "
            "before anything else may be submitted for this task. Only this task is "
            "blocked.",
        )
    return _blocked(
        task,
        "already_submitted",
        "this attempt was submitted. Include finished jobs from sacct in the snapshot "
        "so an absent squeue entry is not mistaken for absence. Only this task is "
        "blocked.",
    )


def _check_observed_attempt(
    task: StageTask, observations: Tuple[ObservedTask, ...]
) -> Optional[BlockedTask]:
    """Map an already-observed attempt to a blocked reason, or ``None``."""

    statuses = {observed.status for observed in observations}
    if "completed" in statuses:
        return _blocked(task, "already_completed", "the task already completed.")
    if statuses & {"failed", "cancelled"}:
        reason = (
            "attempt_duplicate"
            if task.attempt.reason == "retry"
            else "failed_no_auto_retry"
        )
        return _blocked(
            task,
            reason,
            "this attempt already failed; a retry needs a new attempt record with a new "
            "attempt id and an explicit approval id.",
        )
    return _blocked(
        task,
        "already_submitted",
        "this task and attempt are already known to the scheduler.",
    )


def _check_declared_upstream(
    task: StageTask, snapshot: SchedulerSnapshot
) -> Optional[BlockedTask]:
    """Gate a downstream task on its **declared** upstream attempt."""

    dependency = task.dependency
    assert dependency is not None
    declared = tuple(
        observed
        for observed in snapshot.tasks
        if observed.task_key == dependency.upstream_task_key
        and observed.attempt_id == dependency.upstream_attempt_id
    )
    if not declared:
        return _blocked(
            task,
            "waiting_upstream",
            "the declared upstream attempt has not been observed yet.",
        )
    statuses = {observed.status for observed in declared}
    if statuses & {"failed", "cancelled"}:
        return _blocked(
            task,
            "upstream_failed",
            "the declared upstream attempt failed; there is no automatic retry and no "
            "downstream submission.",
        )
    if "completed" not in statuses:
        return _blocked(
            task, "waiting_upstream", "the declared upstream attempt has not completed."
        )
    if not any(observed.manifest_verified for observed in declared):
        return _blocked(
            task,
            "manifest_unverified",
            "the upstream manifest has not been verified; a downstream stage may never "
            "start on an sbatch exit status alone.",
        )
    return None


def _decide_task(
    *,
    task: StageTask,
    snapshot: SchedulerSnapshot,
    dag: StageDag,
    state: Optional["SchedulerState"],
    paused: bool,
    pause_reason: str,
    stage_pool_caps: Mapping[str, int],
    global_cap: int,
    occupancy: _Occupancy,
    planned_pool_stage: Mapping[Tuple[str, str], int],
    planned_global: int,
) -> _TaskOutcome:
    """Decide one task: an action, or an explicit blocked reason."""

    attempt_id = task.attempt.attempt_id

    if state is not None:
        record = state.submission(task.submission_key)
        if record is not None:
            return _TaskOutcome(blocked=_check_recorded_phase(task, record))

    observations = tuple(
        observed
        for observed in snapshot.tasks
        if observed.task_key == task.task_key and observed.attempt_id == attempt_id
    )
    if observations:
        return _TaskOutcome(blocked=_check_observed_attempt(task, observations))

    if paused:
        return _TaskOutcome(blocked=_blocked(task, "systemic_pause", pause_reason))

    if task.dependency is not None:
        upstream_block = _check_declared_upstream(task, snapshot)
        if upstream_block is not None:
            return _TaskOutcome(blocked=upstream_block)

    candidates = [
        partition
        for partition in dag.partitions_by_stage.get(task.stage, ())
        if _pool_ok(snapshot, partition, task.device_class)
    ]
    if not candidates:
        return _TaskOutcome(
            blocked=_blocked(
                task,
                "pool_ineligible",
                "no pool in the stage allowlist is verified and eligible in this "
                "snapshot.",
            )
        )

    # The stage cap compares with **that stage's** occupancy in the pool; the
    # global cap compares with the **total** occupancy, external load included.
    # Both terms are floored at zero so a negative remainder can never widen a
    # cap.
    total_used = occupancy.total + planned_global
    global_remaining = max(0, global_cap - total_used)
    remaining = {
        partition: max(
            0,
            min(
                stage_pool_caps.get(partition, 0)
                - occupancy.stage_used(partition, task.stage)
                - int(planned_pool_stage.get((partition, task.stage), 0)),
                global_remaining,
            ),
        )
        for partition in candidates
    }
    chosen = next(
        (partition for partition in candidates if remaining[partition] > 0), None
    )
    if chosen is None:
        return _TaskOutcome(
            blocked=_blocked(
                task,
                "cap_exhausted",
                "the stage cap and the global cap leave no room for this task.",
            )
        )

    pool = snapshot.pool(chosen)
    assert pool is not None  # guaranteed by _pool_ok
    action_key = hash_payload(
        {
            "spec_hash": snapshot.spec_hash,
            "task_key": task.task_key,
            "attempt_id": attempt_id,
            "partition": chosen,
        }
    )[:32]
    return _TaskOutcome(
        partition=chosen,
        action=SubmissionAction(
            action_key=action_key,
            task_key=task.task_key,
            attempt_id=attempt_id,
            approval_id=task.attempt.approval_id,
            stage=task.stage,
            device_class=task.device_class,
            device=task.device,
            pool=chosen,
            partition=chosen,
            partition_allowlist=(chosen,),
            gres=pool.gres,
            expected_gpu_models=pool.gpu_models,
            submission_key=task.submission_key,
            upstream_task_key=(
                task.dependency.upstream_task_key if task.dependency else ""
            ),
            upstream_attempt_id=(
                task.dependency.upstream_attempt_id if task.dependency else ""
            ),
            manifest_gate=(
                task.dependency.upstream_manifest_path if task.dependency else ""
            ),
            reason=(
                f"stage {task.stage!r} on partition {chosen!r}; the scheduler places the "
                "job across every eligible node of that partition."
            ),
        ),
    )


@dataclass(frozen=True)
class _Occupancy:
    """Occupancy facts used by the cap arithmetic.

    ``pool_stage`` counts **this run's** active tasks per pool and stage.  It is
    deliberately run-only: external load is never attributed to a stage.

    ``total`` is the global figure and **does** include external load, so the
    controller never assumes other users' jobs do not exist.
    """

    pool_stage: Mapping[Tuple[str, str], int]
    pool_total: Mapping[str, int]
    total: int

    def stage_used(self, partition: str, stage: str) -> int:
        return int(self.pool_stage.get((partition, stage), 0))


def _occupancy(snapshot: SchedulerSnapshot) -> _Occupancy:
    """Compute per-pool-per-stage and global occupancy."""

    limits = snapshot.limits
    pool_stage: Dict[Tuple[str, str], int] = {}
    pool_total: Dict[str, int] = {pool.partition: 0 for pool in snapshot.pools}
    run_active = 0
    for observed in snapshot.tasks:
        if not observed.active:
            continue
        run_active += 1
        if observed.pool in pool_total:
            pool_total[observed.pool] += 1
            key = (observed.pool, observed.stage)
            pool_stage[key] = pool_stage.get(key, 0) + 1

    # External load is supplied in exactly one of the two alternative
    # representations (scalar or per-pool), enforced by LimitSnapshot.
    external_total = (
        int(limits.external_running)
        + int(limits.external_pending)
        + sum(int(value) for value in limits.external_pool_running.values())
        + sum(int(value) for value in limits.external_pool_pending.values())
    )
    return _Occupancy(
        pool_stage=pool_stage,
        pool_total=pool_total,
        total=run_active + external_total,
    )


def _assert_binding(
    *, snapshot: SchedulerSnapshot, dag: StageDag, state: Optional["SchedulerState"]
) -> None:
    """Refuse a snapshot that does not belong to this DAG or to this state."""

    if snapshot.spec_hash != dag.spec_hash:
        raise _refuse(
            "dag_spec_mismatch",
            "the snapshot and the DAG belong to different specs.",
            snapshot_spec_hash=snapshot.spec_hash,
            dag_spec_hash=dag.spec_hash,
        )
    if snapshot.config_hash != dag.config_hash:
        raise _refuse(
            "dag_spec_mismatch",
            "the snapshot and the DAG were built from different configurations.",
            snapshot_config_hash=snapshot.config_hash,
            dag_config_hash=dag.config_hash,
        )
    if state is None:
        return
    if snapshot.sequence < state.last_sequence or (
        snapshot.sequence == state.last_sequence
        and state.last_snapshot_hash
        and snapshot.snapshot_hash != state.last_snapshot_hash
    ):
        raise _refuse(
            "stale_snapshot",
            f"snapshot sequence {snapshot.sequence} is not newer than the applied "
            f"sequence {state.last_sequence}.",
            snapshot_sequence=snapshot.sequence,
            applied_sequence=state.last_sequence,
        )
    if state.spec_hash and state.spec_hash != snapshot.spec_hash:
        raise _refuse(
            "stale_state",
            "the persisted state belongs to a different spec.",
            state_spec_hash=state.spec_hash,
            snapshot_spec_hash=snapshot.spec_hash,
        )
    if state.config_hash and state.config_hash != snapshot.config_hash:
        raise _refuse(
            "stale_state",
            "the persisted state was created with a different configuration; the "
            "configuration is immutable for the lifetime of a run.",
            state_config_hash=state.config_hash,
            snapshot_config_hash=snapshot.config_hash,
        )


@boundary("snapshot_invalid", "plan_submissions")
def plan_submissions(
    *,
    snapshot: SchedulerSnapshot,
    dag: StageDag,
    state: Optional["SchedulerState"] = None,
) -> SchedulerDecision:
    """Decide which DAG tasks may be submitted next.

    Args:
        snapshot: The immutable scheduler observation.
        dag: The stage DAG built by
            :func:`utils.fastsurfer_slurm.build_stage_dag`.
        state: An optional persisted
            :class:`utils.fastsurfer_state.SchedulerState`.

    Returns:
        A :class:`SchedulerDecision` with ordered actions and explicit blocked
        reasons.

    Raises:
        SpecRefused: on a DAG / snapshot mismatch, a stale snapshot or state, a
            spec or configuration mismatch, or an illegal implicit retry.
    """

    _assert_binding(snapshot=snapshot, dag=dag, state=state)

    occupancy = _occupancy(snapshot)
    pool_caps, global_cap = effective_caps(snapshot)

    systemic = [
        observed
        for observed in snapshot.tasks
        if observed.error_kind in SYSTEMIC_ERROR_KINDS
    ]
    paused = bool(systemic)
    pause_reason = ""
    if paused:
        kinds = sorted({observed.error_kind for observed in systemic})
        pause_reason = (
            "a systemic error was observed ("
            + ", ".join(kinds)
            + "); every new submission is paused until it is resolved."
        )

    blocked: List[BlockedTask] = []
    actions: List[SubmissionAction] = []
    planned_pool_stage: Dict[Tuple[str, str], int] = {}
    planned_global = 0

    for stage in STAGE_ORDER:
        stage_tasks = sorted(
            (task for task in dag.tasks if task.stage == stage),
            key=lambda item: item.task_key,
        )
        if not stage_tasks:
            continue
        stage_pool_caps, _stage_global_cap = effective_caps(
            snapshot, workload_max_concurrent=stage_tasks[0].max_concurrent
        )
        for task in stage_tasks:
            outcome = _decide_task(
                task=task,
                snapshot=snapshot,
                dag=dag,
                state=state,
                paused=paused,
                pause_reason=pause_reason,
                stage_pool_caps=stage_pool_caps,
                global_cap=global_cap,
                occupancy=occupancy,
                planned_pool_stage=planned_pool_stage,
                planned_global=planned_global,
            )
            if outcome.blocked is not None:
                blocked.append(outcome.blocked)
                continue
            assert outcome.action is not None
            key = (outcome.partition, task.stage)
            planned_pool_stage[key] = planned_pool_stage.get(key, 0) + 1
            planned_global += 1
            actions.append(outcome.action)

    return SchedulerDecision(
        sequence=snapshot.sequence,
        spec_hash=snapshot.spec_hash,
        config_hash=snapshot.config_hash,
        snapshot_hash=snapshot.snapshot_hash,
        actions=tuple(actions),
        blocked=tuple(blocked),
        pool_caps=pool_caps,
        pool_occupancy=dict(occupancy.pool_total),
        global_cap=global_cap,
        global_occupancy=occupancy.total,
        paused=paused,
        pause_reason=pause_reason,
    )


def _pool_ok(snapshot: SchedulerSnapshot, partition: str, device_class: str) -> bool:
    pool = snapshot.pool(partition)
    if pool is None:
        return False
    return not pool.eligible(device_class=device_class)


def render_action_script(
    *, spec: "FastSurferSpec", action: SubmissionAction, task: StageTask
) -> str:
    """Render the script for one action, using exactly its partition allowlist."""

    if action.partition_allowlist != (action.partition,):
        raise _refuse(
            "snapshot_invalid",
            "an action must carry exactly one partition.",
            partition=action.partition,
            allowlist=list(action.partition_allowlist),
        )
    if action.task_key != task.task_key or action.attempt_id != task.attempt.attempt_id:
        raise _refuse(
            "snapshot_invalid",
            "the action and the task describe different attempts.",
            action_task_key=action.task_key,
            task_key=task.task_key,
        )
    return render_stage_script(
        spec=spec,
        task=task,
        partition=action.partition,
        pool=action.pool,
        gres=action.gres,
        expected_gpu_models=action.expected_gpu_models,
    )
