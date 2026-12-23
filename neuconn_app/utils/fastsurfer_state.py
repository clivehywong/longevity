"""Atomic, replay-safe scheduler state for the FastSurfer backend.

Stage 1 backend, module 4 of 4.  The state methods are **pure**: they transform
immutable state objects into new immutable state objects.  Persistence is
optional and lives in :func:`save_state` / :func:`load_state`.

Two-phase submission
--------------------
A submission is never a single step:

1. :func:`begin_submission` (or :func:`apply_decision`, which calls it for every
   action) records a **planned** record -- unique ``task_key`` + attempt, no job
   id.  This happens *before* ``sbatch``.
2. :func:`mark_submitted` records the **submitted** phase, and only accepts a
   non-empty, safe job-id token.
3. :func:`reconcile_unconfirmed` resolves a record that never reached step 2.  It
   requires **external evidence**: ``found`` marks it submitted with the job id,
   ``proven_absent`` plus an explicit operator approval marks it ``voided``, and
   ``unknown`` leaves it ``uncertain``, which blocks.

No path deletes a planned record and no path permits a duplicate ``sbatch``: a
task that has a record in any phase is never planned again.

CAS protocol
------------
Every transition names the state hash it expects to replace
(``expected_state_hash``).  A mismatch refuses with ``stale_state`` and nothing
is produced.

:func:`save_state` implements the same compare-and-swap on disk:

* it takes an exclusive advisory lock on ``<path>.lock``;
* **inside that lock** it re-reads the file and recomputes its state hash;
* the write is refused unless that hash equals ``expected_state_hash`` (an
  absent file requires ``expected_state_hash=""``, the documented create case);
* the new document is written to a temporary file in the same directory and
  atomically replaced into place.

Idempotency and replay
----------------------
Re-applying a decision that names a submission key already recorded with the
same payload is a no-op; the same key with a *different* payload is refused as
``duplicate_submission``.  Re-applying the same snapshot (same sequence **and**
same content hash) returns the state unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .fastsurfer_scheduler import (
    SUBMISSION_PHASES,
    ObservedTask,
    SchedulerDecision,
    SchedulerSnapshot,
    SubmissionAction,
)
from .fastsurfer_spec import Refusal, SpecRefused, boundary, hash_payload
from .paths import atomic_write_json, file_lock, read_json

__all__ = [
    "STATE_SCHEMA_VERSION",
    "RECONCILE_KINDS",
    "JOB_ID_RE",
    "SubmissionRecord",
    "TaskRecord",
    "ReconcileEvidence",
    "SchedulerState",
    "TransitionResult",
    "new_state",
    "begin_submission",
    "apply_decision",
    "mark_submitted",
    "reconcile_unconfirmed",
    "load_state",
    "save_state",
]

#: Schema version of the persisted state document.
STATE_SCHEMA_VERSION = 2

#: External evidence kinds accepted by :func:`reconcile_unconfirmed`.
RECONCILE_KINDS: Tuple[str, ...] = ("found", "proven_absent", "unknown")

#: A SLURM job id token: non-empty, no whitespace, no shell metacharacter.
JOB_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


def _refuse(code: str, message: str, **details: Any) -> SpecRefused:
    return SpecRefused((Refusal(code=code, message=message, details=details),))


def _require_job_id(value: Any) -> str:
    """Return *value* when it is a non-empty, safe SLURM job-id token."""

    if not isinstance(value, str) or not value.strip() or not JOB_ID_RE.match(value):
        raise _refuse(
            "job_id_invalid",
            f"job id {value!r} must be a non-empty string matching {JOB_ID_RE.pattern}.",
            job_id=str(value),
        )
    return value


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubmissionRecord:
    """One submission attempt at a task, with its two-phase status."""

    submission_key: str
    task_key: str
    attempt_id: str
    stage: str
    pool: str
    partition: str
    action_key: str
    sequence: int
    phase: str = "planned"
    job_id: str = ""
    approval_id: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        if self.phase not in SUBMISSION_PHASES:
            raise _refuse(
                "submission_phase_invalid",
                f"unknown submission phase {self.phase!r}; expected one of "
                f"{list(SUBMISSION_PHASES)}.",
                phase=str(self.phase),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "submission_key": self.submission_key,
            "task_key": self.task_key,
            "attempt_id": self.attempt_id,
            "stage": self.stage,
            "pool": self.pool,
            "partition": self.partition,
            "action_key": self.action_key,
            "sequence": self.sequence,
            "phase": self.phase,
            "job_id": self.job_id,
            "approval_id": self.approval_id,
            "note": self.note,
        }

    @classmethod
    @boundary("state_invalid", "SubmissionRecord.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "SubmissionRecord":
        try:
            return cls(
                submission_key=str(payload.get("submission_key", "")),
                task_key=str(payload.get("task_key", "")),
                attempt_id=str(payload.get("attempt_id", "")),
                stage=str(payload.get("stage", "")),
                pool=str(payload.get("pool", "")),
                partition=str(payload.get("partition", "")),
                action_key=str(payload.get("action_key", "")),
                sequence=int(payload.get("sequence", 0) or 0),
                phase=str(payload.get("phase", "planned")),
                job_id=str(payload.get("job_id", "")),
                approval_id=str(payload.get("approval_id", "")),
                note=str(payload.get("note", "")),
            )
        except SpecRefused:
            raise
        except (TypeError, ValueError) as exc:
            raise _refuse(
                "state_invalid", f"a submission record is not usable: {exc}."
            ) from exc

    def matches(self, other: "SubmissionRecord") -> bool:
        """True when two records describe the same planned submission."""

        return (
            self.submission_key == other.submission_key
            and self.task_key == other.task_key
            and self.attempt_id == other.attempt_id
            and self.stage == other.stage
            and self.pool == other.pool
            and self.partition == other.partition
            and self.action_key == other.action_key
        )


@dataclass(frozen=True)
class TaskRecord:
    """The last observed state of one task attempt."""

    task_key: str
    attempt_id: str
    stage: str
    status: str
    pool: str = ""
    error_kind: str = "none"
    manifest_verified: bool = False
    job_id: str = ""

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
    @boundary("state_invalid", "TaskRecord.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "TaskRecord":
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

    @classmethod
    def from_observed(cls, observed: ObservedTask) -> "TaskRecord":
        return cls(
            task_key=observed.task_key,
            attempt_id=observed.attempt_id,
            stage=observed.stage,
            status=observed.status,
            pool=observed.pool,
            error_kind=observed.error_kind,
            manifest_verified=observed.manifest_verified,
            job_id=observed.job_id,
        )


@dataclass(frozen=True)
class ReconcileEvidence:
    """External evidence about a submission that never returned a job id."""

    kind: str
    job_id: str = ""
    approval_id: str = ""

    def __post_init__(self) -> None:
        if self.kind not in RECONCILE_KINDS:
            raise _refuse(
                "reconcile_evidence_invalid",
                f"unknown reconcile evidence kind {self.kind!r}; expected one of "
                f"{list(RECONCILE_KINDS)}.",
                kind=str(self.kind),
            )

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "job_id": self.job_id, "approval_id": self.approval_id}


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SchedulerState:
    """An immutable scheduler state document."""

    schema_version: int
    spec_hash: str
    config_hash: str
    last_sequence: int
    last_snapshot_hash: str
    submissions: Tuple[SubmissionRecord, ...] = ()
    tasks: Tuple[TaskRecord, ...] = ()
    paused: bool = False
    pause_reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "submissions", tuple(self.submissions))
        object.__setattr__(self, "tasks", tuple(self.tasks))

    # -- hashing ----------------------------------------------------------
    def hash_payload(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "spec_hash": self.spec_hash,
            "config_hash": self.config_hash,
            "last_sequence": self.last_sequence,
            "last_snapshot_hash": self.last_snapshot_hash,
            "submissions": [
                record.to_dict()
                for record in sorted(
                    self.submissions, key=lambda item: item.submission_key
                )
            ],
            "tasks": [
                record.to_dict()
                for record in sorted(
                    self.tasks, key=lambda item: (item.task_key, item.attempt_id)
                )
            ],
            "paused": self.paused,
            "pause_reason": self.pause_reason,
        }

    @property
    def state_hash(self) -> str:
        return hash_payload(self.hash_payload())

    def to_dict(self) -> Dict[str, Any]:
        payload = self.hash_payload()
        payload["state_hash"] = self.state_hash
        return payload

    @classmethod
    @boundary("state_invalid", "SchedulerState.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "SchedulerState":
        if not isinstance(payload, Mapping):
            raise _refuse("state_invalid", "a state document must be a mapping.")
        version = payload.get("schema_version")
        if version != STATE_SCHEMA_VERSION:
            raise _refuse(
                "state_schema_unsupported",
                f"state schema version {version!r} is not supported; expected "
                f"{STATE_SCHEMA_VERSION}.",
                schema_version=str(version),
            )
        try:
            state = cls(
                schema_version=STATE_SCHEMA_VERSION,
                spec_hash=str(payload.get("spec_hash", "")),
                config_hash=str(payload.get("config_hash", "")),
                last_sequence=int(payload.get("last_sequence", 0) or 0),
                last_snapshot_hash=str(payload.get("last_snapshot_hash", "")),
                submissions=tuple(
                    SubmissionRecord.from_dict(item)
                    for item in payload.get("submissions", ()) or ()
                ),
                tasks=tuple(
                    TaskRecord.from_dict(item) for item in payload.get("tasks", ()) or ()
                ),
                paused=bool(payload.get("paused", False)),
                pause_reason=str(payload.get("pause_reason", "")),
            )
        except SpecRefused:
            raise
        except (TypeError, ValueError) as exc:
            raise _refuse("state_invalid", f"the state document is not usable: {exc}.") from exc

        recorded = str(payload.get("state_hash", "") or "")
        if recorded and recorded != state.state_hash:
            raise _refuse(
                "state_hash_mismatch",
                "the recorded state hash does not match the recomputed one; the "
                "document was modified.",
                recorded=recorded,
                recomputed=state.state_hash,
            )
        return state

    # -- lookups ----------------------------------------------------------
    def submission_keys(self) -> Tuple[str, ...]:
        return tuple(record.submission_key for record in self.submissions)

    def submission(self, submission_key: str) -> Optional[SubmissionRecord]:
        for record in self.submissions:
            if record.submission_key == submission_key:
                return record
        return None

    def with_submission(self, record: SubmissionRecord) -> "SchedulerState":
        others = tuple(
            item for item in self.submissions if item.submission_key != record.submission_key
        )
        return SchedulerState(
            schema_version=self.schema_version,
            spec_hash=self.spec_hash,
            config_hash=self.config_hash,
            last_sequence=self.last_sequence,
            last_snapshot_hash=self.last_snapshot_hash,
            submissions=tuple(
                sorted(others + (record,), key=lambda item: item.submission_key)
            ),
            tasks=self.tasks,
            paused=self.paused,
            pause_reason=self.pause_reason,
        )


@dataclass(frozen=True)
class TransitionResult:
    """The outcome of one state transition."""

    state: SchedulerState
    changed: bool
    added_submissions: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state.to_dict(),
            "changed": self.changed,
            "added_submissions": list(self.added_submissions),
            "notes": list(self.notes),
        }


@boundary("state_invalid", "new_state")
def new_state(*, spec_hash: str, config_hash: str) -> SchedulerState:
    """Return an empty state for a run."""

    if not isinstance(spec_hash, str) or not spec_hash.strip():
        raise _refuse(
            "state_invalid", "a state document requires a non-empty spec hash string."
        )
    if not str(config_hash).strip():
        raise _refuse("state_invalid", "a state document requires a config hash.")
    return SchedulerState(
        schema_version=STATE_SCHEMA_VERSION,
        spec_hash=spec_hash,
        config_hash=str(config_hash),
        last_sequence=0,
        last_snapshot_hash="",
    )


def _assert_expected(state: SchedulerState, expected_state_hash: str) -> None:
    if expected_state_hash != state.state_hash:
        raise _refuse(
            "stale_state",
            "the state changed after it was read; nothing was applied.",
            expected=expected_state_hash,
            actual=state.state_hash,
        )


@boundary("state_invalid", "begin_submission")
def begin_submission(
    *,
    state: SchedulerState,
    action: SubmissionAction,
    sequence: int,
    expected_state_hash: str,
) -> TransitionResult:
    """Record a **planned** submission for one action.

    Idempotent: a submission key already recorded with the same payload is a
    no-op; the same key with a different payload is refused.
    """

    _assert_expected(state, expected_state_hash)

    record = SubmissionRecord(
        submission_key=action.submission_key,
        task_key=action.task_key,
        attempt_id=action.attempt_id,
        stage=action.stage,
        pool=action.pool,
        partition=action.partition,
        action_key=action.action_key,
        sequence=int(sequence),
        phase="planned",
        approval_id=action.approval_id,
    )
    known = state.submission(action.submission_key)
    if known is not None:
        if not known.matches(record):
            raise _refuse(
                "duplicate_submission",
                f"submission {action.submission_key!r} is already recorded with a "
                "different payload; a submission is never silently replaced.",
                submission_key=action.submission_key,
                recorded=known.to_dict(),
                proposed=record.to_dict(),
            )
        return TransitionResult(
            state=state,
            changed=False,
            notes=("the submission was already recorded; nothing was added.",),
        )

    return TransitionResult(
        state=state.with_submission(record),
        changed=True,
        added_submissions=(action.submission_key,),
        notes=("a planned submission was recorded; sbatch has not been confirmed.",),
    )


@boundary("state_invalid", "apply_decision")
def apply_decision(
    *,
    state: SchedulerState,
    decision: SchedulerDecision,
    snapshot: SchedulerSnapshot,
    expected_state_hash: str,
) -> TransitionResult:
    """Record every action of *decision* as **planned**.

    Raises:
        SpecRefused: on a stale state, a stale snapshot, a spec / configuration
            mismatch or a duplicate submission with a different payload.
    """

    _assert_expected(state, expected_state_hash)

    if decision.spec_hash != state.spec_hash:
        raise _refuse(
            "stale_state",
            "the decision belongs to a different spec; a run never mixes specs.",
            state_spec_hash=state.spec_hash,
            decision_spec_hash=decision.spec_hash,
        )
    if decision.config_hash != state.config_hash:
        raise _refuse(
            "stale_state",
            "the decision was computed with a different configuration; the "
            "configuration is immutable for the lifetime of a run.",
            state_config_hash=state.config_hash,
            decision_config_hash=decision.config_hash,
        )
    if snapshot.spec_hash != state.spec_hash or snapshot.config_hash != state.config_hash:
        raise _refuse(
            "stale_state",
            "the snapshot does not belong to this run's spec and configuration.",
            state_spec_hash=state.spec_hash,
            snapshot_spec_hash=snapshot.spec_hash,
            state_config_hash=state.config_hash,
            snapshot_config_hash=snapshot.config_hash,
        )

    if state.last_snapshot_hash:
        if (
            snapshot.sequence == state.last_sequence
            and snapshot.snapshot_hash == state.last_snapshot_hash
        ):
            return TransitionResult(
                state=state,
                changed=False,
                notes=(
                    "exact replay of the last applied snapshot; nothing was submitted "
                    "again.",
                ),
            )
        if snapshot.sequence <= state.last_sequence:
            raise _refuse(
                "stale_snapshot",
                f"snapshot sequence {snapshot.sequence} is not newer than the applied "
                f"sequence {state.last_sequence}.",
                snapshot_sequence=snapshot.sequence,
                applied_sequence=state.last_sequence,
            )

    current = state
    added: List[str] = []
    for action in decision.actions:
        result = begin_submission(
            state=current,
            action=action,
            sequence=snapshot.sequence,
            expected_state_hash=current.state_hash,
        )
        current = result.state
        added.extend(result.added_submissions)

    task_records: Dict[Tuple[str, str], TaskRecord] = {
        (record.task_key, record.attempt_id): record for record in current.tasks
    }
    for observed in snapshot.tasks:
        task_records[(observed.task_key, observed.attempt_id)] = TaskRecord.from_observed(
            observed
        )

    new = SchedulerState(
        schema_version=STATE_SCHEMA_VERSION,
        spec_hash=current.spec_hash,
        config_hash=current.config_hash,
        last_sequence=snapshot.sequence,
        last_snapshot_hash=snapshot.snapshot_hash,
        submissions=current.submissions,
        tasks=tuple(
            sorted(task_records.values(), key=lambda item: (item.task_key, item.attempt_id))
        ),
        paused=decision.paused,
        pause_reason=decision.pause_reason,
    )

    notes: List[str] = []
    notes.append(
        f"{len(added)} planned submission(s) recorded."
        if added
        else "no new submission was recorded."
    )
    if decision.paused:
        notes.append("the run is paused; no new submission was planned.")

    return TransitionResult(
        state=new,
        changed=True,
        added_submissions=tuple(added),
        notes=tuple(notes),
    )


@boundary("state_invalid", "mark_submitted")
def mark_submitted(
    *,
    state: SchedulerState,
    submission_key: str,
    job_id: str,
    expected_state_hash: str,
) -> TransitionResult:
    """Record the **submitted** phase once ``sbatch`` returned a job id."""

    _assert_expected(state, expected_state_hash)

    record = state.submission(submission_key)
    if record is None:
        raise _refuse(
            "submission_phase_invalid",
            f"no planned submission exists for {submission_key!r}.",
            submission_key=submission_key,
        )
    job_id = _require_job_id(job_id)
    if record.phase == "submitted":
        if record.job_id == str(job_id):
            return TransitionResult(
                state=state, changed=False, notes=("already marked submitted.",)
            )
        raise _refuse(
            "duplicate_submission",
            f"submission {submission_key!r} is already marked submitted with job id "
            f"{record.job_id!r}.",
            submission_key=submission_key,
            recorded_job_id=record.job_id,
            proposed_job_id=str(job_id),
        )
    if record.phase == "voided":
        raise _refuse(
            "submission_phase_invalid",
            f"submission {submission_key!r} was voided and may not be marked "
            "submitted.",
            submission_key=submission_key,
        )

    updated = SubmissionRecord(
        submission_key=record.submission_key,
        task_key=record.task_key,
        attempt_id=record.attempt_id,
        stage=record.stage,
        pool=record.pool,
        partition=record.partition,
        action_key=record.action_key,
        sequence=record.sequence,
        phase="submitted",
        job_id=str(job_id),
        approval_id=record.approval_id,
        note=record.note,
    )
    return TransitionResult(
        state=state.with_submission(updated),
        changed=True,
        notes=("the submission is confirmed.",),
    )


@boundary("state_invalid", "reconcile_unconfirmed")
def reconcile_unconfirmed(
    *,
    state: SchedulerState,
    submission_key: str,
    evidence: ReconcileEvidence,
    expected_state_hash: str,
) -> TransitionResult:
    """Resolve a submission that never reached the submitted phase.

    ``found`` requires a job id; ``proven_absent`` requires an explicit operator
    approval id and marks the record ``voided`` (never an automatic resubmit);
    ``unknown`` leaves the record ``uncertain``, which blocks.
    """

    _assert_expected(state, expected_state_hash)

    record = state.submission(submission_key)
    if record is None:
        raise _refuse(
            "submission_phase_invalid",
            f"no submission record exists for {submission_key!r}.",
            submission_key=submission_key,
        )
    if record.phase not in ("planned", "uncertain"):
        raise _refuse(
            "submission_phase_invalid",
            f"submission {submission_key!r} is {record.phase!r}; only a planned or "
            "uncertain record can be reconciled.",
            submission_key=submission_key,
            phase=record.phase,
        )

    if evidence.kind == "found":
        phase, job_id, note = (
            "submitted",
            _require_job_id(evidence.job_id),
            "reconciled: found",
        )
    elif evidence.kind == "proven_absent":
        if not str(evidence.approval_id).strip():
            raise _refuse(
                "reconcile_approval_missing",
                "a 'proven_absent' reconcile needs an explicit operator approval id; "
                "a voided submission is never resubmitted automatically.",
                submission_key=submission_key,
            )
        phase, job_id, note = "voided", "", "reconciled: proven absent"
    else:
        phase, job_id, note = "uncertain", "", "reconciled: no evidence"

    updated = SubmissionRecord(
        submission_key=record.submission_key,
        task_key=record.task_key,
        attempt_id=record.attempt_id,
        stage=record.stage,
        pool=record.pool,
        partition=record.partition,
        action_key=record.action_key,
        sequence=record.sequence,
        phase=phase,
        job_id=job_id,
        approval_id=record.approval_id or str(evidence.approval_id),
        note=note,
    )
    return TransitionResult(
        state=state.with_submission(updated),
        changed=updated != record,
        notes=(f"the submission is now {phase!r}.",),
    )


# ---------------------------------------------------------------------------
# Persistence (optional)
# ---------------------------------------------------------------------------


@boundary("state_invalid", "load_state")
def load_state(path: Path) -> SchedulerState:
    """Read and verify a state document."""

    payload = read_json(Path(path))
    if payload is None:
        raise _refuse("state_invalid", f"no state document exists at {path}.")
    return SchedulerState.from_dict(payload)


@boundary("state_invalid", "save_state")
def save_state(
    *, path: Path, state: SchedulerState, expected_state_hash: str
) -> str:
    """Compare-and-swap *state* into *path* and return the new state hash.

    The exact protocol:

    1. take an exclusive advisory lock on ``<path>.lock``;
    2. inside the lock, re-read the file and recompute its state hash;
    3. refuse unless that hash equals ``expected_state_hash`` -- an absent file
       requires ``expected_state_hash=""``, the documented create case;
    4. write the new document to a temporary file in the same directory and
       atomically replace it into place.
    """

    target = Path(path)
    lock_path = target.with_name(target.name + ".lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(lock_path):
        payload = read_json(target)
        if payload is None:
            current_hash = ""
        else:
            current_hash = SchedulerState.from_dict(payload).state_hash
        if current_hash != expected_state_hash:
            raise _refuse(
                "stale_state",
                "the persisted state changed since it was read; nothing was written.",
                expected=expected_state_hash,
                actual=current_hash,
                path=str(target),
            )
        atomic_write_json(target, state.to_dict())
    return state.state_hash
