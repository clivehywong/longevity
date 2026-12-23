"""Stage DAG, manifests and SLURM rendering for the FastSurfer backend.

Stage 1 backend, module 2 of 4.  Pure: it renders text and builds data.  It
never connects, never submits, never writes a file and never starts a
subprocess.

Upstream CLI contract (verified)
--------------------------------
Renderer-owned flags come from ``Deep-MI/FastSurfer`` ``run_fastsurfer.sh``
(branch ``dev``) and ``doc/overview/modules/SURFACE.md``:

* ``--sd <subjects_dir>`` and ``--sid <subject_id>``: FastSurfer writes the
  subject directory ``$sd/$sid``;
* ``--t1 <t1_path>``: absolute path, segmentation stage only;
* ``--fs_license <path>``: FreeSurfer license key file;
* ``--seg_only`` / ``--surf_only``: the structural stage flags.  ``--surf_only``
  documents "The segmentation input has to exist already in this case";
* ``--device <device>``: ``auto`` / ``cpu`` / ``cuda`` / ``cuda:1`` / ``mps``.

``--surf`` and ``--seg_input`` are **not** upstream flags; they are rejected
everywhere, including in a configured extra-argument list.

Evidence:
https://github.com/Deep-MI/FastSurfer/blob/dev/run_fastsurfer.sh
https://github.com/Deep-MI/FastSurfer/blob/dev/doc/overview/modules/SURFACE.md

Layout per attempt
------------------
Both stages of one attempt share the **same** ``--sd`` and ``--sid``::

    <output_root>/<version>/<cross_sectional>/<session_hash>/<attempt_id>/
        subjects/                     <- --sd  (shared by seg and surf)
            <sid>/                    <- subject_dir FastSurfer writes
        <stage>/                      <- per-stage task output root (seg / surf)
            logs/                     <- per-stage SBATCH logs and manifest.json

The surface stage therefore reads the segmentation subject in the same root
without violating the overwrite rule, and per-stage logs and manifests live
outside ``subjects/`` (under ``<attempt>/<stage>/logs/``) so no stage ever
overwrites another stage's bookkeeping.  The root is attempt scoped and is
never an existing production root.

Submission shape
----------------
One action is one task on one partition: there is no job array and **no**
SLURM ``afterok`` dependency anywhere, so sessions never serialise.  Downstream
gating happens in the controller (verified upstream manifest) and the rendered
surface script re-checks the upstream manifest as defence in depth; because the
controller never submits a surface task before the upstream manifest is
verified, that check is not an attempt burner.

Manifest verification
---------------------
The rendered script parses the upstream manifest with ``python3`` and compares
exact key/value fields; :func:`verify_manifest_document` applies the same rules
in pure Python.  There is no grep-of-formatted-JSON anywhere.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_spec import (
    ATTEMPT_ID_RE,
    DEVICE_CLASS_GPU,
    DEVICE_FOR_CLASS,
    FORBIDDEN_EXTRA_FLAGS,
    GRES_RE,
    INTENT_PLAN,
    MEMORY_RE,
    PARTITION_RE,
    STAGE_DEVICE_CLASS,
    STAGE_ORDER,
    STAGE_SEG,
    STAGE_STRUCTURAL_FLAG,
    STAGE_SURF,
    CapabilityEvidenceSet,
    FastSurferSpec,
    ImageCapabilityEvidence,
    PoolCapability,
    Refusal,
    SpecRefused,
    T1Input,
    boundary,
    _Collector,
    assert_image_capability,
    assert_within_root,
    parse_slurm_time,
)

__all__ = [
    "MANIFEST_SCHEMA",
    "ATTEMPT_REASONS",
    "INVENTED_FLAGS",
    "NODE_PLACEHOLDER",
    "AttemptRecord",
    "StageDependency",
    "StageTask",
    "StageDag",
    "resolve_attempt_root",
    "resolve_task_output_root",
    "assert_root_available",
    "assert_no_nodelist",
    "assert_no_invented_flags",
    "assert_time_limit",
    "build_stage_manifest",
    "manifest_expected_fields",
    "verify_manifest_document",
    "build_stage_dag",
    "render_stage_script",
]

#: Manifest document schema marker.
MANIFEST_SCHEMA = "fastsurfer-stage-manifest/2"

#: Allowed attempt reasons.
ATTEMPT_REASONS: Tuple[str, ...] = ("initial", "retry")

#: Flag names that do not exist upstream and are rejected everywhere.
INVENTED_FLAGS: Tuple[str, ...] = ("--surf", "--seg_input")

#: Runtime placeholder substituted by the rendered script.
NODE_PLACEHOLDER = "__FS_NODE__"

_NODELIST_RE = re.compile(r"(?:^|\s)(?:--nodelist|--node-list|-w)(?:=|\s)", re.MULTILINE)


# ---------------------------------------------------------------------------
# Attempts
# ---------------------------------------------------------------------------

def _refuse(code: str, message: str, **details: Any) -> SpecRefused:
    """Build a one-refusal :class:`SpecRefused` (the shared refusal helper)."""

    return SpecRefused((Refusal(code=code, message=message, details=details),))


def _validate_attempt_id(value: Any) -> str:
    """Return *value* when it is a safe attempt label.

    A safe label matches ``ATTEMPT_ID_RE`` (so no path separator and no
    whitespace) **and** contains no ``..`` traversal segment.
    """

    if not isinstance(value, str):
        raise _refuse(
            'attempt_id_invalid',
            f'attempt_id must be a string, not {type(value).__name__}.',
            attempt_id=str(value),
        )
    text = value
    if not text.strip() or not ATTEMPT_ID_RE.match(text) or ".." in text:
        raise _refuse(
            'attempt_id_invalid',
            f"attempt_id {value!r} must match {ATTEMPT_ID_RE.pattern} and must not contain a '..' traversal segment.",
            attempt_id=text,
        )
    return text


@dataclass(frozen=True)
class AttemptRecord:
    """One explicit attempt at a task.

    There is no automatic retry: a retry is a new attempt id with an explicit
    approval id.
    """

    attempt_id: str
    reason: str = "initial"
    approval_id: str = ""

    def __post_init__(self) -> None:
        if self.reason not in ATTEMPT_REASONS:
            raise _refuse(
                'spec_field_invalid',
                f'attempt reason must be one of {list(ATTEMPT_REASONS)}; got {self.reason!r}.',
                reason=str(self.reason),
            )
        _validate_attempt_id(self.attempt_id)
        if self.reason == "retry" and not str(self.approval_id).strip():
            raise _refuse(
                'retry_requires_approval',
                'a retry attempt requires an explicit approval id; there is no automatic retry.',
                attempt_id=self.attempt_id,
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "reason": self.reason,
            "approval_id": self.approval_id,
        }

    @classmethod
    @boundary("spec_field_invalid", "AttemptRecord.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "AttemptRecord":
        return cls(
            attempt_id=str(payload.get("attempt_id", "")),
            reason=str(payload.get("reason", "initial")),
            approval_id=str(payload.get("approval_id", "")),
        )


# ---------------------------------------------------------------------------
# Task and dependency records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageDependency:
    """A dependency on a *verified upstream manifest* of a declared attempt."""

    upstream_task_key: str
    upstream_attempt_id: str
    upstream_manifest_path: str
    expected_fields: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "expected_fields", dict(self.expected_fields))
        if not self.expected_fields:
            raise _refuse(
                'manifest_verification_failed',
                'a downstream stage dependency must name the fields it verifies in the upstream manifest; an empty verification set is not a gate.',
                upstream_task_key=self.upstream_task_key,
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "upstream_task_key": self.upstream_task_key,
            "upstream_attempt_id": self.upstream_attempt_id,
            "upstream_manifest_path": self.upstream_manifest_path,
            "expected_fields": dict(sorted(self.expected_fields.items())),
        }


@dataclass(frozen=True)
class StageTask:
    """One schedulable unit: a stage of one session, for one attempt."""

    task_key: str
    subject: str
    session: str
    session_hash: str
    stage: str
    device_class: str
    device: str
    attempt: AttemptRecord
    cpus: int
    memory: str
    time_limit: str
    max_concurrent: int
    t1_remote_path: str
    output_root: str
    subjects_root: str
    subject_dir: str
    sid: str
    stage_dir: str
    manifest_path: str
    log_dir: str
    dependency: Optional[StageDependency] = None
    evidence_hash: str = ""

    @property
    def submission_key(self) -> str:
        """Idempotency key: one submission per (task, attempt)."""

        return f"{self.task_key}|{self.attempt.attempt_id}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_key": self.task_key,
            "subject": self.subject,
            "session": self.session,
            "session_hash": self.session_hash,
            "stage": self.stage,
            "device_class": self.device_class,
            "device": self.device,
            "attempt": self.attempt.to_dict(),
            "cpus": self.cpus,
            "memory": self.memory,
            "time_limit": self.time_limit,
            "max_concurrent": self.max_concurrent,
            "t1_remote_path": self.t1_remote_path,
            "output_root": self.output_root,
            "subjects_root": self.subjects_root,
            "subject_dir": self.subject_dir,
            "sid": self.sid,
            "stage_dir": self.stage_dir,
            "manifest_path": self.manifest_path,
            "log_dir": self.log_dir,
            "dependency": self.dependency.to_dict() if self.dependency else None,
            "evidence_hash": self.evidence_hash,
            "submission_key": self.submission_key,
        }


@dataclass(frozen=True)
class StageDag:
    """The per-session stage DAG plus the pool selection that produced it."""

    spec_hash: str
    batch_hash: str
    config_hash: str
    tasks: Tuple[StageTask, ...]
    partitions_by_stage: Mapping[str, Tuple[str, ...]]
    pool_exclusions: Tuple[Refusal, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "tasks", tuple(self.tasks))
        object.__setattr__(self, "pool_exclusions", tuple(self.pool_exclusions))
        object.__setattr__(self, "partitions_by_stage", dict(self.partitions_by_stage))

    def by_stage(self, stage: str) -> Tuple[StageTask, ...]:
        return tuple(task for task in self.tasks if task.stage == stage)

    def task(self, task_key: str) -> Optional[StageTask]:
        for candidate in self.tasks:
            if candidate.task_key == task_key:
                return candidate
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spec_hash": self.spec_hash,
            "batch_hash": self.batch_hash,
            "config_hash": self.config_hash,
            "tasks": [task.to_dict() for task in self.tasks],
            "partitions_by_stage": {
                stage: list(partitions)
                for stage, partitions in sorted(self.partitions_by_stage.items())
            },
            "pool_exclusions": [item.to_dict() for item in self.pool_exclusions],
        }


# ---------------------------------------------------------------------------
# Path roots
# ---------------------------------------------------------------------------


@boundary("spec_field_invalid", "resolve_attempt_root")
def resolve_attempt_root(spec: FastSurferSpec, session: T1Input, attempt_id: str) -> str:
    """Return the attempt-scoped root for one session.

    ``<output_root>/<version>/<cross_sectional>/<session_hash>/<attempt_id>``.

    ``attempt_id`` is validated with the safe-label pattern **before** any path
    is derived, so a separator or a traversal segment can never reach the
    filesystem.  Because the root is keyed on ``session_hash``, adding another
    session to the batch never moves an existing session's root.
    """

    _validate_attempt_id(attempt_id)
    root = posixpath.join(
        spec.remote.output_root,
        spec.pipeline_version,
        spec.stream,
        session.session_hash,
        str(attempt_id),
    )
    return assert_within_root(spec.remote.output_root, root, label="attempt root")


@boundary("spec_field_invalid", "resolve_task_output_root")
def resolve_task_output_root(
    spec: FastSurferSpec, session: T1Input, attempt_id: str, stage: str
) -> str:
    """Return the **per-task** output root: ``<attempt_root>/<stage>``.

    The attempt root may be shared by both stages of one attempt; the task
    output root may not, so a segmentation artifact root can never collide with
    a surface artifact root.
    """

    attempt_root = resolve_attempt_root(spec, session, attempt_id)
    root = posixpath.join(attempt_root, stage)
    return assert_within_root(attempt_root, root, label="task output root")


def assert_root_available(
    *, existing: Iterable[str], attempt_root: str, task_key: str
) -> None:
    """Refuse to write into a task output root that already exists.

    ``attempt_root`` is the **per-task** output root (see
    :func:`resolve_task_output_root`); the shared attempt root and the shared
    ``subjects_root`` are never guarded, because both stages of one attempt
    legitimately share them.
    """

    known = {posixpath.normpath(str(item)) for item in existing}
    if posixpath.normpath(attempt_root) in known:
        raise _refuse(
            'root_exists_requires_attempt',
            f'task output root {attempt_root!r} already exists; an existing root is never overwritten. Create a new attempt record with a new attempt id.',
            task_key=task_key, output_root=attempt_root,
        )


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def assert_no_nodelist(text: str, *, label: str = "script") -> None:
    """Refuse any text that pins a job to specific nodes."""

    if _NODELIST_RE.search(str(text)):
        raise _refuse(
            'nodelist_forbidden',
            f'{label} pins the job to specific nodes; this backend submits a partition and lets the scheduler place the job across every eligible node of that partition.',
            label=label,
        )


def assert_no_invented_flags(tokens: Sequence[str], *, label: str = "command") -> None:
    """Refuse a command that carries a flag name that does not exist upstream."""

    for token in tokens:
        text = str(token).strip()
        for invented in INVENTED_FLAGS:
            if text == invented or text.startswith(invented + "="):
                raise _refuse(
                    'stage_command_invalid',
                    f'{label} uses {invented!r}, which is not an upstream FastSurfer flag.',
                    label=label, flag=invented,
                )


def assert_time_limit(*, requested: str, pool_limit: str, partition: str) -> None:
    """Refuse a stage wall time above the pool time limit."""

    requested_seconds = parse_slurm_time(requested)
    limit_seconds = parse_slurm_time(pool_limit)
    if requested_seconds > limit_seconds:
        raise _refuse(
            'pool_time_limit_exceeded',
            f'the requested wall time {requested!r} exceeds the {partition!r} pool limit {pool_limit!r}.',
            partition=partition, requested=requested, pool_limit=pool_limit,
        )


# ---------------------------------------------------------------------------
# Manifests
# ---------------------------------------------------------------------------


def build_stage_manifest(
    *,
    spec: FastSurferSpec,
    task: StageTask,
    partition: str,
    pool: str,
    gres: str,
    expected_gpu_models: Sequence[str] = (),
    t1: Optional[T1Input] = None,
) -> Dict[str, Any]:
    """Return the static manifest document for one task on one partition."""

    session_input = t1 or spec.session_for(task.subject, task.session)
    if session_input is None:
        raise _refuse(
            'spec_field_missing',
            f'task {task.task_key!r} has no matching session in the spec, so no manifest can be built.',
            task_key=task.task_key,
        )

    payload: Dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "spec_hash": spec.spec_hash,
        "batch_hash": spec.batch_hash,
        "session_hash": session_input.session_hash,
        "config_hash": spec.config_hash,
        "pipeline_version": spec.pipeline_version,
        "stream": spec.stream,
        "image_reference": spec.image.reference,
        "registry_digest": spec.image.registry_digest,
        "image_sha256": spec.image.image_sha256,
        "sif_sha256": spec.image.sif_sha256,
        "stage": task.stage,
        "device_class": task.device_class,
        "device": task.device,
        "task_key": task.task_key,
        "attempt_id": task.attempt.attempt_id,
        "attempt_reason": task.attempt.reason,
        "attempt_approval_id": task.attempt.approval_id,
        "subject": task.subject,
        "session": task.session,
        "sid": task.sid,
        "subjects_root": task.subjects_root,
        "subject_dir": task.subject_dir,
        "partition": partition,
        "pool": pool,
        "gres": gres,
        "t1_input_path": task.t1_remote_path,
        "t1_input_sha256": session_input.average_sha256,
        "t1_source_hashes": list(session_input.source_hashes),
        "averaging_method": session_input.averaging_method,
        "geometry_approval_id": session_input.geometry_approval_id,
        "identity_approval_id": session_input.identity_approval_id,
        "node": NODE_PLACEHOLDER,
    }
    if task.dependency is not None:
        payload["upstream_manifest"] = task.dependency.upstream_manifest_path
        payload["upstream_task_key"] = task.dependency.upstream_task_key
        payload["upstream_attempt_id"] = task.dependency.upstream_attempt_id
    if task.device_class == DEVICE_CLASS_GPU:
        payload["gpu"] = {
            "expected_models": list(expected_gpu_models),
            "observed_models": [],
            "driver": "",
            "model_match": None,
        }
    return payload


def manifest_expected_fields(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the exact key/value fields a downstream stage verifies.

    Runtime-substituted fields (node, GPU probe, QC) are deliberately excluded:
    they are not known before the run.
    """

    keys = (
        "schema",
        "spec_hash",
        "batch_hash",
        "session_hash",
        "config_hash",
        "image_sha256",
        "sif_sha256",
        "stage",
        "device",
        "device_class",
        "task_key",
        "attempt_id",
        "subject",
        "session",
        "subject_dir",
        "t1_input_sha256",
        "t1_source_hashes",
    )
    return {key: payload[key] for key in keys if key in payload}


def verify_manifest_document(
    document: Mapping[str, Any], expected_fields: Mapping[str, Any]
) -> Tuple[Refusal, ...]:
    """Pure check that *document* carries every expected field exactly.

    This mirrors the ``python3`` reader the rendered script uses.
    """

    refusals: List[Refusal] = []
    for key, value in expected_fields.items():
        if document.get(key) != value:
            refusals.append(
                Refusal(
                    code="manifest_verification_failed",
                    message=(
                        f"upstream manifest field {key!r} is {document.get(key)!r}, "
                        f"expected {value!r}."
                    ),
                    details={
                        "field": key,
                        "expected": value,
                        "found": document.get(key),
                    },
                )
            )
    return tuple(refusals)


# ---------------------------------------------------------------------------
# Stage DAG
# ---------------------------------------------------------------------------


def _eligible_pools(
    *,
    spec: FastSurferSpec,
    pools: Sequence[PoolCapability],
    device_class: str,
    time_limit: str,
    strict_time_limits: bool,
) -> Tuple[Tuple[str, ...], Tuple[Refusal, ...], Tuple[Refusal, ...]]:
    """Return ``(partitions, exclusions, hard_refusals)``.

    Candidates come from the **configured** pool list for the device class, in
    priority order, intersected with the verified pool capabilities.  A pool of
    the other device class is never a candidate: there is no cross-device-family
    fallback.
    """

    by_name = {pool.partition: pool for pool in pools}
    exclusions: List[Refusal] = []
    hard: List[Refusal] = []
    partitions: List[str] = []

    configured = spec.pools.candidates(device_class)
    if not configured:
        hard.append(
            Refusal(
                code="pool_not_configured",
                message=(
                    f"hpc.resources declares no {device_class!r} pool, so stage "
                    f"{device_class!r} has nowhere to run."
                ),
                details={"device_class": device_class},
            )
        )
        return (), (), tuple(hard)

    for name in configured:
        pool = by_name.get(name)
        if pool is None:
            exclusions.append(
                Refusal(
                    code="pool_unverified",
                    message=(
                        f"configured pool {name!r} is absent from the snapshot; an "
                        "unknown pool is never used."
                    ),
                    details={"partition": name},
                )
            )
            continue
        refusals = pool.eligible(device_class=device_class)
        if refusals:
            exclusions.extend(refusals)
            continue
        try:
            assert_time_limit(
                requested=time_limit, pool_limit=pool.time_limit, partition=name
            )
        except SpecRefused as exc:
            if strict_time_limits:
                hard.extend(exc.refusals)
            else:
                exclusions.extend(exc.refusals)
            continue
        partitions.append(name)

    return tuple(partitions), tuple(exclusions), tuple(hard)


def build_stage_dag(
    *,
    spec: FastSurferSpec,
    pools: Sequence[PoolCapability],
    evidence: CapabilityEvidenceSet,
    attempts: Mapping[str, AttemptRecord],
    default_attempt: AttemptRecord,
    intent: str = INTENT_PLAN,
    existing_roots: Iterable[str] = (),
    protected_submission_keys: Iterable[str] = (),
    strict_pool_time_limits: bool = False,
) -> StageDag:
    """Build the per-session stage DAG.

    ``strict_pool_time_limits`` defaults to ``False``: a pool whose time limit is
    below the stage request is excluded with a recorded reason and the batch
    keeps going on the other verified pools.  ``True`` refuses the whole DAG and
    reports the exclusions.

    ``existing_roots`` is the **pre-run** root listing captured before the first
    submission of this batch; it must never be a live listing taken after
    submissions started, because a task's own ``output_root`` legitimately
    exists on every poll after its first submission.  The collision guard also
    skips every task named in ``protected_submission_keys`` -- any task that
    already has a submission record or an observation -- so rebuilding the DAG on
    a later poll never refuses a task that already ran.
    """

    collector = _Collector()

    verified: Dict[str, ImageCapabilityEvidence] = {}
    for stage in STAGE_ORDER:
        device_class = STAGE_DEVICE_CLASS[stage]
        try:
            verified[stage] = assert_image_capability(
                pin=spec.image,
                device=DEVICE_FOR_CLASS[device_class],
                evidence=evidence,
                need_surfaces=stage == STAGE_SURF,
                need_nv=device_class == DEVICE_CLASS_GPU,
                intent=intent,
            )
        except SpecRefused as exc:
            collector.extend(exc.refusals)
    if collector:
        collector.raise_if_any()

    partitions_by_stage: Dict[str, Tuple[str, ...]] = {}
    exclusions: List[Refusal] = []
    for stage in STAGE_ORDER:
        stage_config = spec.stage(stage)
        partitions, stage_exclusions, hard = _eligible_pools(
            spec=spec,
            pools=pools,
            device_class=STAGE_DEVICE_CLASS[stage],
            time_limit=stage_config.time_limit,
            strict_time_limits=strict_pool_time_limits,
        )
        for refusal in hard:
            collector.add(refusal.code, refusal.message, stage=stage, **dict(refusal.details))
        for refusal in stage_exclusions:
            exclusions.append(
                Refusal(
                    code=refusal.code,
                    message=f"stage {stage!r}: {refusal.message}",
                    details={**dict(refusal.details), "stage": stage},
                )
            )
        if not partitions:
            collector.add(
                "pool_no_eligible_nodes",
                (
                    f"no verified {STAGE_DEVICE_CLASS[stage]!r} pool can run stage "
                    f"{stage!r}; there is no cross-device-family fallback and no CPU "
                    "fallback after a failed discovery."
                ),
                stage=stage,
                device_class=STAGE_DEVICE_CLASS[stage],
                exclusions=[item.to_dict() for item in stage_exclusions],
            )
        partitions_by_stage[stage] = partitions
    if collector:
        collector.raise_if_any()

    tasks: List[StageTask] = []
    for session_input in sorted(spec.sessions, key=lambda item: item.key):
        subject_label = session_input.subject_label
        session_label = session_input.session_label
        seg_key = f"{subject_label}/{session_label}/{STAGE_SEG}"
        surf_key = f"{subject_label}/{session_label}/{STAGE_SURF}"
        seg_attempt = attempts.get(seg_key, default_attempt)
        surf_attempt = attempts.get(surf_key, default_attempt)

        seg_root = resolve_task_output_root(
            spec, session_input, seg_attempt.attempt_id, STAGE_SEG
        )
        surf_root = resolve_task_output_root(
            spec, session_input, surf_attempt.attempt_id, STAGE_SURF
        )
        protected = {str(key) for key in protected_submission_keys}
        for root, key, attempt in (
            (seg_root, seg_key, seg_attempt),
            (surf_root, surf_key, surf_attempt),
        ):
            if f"{key}|{attempt.attempt_id}" in protected:
                continue
            try:
                assert_root_available(existing=existing_roots, attempt_root=root, task_key=key)
            except SpecRefused as exc:
                collector.extend(exc.refusals)

        t1_remote = assert_within_root(
            spec.remote.bids_root,
            posixpath.join(spec.remote.bids_root, session_input.average_relative_path),
            label="T1 input",
        )

        def _build(
            *,
            stage: str,
            attempt: AttemptRecord,
            output_root: str,
            subjects_root: str,
            dependency,
        ) -> StageTask:
            config = spec.stage(stage)
            sid = f"{subject_label}_{session_label}"
            subject_dir = assert_within_root(
                subjects_root, posixpath.join(subjects_root, sid), label="subject dir"
            )
            stage_dir = assert_within_root(
                output_root, posixpath.join(output_root, "logs"), label="stage dir"
            )
            return StageTask(
                task_key=(seg_key if stage == STAGE_SEG else surf_key),
                subject=subject_label,
                session=session_label,
                session_hash=session_input.session_hash,
                stage=stage,
                device_class=STAGE_DEVICE_CLASS[stage],
                device=DEVICE_FOR_CLASS[STAGE_DEVICE_CLASS[stage]],
                attempt=attempt,
                cpus=config.cpus,
                memory=config.memory,
                time_limit=config.time_limit,
                max_concurrent=config.max_concurrent,
                t1_remote_path=t1_remote,
                output_root=output_root,
                subjects_root=subjects_root,
                subject_dir=subject_dir,
                sid=sid,
                stage_dir=stage_dir,
                manifest_path=assert_within_root(
                    stage_dir,
                    posixpath.join(stage_dir, "manifest.json"),
                    label="manifest path",
                ),
                log_dir=stage_dir,
                dependency=dependency,
                evidence_hash=verified[stage].evidence_hash,
            )

        seg_attempt_root = resolve_attempt_root(
            spec, session_input, seg_attempt.attempt_id
        )
        seg_subjects_root = assert_within_root(
            seg_attempt_root,
            posixpath.join(seg_attempt_root, "subjects"),
            label="subjects root",
        )
        seg_task = _build(
            stage=STAGE_SEG,
            attempt=seg_attempt,
            output_root=seg_root,
            subjects_root=seg_subjects_root,
            dependency=None,
        )
        seg_manifest_payload = build_stage_manifest(
            spec=spec,
            task=seg_task,
            partition="",
            pool="",
            gres="",
            t1=session_input,
        )
        dependency = StageDependency(
            upstream_task_key=seg_key,
            upstream_attempt_id=seg_attempt.attempt_id,
            upstream_manifest_path=seg_task.manifest_path,
            expected_fields=manifest_expected_fields(seg_manifest_payload),
        )
        # The surface stage reads the **declared upstream** segmentation subject:
        # its ``--sd`` is the upstream task's ``subjects_root``, never a root
        # derived from the surface attempt id.  Its own logs and manifest live
        # under its own ``output_root``.
        surf_task = _build(
            stage=STAGE_SURF,
            attempt=surf_attempt,
            output_root=surf_root,
            subjects_root=seg_task.subjects_root,
            dependency=dependency,
        )
        tasks.append(seg_task)
        tasks.append(surf_task)

    collector.raise_if_any()
    return StageDag(
        spec_hash=spec.spec_hash,
        batch_hash=spec.batch_hash,
        config_hash=spec.config_hash,
        tasks=tuple(tasks),
        partitions_by_stage=partitions_by_stage,
        pool_exclusions=tuple(exclusions),
    )


# ---------------------------------------------------------------------------
# Script rendering
# ---------------------------------------------------------------------------


def _bind_mounts(spec: FastSurferSpec) -> List[str]:
    candidates = [
        spec.remote.bids_root,
        spec.remote.output_root,
        posixpath.dirname(spec.remote.image_path),
        posixpath.dirname(spec.remote.license_path),
    ]
    ordered: List[str] = []
    for candidate in candidates:
        normalised = posixpath.normpath(candidate)
        if normalised and normalised not in ordered:
            ordered.append(normalised)
    return ordered


def _exec_tokens(
    *,
    spec: FastSurferSpec,
    task: StageTask,
    device: str,
) -> List[str]:
    """The exact ``singularity exec`` token list for one task."""

    tokens: List[str] = ["singularity", "exec"]
    if task.device_class == DEVICE_CLASS_GPU:
        tokens.append("--nv")
    for bind in _bind_mounts(spec):
        tokens.extend(["-B", bind])
    tokens.append(spec.remote.image_path)
    tokens.append(spec.entrypoint)
    tokens.extend(["--sd", task.subjects_root])
    tokens.extend(["--sid", task.sid])
    tokens.extend(["--fs_license", spec.remote.license_path])
    if task.stage == STAGE_SEG:
        tokens.extend(["--t1", task.t1_remote_path])
    tokens.append(STAGE_STRUCTURAL_FLAG[task.stage])
    tokens.extend(["--device", device])
    extra_args = spec.stage(task.stage).extra_args
    for token in extra_args:
        text = str(token).strip()
        for forbidden in FORBIDDEN_EXTRA_FLAGS:
            if text == forbidden or text.startswith(forbidden + "="):
                raise _refuse(
                    'stage_command_invalid',
                    f'stage {task.stage!r} extra argument {text!r} uses {forbidden!r}, which the renderer owns (or which does not exist upstream).',
                    stage=task.stage, argument=text,
                )
    tokens.extend(extra_args)
    assert_no_invented_flags(tokens, label="rendered FastSurfer command")
    return tokens


_MANIFEST_WRITER_PY = '''import json
import sys

path, static_raw, node, qc_path = sys.argv[1:5]
try:
    document = json.loads(static_raw)
except Exception as exc:
    print(f"[fastsurfer] ERROR: the static manifest is not valid JSON: {exc}",
          file=sys.stderr)
    sys.exit(1)
try:
    with open(qc_path, encoding="utf-8") as handle:
        qc = json.load(handle)
except Exception as exc:
    print(f"[fastsurfer] ERROR: cannot read the QC file {qc_path}: {exc}",
          file=sys.stderr)
    sys.exit(1)
document["node"] = node
if "gpu" in document:
    document["gpu"]["observed_models"] = qc.get("observed_models", [])
    document["gpu"]["driver"] = qc.get("driver", "")
    document["gpu"]["model_match"] = qc.get("model_match")
document["qc"] = {"status": qc.get("status", "fail"), "reason": qc.get("reason", "")}
try:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2, sort_keys=True)
        handle.write("\\n")
except Exception as exc:
    print(f"[fastsurfer] ERROR: cannot write the manifest {path}: {exc}",
          file=sys.stderr)
    sys.exit(1)
sys.exit(0)
'''

#: The GPU probe query is exactly
#: ``nvidia-smi --query-gpu=name --format=csv,noheader``; the driver version is
#: probed separately into its own file.  Both outputs are written to disk and
#: read back, never piped.
_GPU_QC_PY = '''import json
import sys


def normalise(value):
    """Case- and whitespace-insensitive comparison key for a GPU model name."""

    return " ".join(str(value).split()).casefold()


probe_path, driver_path, expected_raw = sys.argv[1:4]
try:
    expected = [normalise(model) for model in json.loads(expected_raw)]
except Exception as exc:
    print(json.dumps({"status": "fail", "reason": f"expected models unreadable: {exc}",
                      "observed_models": [], "driver": "", "model_match": False}))
    sys.exit(0)

observed = []
try:
    with open(probe_path, encoding="utf-8") as handle:
        for line in handle:
            name = " ".join(line.split())
            if name:
                observed.append(name)
except OSError as exc:
    print(json.dumps({"status": "fail", "reason": f"probe unreadable: {exc}",
                      "observed_models": [], "driver": "", "model_match": False}))
    sys.exit(0)

driver = ""
try:
    with open(driver_path, encoding="utf-8") as handle:
        for line in handle:
            value = " ".join(line.split())
            if value:
                driver = value
                break
except OSError:
    driver = ""

observed_keys = [normalise(model) for model in observed]
match = bool(observed) and all(key in expected for key in observed_keys)
print(json.dumps({
    "status": "pass" if match else "fail",
    "reason": "" if match else "observed GPU model outside the verified list",
    "observed_models": observed,
    "driver": driver,
    "model_match": match,
}))
'''

_VERIFY_PY = '''import json
import sys

path, expected_raw = sys.argv[1:3]
try:
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
except Exception as exc:
    print(f"[fastsurfer] ERROR: cannot parse upstream manifest {path}: {exc}",
          file=sys.stderr)
    sys.exit(2)
try:
    expected = json.loads(expected_raw)
except Exception as exc:
    print(f"[fastsurfer] ERROR: expected fields are not valid JSON: {exc}",
          file=sys.stderr)
    sys.exit(2)
problems = []
for key, value in expected.items():
    if document.get(key) != value:
        problems.append(f"{key}: expected {value!r}, found {document.get(key)!r}")
if problems:
    print("[fastsurfer] ERROR: upstream manifest mismatch: " + "; ".join(problems),
          file=sys.stderr)
    sys.exit(3)
sys.exit(0)
'''


def _sbatch_directives(
    *, spec: FastSurferSpec, task: StageTask, partition: str, gres: str
) -> List[str]:
    """The ``#SBATCH`` block: one task, one partition, full logs, no dependency."""

    job_name = f"fs_{task.stage}_{task.session_hash[:12]}_{task.attempt.attempt_id}"
    lines = [
        "#!/bin/bash",
        (
            f"# FastSurfer {spec.pipeline_version} {task.stage} stage "
            f"(stream {spec.stream}, session {task.session_hash}, "
            f"spec {spec.spec_hash})"
        ),
        f"#SBATCH --job-name={job_name}",
        f"#SBATCH --account={spec.account}",
        f"#SBATCH --partition={partition}",
        "#SBATCH --nodes=1",
        "#SBATCH --ntasks=1",
    ]
    if task.device_class == DEVICE_CLASS_GPU:
        lines.append(f"#SBATCH --gres={gres}")
    lines.extend(
        [
            f"#SBATCH --cpus-per-task={task.cpus}",
            f"#SBATCH --mem={task.memory}",
            f"#SBATCH --time={task.time_limit}",
            f"#SBATCH --output={task.log_dir}/job_%j.out",
            f"#SBATCH --error={task.log_dir}/job_%j.err",
        ]
    )
    return lines


def _environment_block(*, spec: FastSurferSpec, task: StageTask) -> List[str]:
    """Profile sourcing, module loads and the exported path variables."""

    lines = [
        "",
        "set -eo pipefail",
        f"umask {spec.umask}",
        "# shellcheck disable=SC1091",
        "if [ -f /etc/profile.d/modules.sh ]; then",
        "    source /etc/profile.d/modules.sh",
        "fi",
        "",
        "if ! type module >/dev/null 2>&1; then",
        (
            '    echo "[fastsurfer] ERROR: the environment module system is not '
            "available after 'source /etc/profile.d/modules.sh'.\" >&2"
        ),
        "    exit 1",
        "fi",
    ]
    for module in spec.modules.module_loads(task.device_class):
        lines.append(f"module load {module}")
    lines.extend(
        [
            "set -u",
            "",
            f"FS_STAGE={shlex.quote(task.stage)}",
            f"FS_DEVICE={shlex.quote(task.device)}",
            f"FS_TASK_KEY={shlex.quote(task.task_key)}",
            f"FS_ATTEMPT_ID={shlex.quote(task.attempt.attempt_id)}",
            f"FS_SPEC_HASH={shlex.quote(spec.spec_hash)}",
            f"FS_SESSION_HASH={shlex.quote(task.session_hash)}",
            f"FS_IMAGE={shlex.quote(spec.remote.image_path)}",
            f"FS_LICENSE={shlex.quote(spec.remote.license_path)}",
            f"FS_SUBJECTS_ROOT={shlex.quote(task.subjects_root)}",
            f"FS_SUBJECT_DIR={shlex.quote(task.subject_dir)}",
            f"FS_STAGE_DIR={shlex.quote(task.stage_dir)}",
            f"FS_MANIFEST_PATH={shlex.quote(task.manifest_path)}",
            f"FS_T1_PATH={shlex.quote(task.t1_remote_path)}",
            'FS_NODE="$(hostname -s 2>/dev/null || echo unknown)"',
            "",
            (
                'echo "[fastsurfer] stage=$FS_STAGE device=$FS_DEVICE task=$FS_TASK_KEY '
                'attempt=$FS_ATTEMPT_ID session=$FS_SESSION_HASH spec=$FS_SPEC_HASH"'
            ),
            'mkdir -p "$FS_SUBJECTS_ROOT"',
            'mkdir -p "$FS_STAGE_DIR"',
            "",
        ]
    )
    return lines


def _input_guards(*, task: StageTask) -> List[str]:
    """Fail-closed checks that run **before** FastSurfer is started.

    ``python3`` is required by the manifest writer, the upstream verifier and
    the GPU QC reader, so its absence is detected here rather than after a
    multi-hour run.  Only the segmentation stage consumes ``--t1``, so only
    that stage guards the T1 input; the surface stage takes no ``--t1`` and
    must still run when the T1 is absent.
    """

    lines = [
        "if ! command -v python3 >/dev/null 2>&1; then",
        (
            '    echo "[fastsurfer] ERROR: python3 is unavailable; the manifest '
            'writer, the upstream verifier and the GPU QC reader need it. Nothing '
            'was run." >&2'
        ),
        "    exit 91",
        "fi",
        'if [ ! -f "$FS_IMAGE" ]; then',
        '    echo "[fastsurfer] ERROR: container image $FS_IMAGE is missing." >&2',
        "    exit 1",
        "fi",
        'if [ ! -f "$FS_LICENSE" ]; then',
        '    echo "[fastsurfer] ERROR: FreeSurfer license $FS_LICENSE is missing." >&2',
        "    exit 1",
        "fi",
    ]
    if task.stage == STAGE_SEG:
        lines.extend(
            [
                'if [ ! -f "$FS_T1_PATH" ]; then',
                '    echo "[fastsurfer] ERROR: T1 input $FS_T1_PATH is missing." >&2',
                "    exit 1",
                "fi",
            ]
        )
    lines.append("")
    return lines


def _upstream_verification_block(task: StageTask) -> List[str]:
    """Defence-in-depth upstream manifest verification for a downstream stage."""

    dependency = task.dependency
    if dependency is None:
        return []
    expected_json = json.dumps(
        dict(sorted(dependency.expected_fields.items())), sort_keys=True
    )
    return [
        f"FS_UPSTREAM_MANIFEST={shlex.quote(dependency.upstream_manifest_path)}",
        f"FS_UPSTREAM_EXPECTED={shlex.quote(expected_json)}",
        'if ! fs_verify_manifest "$FS_UPSTREAM_MANIFEST" "$FS_UPSTREAM_EXPECTED"; then',
        (
            '    echo "[fastsurfer] ERROR: upstream manifest verification failed for '
            '$FS_TASK_KEY." >&2'
        ),
        "    exit 1",
        "fi",
        "",
    ]


def _qc_block(*, task: StageTask, expected_gpu_models: Sequence[str]) -> List[str]:
    """The QC file: GPU probes written to disk and evaluated, or a static pass.

    ``FS_QC_FILE`` is assigned **before** the QC verdict is inspected, so the
    normal and the mismatch branch pass the same path to the manifest writer.
    """

    if task.device_class != DEVICE_CLASS_GPU:
        return [
            'FS_QC_FILE="$FS_STAGE_DIR/qc.json"',
            (
                'printf \'%s\\n\' \'{"status": "pass", "reason": "", '
                '"observed_models": [], "driver": "", "model_match": null}\' '
                '> "$FS_QC_FILE"'
            ),
            "",
        ]
    return [
        'FS_GPU_PROBE="$FS_STAGE_DIR/gpu_probe.txt"',
        'FS_GPU_DRIVER_PROBE="$FS_STAGE_DIR/gpu_driver_probe.txt"',
        'FS_GPU_QC="$FS_STAGE_DIR/gpu_qc.json"',
        'FS_QC_FILE="$FS_GPU_QC"',
        (
            "FS_GPU_EXPECTED="
            + shlex.quote(json.dumps(list(expected_gpu_models), sort_keys=True))
        ),
        "if ! command -v nvidia-smi >/dev/null 2>&1; then",
        (
            '    echo "[fastsurfer] ERROR: nvidia-smi is unavailable; the GPU stage '
            'requires a visible GPU." >&2'
        ),
        "    exit 1",
        "fi",
        (
            'if ! nvidia-smi --query-gpu=name --format=csv,noheader '
            '> "$FS_GPU_PROBE"; then'
        ),
        '    echo "[fastsurfer] ERROR: the nvidia-smi name probe failed." >&2',
        "    exit 1",
        "fi",
        (
            'if ! nvidia-smi --query-gpu=driver_version --format=csv,noheader '
            '> "$FS_GPU_DRIVER_PROBE"; then'
        ),
        '    echo "[fastsurfer] ERROR: the nvidia-smi driver probe failed." >&2',
        "    exit 1",
        "fi",
        (
            'if ! python3 - "$FS_GPU_PROBE" "$FS_GPU_DRIVER_PROBE" "$FS_GPU_EXPECTED" '
            "> $FS_GPU_QC <<'FS_QC_EOF'"
        ),
        *_GPU_QC_PY.rstrip("\n").splitlines(),
        "FS_QC_EOF",
        "then",
        '    echo "[fastsurfer] ERROR: GPU QC could not be evaluated." >&2',
        "    exit 1",
        "fi",
        (
            'FS_QC_STATUS="$(python3 -c \'import json,sys; '
            'print(json.load(open(sys.argv[1], encoding="utf-8"))["status"])\' '
            '"$FS_GPU_QC")"'
        ),
        'if [ "$FS_QC_STATUS" != "pass" ]; then',
        (
            '    if ! fs_write_manifest "$FS_MANIFEST_PATH" "$FS_MANIFEST_STATIC" '
            '"$FS_NODE" "$FS_QC_FILE"; then'
        ),
        (
            '        echo "[fastsurfer] ERROR: manifest write failed; the GPU QC '
            'mismatch could not be recorded." >&2'
        ),
        "        exit 92",
        "    fi",
        (
            '    echo "[fastsurfer] ERROR: GPU QC failed; the observed model is outside '
            'the verified list. The manifest records the mismatch." >&2'
        ),
        "    exit 1",
        "fi",
        "",
    ]


def render_stage_script(
    *,
    spec: FastSurferSpec,
    task: StageTask,
    partition: str,
    pool: str,
    gres: str = "",
    expected_gpu_models: Sequence[str] = (),
) -> str:
    """Render one ``bash -n`` clean SLURM script for one task on one partition.

    There is no job array and no SLURM dependency directive.  The partition
    comes from the caller's action (or an explicit override) and is used
    verbatim for ``#SBATCH --partition``; a DAG task never widens it.

    Raises:
        SpecRefused: on an invalid partition / memory / GRES value, a node list,
            a device-class mismatch, an invented flag, or a path that escapes
            its configured root.
    """

    _validate_render_inputs(task=task, partition=partition, gres=gres)

    for path, root, label in (
        (task.subjects_root, spec.remote.output_root, "subjects root"),
        (task.subject_dir, spec.remote.output_root, "subject dir"),
        (task.stage_dir, spec.remote.output_root, "stage dir"),
        (task.manifest_path, spec.remote.output_root, "manifest path"),
        (task.t1_remote_path, spec.remote.bids_root, "T1 input"),
    ):
        assert_within_root(root, path, label=label)

    manifest_payload = build_stage_manifest(
        spec=spec,
        task=task,
        partition=partition,
        pool=pool,
        gres=gres,
        expected_gpu_models=expected_gpu_models,
    )

    lines: List[str] = []
    lines.extend(_sbatch_directives(spec=spec, task=task, partition=partition, gres=gres))
    lines.extend(_environment_block(spec=spec, task=task))
    lines.extend(_input_guards(task=task))
    lines.extend(_manifest_functions(include_verifier=task.dependency is not None))
    lines.append("")
    lines.extend(_upstream_verification_block(task))
    lines.append(
        "FS_MANIFEST_STATIC=" + shlex.quote(json.dumps(manifest_payload, sort_keys=True))
    )
    lines.append("")
    lines.extend(_qc_block(task=task, expected_gpu_models=expected_gpu_models))

    tokens = _exec_tokens(spec=spec, task=task, device=task.device)
    command_text = " ".join(shlex.quote(token) for token in tokens)
    lines.append(f'echo "[fastsurfer] running: {command_text}"')
    lines.append(command_text)
    lines.append("")

    lines.append(
        'if ! fs_write_manifest "$FS_MANIFEST_PATH" "$FS_MANIFEST_STATIC" '
        '"$FS_NODE" "$FS_QC_FILE"; then'
    )
    lines.append(
        '    echo "[fastsurfer] ERROR: manifest write failed; the stage completed '
        'but its manifest is missing." >&2'
    )
    lines.append("    exit 92")
    lines.append("fi")
    lines.append('echo "[fastsurfer] manifest written to $FS_MANIFEST_PATH"')
    lines.append('echo "[fastsurfer] stage $FS_STAGE completed for $FS_TASK_KEY"')
    lines.append("")

    script = "\n".join(lines) + "\n"
    assert_no_nodelist(script, label="rendered script")
    return script


def _validate_render_inputs(*, task: StageTask, partition: str, gres: str) -> None:
    """Validate every value that reaches an ``#SBATCH`` directive or the command."""

    collector = _Collector()
    if not PARTITION_RE.match(str(partition)):
        collector.add(
            "spec_field_invalid",
            f"partition {partition!r} must match {PARTITION_RE.pattern}.",
            value=str(partition),
        )
    if not MEMORY_RE.match(str(task.memory)):
        collector.add(
            "stage_resource_invalid",
            f"memory {task.memory!r} must match {MEMORY_RE.pattern}.",
            value=str(task.memory),
        )
    if task.device_class == DEVICE_CLASS_GPU:
        if not str(gres).strip():
            collector.add(
                "pool_gres_missing",
                "a GPU stage needs the verified GRES of its pool; the GRES is never "
                "hardcoded.",
                partition=str(partition),
            )
        elif not GRES_RE.match(str(gres)):
            collector.add(
                "pool_gres_invalid",
                f"GRES {gres!r} must match {GRES_RE.pattern}.",
                value=str(gres),
            )
    collector.raise_if_any()

    if task.stage not in STAGE_ORDER:
        raise _refuse(
            'stage_command_invalid',
            f'unknown stage {task.stage!r}.',
            stage=task.stage,
        )
    if task.device_class != STAGE_DEVICE_CLASS[task.stage]:
        raise _refuse(
            'stage_device_mismatch',
            f'stage {task.stage!r} must run on a {STAGE_DEVICE_CLASS[task.stage]!r} device; there is no cross-device-family fallback.',
            stage=task.stage, device_class=task.device_class,
        )
    device = DEVICE_FOR_CLASS[task.device_class]
    if task.device != device:
        raise _refuse(
            'stage_device_mismatch',
            f'stage {task.stage!r} must use the verified --device value {device!r}; got {task.device!r}.',
            stage=task.stage, device=task.device,
        )


def _manifest_functions(*, include_verifier: bool) -> List[str]:
    """The shell helpers: the manifest writer and, only when needed, the verifier.

    The embedded Python bodies are emitted at column 0 on purpose: a heredoc
    body is literal, so an indented first line would be an ``IndentationError``
    at run time.
    """

    lines: List[str] = []
    lines.append("fs_write_manifest() {")
    lines.append('    python3 - "$1" "$2" "$3" "$4" <<\'FS_MANIFEST_EOF\'')
    lines.extend(_MANIFEST_WRITER_PY.rstrip("\n").splitlines())
    lines.append("FS_MANIFEST_EOF")
    lines.append("}")
    if include_verifier:
        lines.append("")
        lines.append("fs_verify_manifest() {")
        lines.append('    python3 - "$1" "$2" <<\'FS_VERIFY_EOF\'')
        lines.extend(_VERIFY_PY.rstrip("\n").splitlines())
        lines.append("FS_VERIFY_EOF")
        lines.append("}")
    return lines
