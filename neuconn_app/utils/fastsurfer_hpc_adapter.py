"""FastSurfer HPC adapter: injected connection, discovery, snapshot, locks, submit.

Stage 2a of the HPC-WORKFLOW lane.  **No transport of its own**: the module
imports no ``paramiko``, no ``subprocess`` and no ``socket``, and it never opens
a connection.  Every remote effect goes through an **injected** connection
object that follows the real :class:`neuconn_app.utils.hpc.HPCConnection`
surface:

* ``execute(command, timeout=...) -> (stdout, stderr, exit_code)`` (required);
* ``write_file(content, remote_path)`` / ``read_file(remote_path)`` /
  ``mkdir_p(remote_path)`` (optional -- when absent the adapter falls back to
  base64 over ``execute`` with a size cap and always verifies the remote
  SHA-256 afterwards).

Download and cleanup live in :mod:`utils.fastsurfer_transfer`.

Safety rules implemented here
-----------------------------
* discovery and snapshot queries are **fixed** command strings; the only
  interpolated values are validated tokens, always shell-quoted;
* ``sinfo`` metadata is descriptive and is never claimed to be free capacity;
  GPU model names are never invented and the ``--gres`` request is never
  derived from the ``sinfo`` GRES field;
* unknown or malformed scheduler output raises :class:`SpecRefused`; an empty
  answer is never inferred from a malformed one;
* the remote run lock is acquired **before** any local state is written, and a
  held lock writes no local planned record at all;
* a submission is two-phase: ``begin_submission`` + ``save_state`` before
  anything remote is written, the rendered script written and its remote
  SHA-256 verified before ``sbatch``, and a **known pre-sbatch** failure voids
  the planned record so the operator may retry with a new attempt id;
* an unconfirmed ``sbatch`` is recorded as ``uncertain`` and reported as
  :class:`ReconciliationRequired` -- never failed, never voided, never
  resubmitted;
* ``run.sh`` is never executed by this module.

A hung ``sbatch`` cannot be detected here
-----------------------------------------
``HPCConnection.execute`` waits for the remote exit status, so a command that
never returns simply blocks the caller until the transport gives up.  This
adapter therefore treats a transport timeout as "unknown", records the
submission as ``uncertain`` and requires operator reconciliation through
``squeue`` / ``sacct``.  It never guesses and never resubmits.
"""

from __future__ import annotations

import base64
import json
import os
import posixpath
import re
import shlex
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from .fastsurfer_refusals import (
    ADAPTER_REFUSAL_CODES,
    AdapterRefused,
    ReconciliationRequired,
    TransportError,
    adapter_refuse as _refuse,
)
from .fastsurfer_scheduler import (
    LimitSnapshot,
    ObservedTask,
    SchedulerSnapshot,
    SubmissionAction,
    render_action_script,
)
from .fastsurfer_slurm import (
    StageDag,
    StageTask,
    build_stage_manifest,
    manifest_expected_fields,
    render_stage_script,
    verify_manifest_document,
)
from .fastsurfer_spec import (
    DEVICE_CLASS_CPU,
    DEVICE_CLASS_GPU,
    GRES_RE,
    FastSurferSpec,
    NodeCapability,
    PoolCapability,
    Refusal,
    SpecRefused,
    assert_within_root,
    hash_payload,
    sha256_text,
)
from .fastsurfer_state import (
    JOB_ID_RE,
    ReconcileEvidence,
    SchedulerState,
    begin_submission,
    load_state,
    mark_submitted,
    new_state,
    reconcile_unconfirmed,
    save_state,
)
from .hpc_resources import SINFO_COMMAND, PartitionInfo, parse_sinfo_output
from .paths import atomic_write_json, file_lock

__all__ = [
    "ADAPTER_REFUSAL_CODES",
    "SQUEUE_COMMAND",
    "SACCT_FORMAT",
    "SACCTMGR_FORMAT",
    "MAX_INLINE_BYTES",
    "DEFAULT_SACCT_STARTTIME",
    "DEFAULT_WINDOW_MARGIN_HOURS",
    "ConnectionProtocol",
    "ConnectionOps",
    "CommandResult",
    "CommandEvidence",
    "normalize_result",
    "SqueueRow",
    "SacctRow",
    "AssociationRow",
    "InventorySnapshot",
    "discover_inventory",
    "build_scheduler_snapshot",
    "SubmissionOutcome",
    "ReconcileOutcome",
    "submit_action",
    "reconcile_submission",
    "release_stale_remote_lock",
    "extract_job_name",
    "job_name_for_action",
    "parse_squeue_output",
    "parse_sacct_output",
    "parse_sacctmgr_output",
]

#: The one fixed read-only queue query.
SQUEUE_COMMAND = "squeue -h -o '%A|%T|%j|%P|%u'"

#: ``sacct`` field list.  ``-n`` is ``--noheader`` and ``-P`` makes the output
#: parsable with ``|`` delimiters; both are part of the existing sacct style of
#: this module, so no header is ever printed.
SACCT_FORMAT = "JobID,JobName,State,Partition,ExitCode"

#: ``sacctmgr`` association fields.
SACCTMGR_FORMAT = "Partition,QOS,MaxJobsPU,MaxSubmitJobsPU,GrpTRES"

_SACCT_FIELDS = 5
_SQUEUE_FIELDS = 5
_SACCTMGR_FIELDS = 5

#: Size cap for the base64-over-``execute`` write fallback.
MAX_INLINE_BYTES = 1_000_000

#: The work-root-relative prefix every staged script and run lock lives under.
#: It is the first entry of :data:`utils.fastsurfer_transfer.STAGING_PREFIXES`,
#: so the whole ``<work_root>/fastsurfer/staging/<spec_hash>`` directory is a
#: single cleanup unit the transfer module is allowed to remove.  It is spelled
#: out here rather than imported because the transfer module imports this one.
STAGING_ROOT_PREFIX = "fastsurfer/staging"

#: Documented fallback window start when no plan timestamp was recorded.
DEFAULT_SACCT_STARTTIME = "1970-01-01T00:00:00"

#: The sacct window is widened backwards by this margin so a controller/cluster
#: clock skew can never hide a job that was submitted just before the recorded
#: plan timestamp.
DEFAULT_WINDOW_MARGIN_HOURS = 24

_SBATCH_RE = re.compile(r"^Submitted batch job (?P<job>[0-9]+)$")
_JOB_NAME_RE = re.compile(r"^#SBATCH --job-name=(?P<name>\S+)$", re.MULTILINE)
_SHA256_LINE_RE = re.compile(r"^(?P<sha>[0-9a-f]{64})\s")
_STARTTIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:@/-]+$")

#: SLURM states this adapter understands.  Anything else is refused: an
#: unknown state is never silently mapped to "pending" or to "empty".
_SLURM_STATE_MAP: Mapping[str, str] = {
    "PENDING": "pending",
    "CONFIGURING": "pending",
    "REQUEUE_HOLD": "pending",
    "REQUEUE_FED": "pending",
    "REQUEUED": "pending",
    "RESV_DEL_HOLD": "pending",
    "SPECIAL_EXIT": "pending",
    "STOPPED": "pending",
    "SUSPENDED": "pending",
    "RUNNING": "running",
    "COMPLETING": "running",
    "STAGE_OUT": "running",
    "RESIZING": "running",
    "SIGNALING": "running",
    "COMPLETED": "completed",
    "FAILED": "failed",
    "TIMEOUT": "failed",
    "OUT_OF_MEMORY": "failed",
    "NODE_FAIL": "failed",
    "BOOT_FAIL": "failed",
    "DEADLINE": "failed",
    "PREEMPTED": "failed",
    "REVOKED": "failed",
    "CANCELLED": "cancelled",
}

_PROCESS_LOCKS: Dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _spec_refuse(code: str, message: str, **details: Any) -> SpecRefused:
    return SpecRefused((Refusal(code=code, message=message, details=details),))


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


# ---------------------------------------------------------------------------
# Connection protocol, results and evidence
# ---------------------------------------------------------------------------


@runtime_checkable
class ConnectionProtocol(Protocol):
    """The injected connection surface this adapter relies on."""

    def execute(self, command: str, timeout: int = 60) -> Tuple[str, str, int]:
        ...


@dataclass(frozen=True)
class CommandResult:
    """One normalised result of ``connection.execute``."""

    command: str
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "command": self.command,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exit_code": self.exit_code,
        }


def normalize_result(command: str, raw: Any) -> CommandResult:
    """Adapt the real ``HPCConnection.execute`` result into a CommandResult.

    The real API returns ``(stdout, stderr, exit_code)``.  A mapping and an
    object exposing those attributes are accepted too so a test double does not
    have to imitate a tuple.  Anything else is refused: a result this module
    cannot read is never treated as an empty answer.
    """

    if isinstance(raw, CommandResult):
        return raw
    if isinstance(raw, tuple) and len(raw) == 3:
        stdout, stderr, exit_code = raw
    elif isinstance(raw, Mapping):
        stdout = raw.get("stdout", "")
        stderr = raw.get("stderr", "")
        exit_code = raw.get("exit_code", raw.get("returncode"))
    elif hasattr(raw, "stdout") and hasattr(raw, "exit_code"):
        stdout = getattr(raw, "stdout", "")
        stderr = getattr(raw, "stderr", "")
        exit_code = getattr(raw, "exit_code")
    else:
        raise _refuse(
            "adapter_output_malformed",
            "the connection returned a result this adapter cannot read; the real "
            "HPCConnection.execute returns (stdout, stderr, exit_code).",
            command=command,
            result_type=type(raw).__name__,
        )
    try:
        code = int(exit_code)
    except (TypeError, ValueError) as exc:
        raise _refuse(
            "adapter_output_malformed",
            f"the connection returned a non-integer exit code {exit_code!r}.",
            command=command,
        ) from exc
    return CommandResult(
        command=command,
        stdout="" if stdout is None else str(stdout),
        stderr="" if stderr is None else str(stderr),
        exit_code=code,
    )


@dataclass(frozen=True)
class CommandEvidence:
    """Provenance of one adapter operation.

    ``kind`` is ``command`` for an executed command and ``read_file`` /
    ``write_file`` / ``mkdir_p`` for an operation routed through the
    connection's own helper; those carry the operation label, the path and the
    SHA-256 of the result so a manifest read or a script write also appears in
    the evidence.
    """

    kind: str
    command: str
    exit_code: int
    stdout_sha256: str
    stderr_sha256: str
    stdout_bytes: int
    operation: str = ""
    path: str = ""
    result_sha256: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "command": self.command,
            "operation": self.operation,
            "path": self.path,
            "exit_code": self.exit_code,
            "stdout_sha256": self.stdout_sha256,
            "stderr_sha256": self.stderr_sha256,
            "stdout_bytes": self.stdout_bytes,
            "result_sha256": self.result_sha256,
        }

    @property
    def evidence_hash(self) -> str:
        return hash_payload(self.to_dict())


def _command_evidence(result: CommandResult) -> CommandEvidence:
    return CommandEvidence(
        kind="command",
        command=result.command,
        exit_code=result.exit_code,
        stdout_sha256=sha256_text(result.stdout),
        stderr_sha256=sha256_text(result.stderr),
        stdout_bytes=len(result.stdout.encode("utf-8")),
    )


def _operation_evidence(
    *, kind: str, operation: str, path: str, payload: str, exit_code: int = 0
) -> CommandEvidence:
    return CommandEvidence(
        kind=kind,
        command=f"{kind} {path}",
        exit_code=exit_code,
        stdout_sha256=sha256_text(payload),
        stderr_sha256=sha256_text(""),
        stdout_bytes=len(payload.encode("utf-8")),
        operation=operation,
        path=path,
        result_sha256=sha256_text(payload),
    )


def _assert_allowed_command(command: str) -> str:
    """Refuse a command this module must never run."""

    if "run.sh" in command:
        raise _refuse(
            "adapter_command_rejected", "this adapter never runs 'run.sh'.", command=command
        )
    return command


class ConnectionOps:
    """Evidence-recording wrapper around the injected connection.

    Every remote effect -- an executed command, a manifest read, a script
    write, a directory creation -- appends a :class:`CommandEvidence` entry, so
    the provenance of a submission or of a download is complete.
    """

    def __init__(
        self,
        connection: Any,
        *,
        timeout: int = 60,
        evidence: Optional[List[CommandEvidence]] = None,
    ) -> None:
        self.connection = connection
        self.timeout = timeout
        self.evidence: List[CommandEvidence] = (
            evidence if evidence is not None else []
        )

    # -- commands --------------------------------------------------------
    def execute(self, command: str, *, timeout: Optional[int] = None) -> CommandResult:
        if self.connection is None:
            raise _refuse(
                "adapter_connection_missing",
                "an injected connection is required; this adapter never opens one.",
                command=command,
            )
        _assert_allowed_command(command)
        try:
            raw = self.connection.execute(
                command, timeout=self.timeout if timeout is None else timeout
            )
        except Exception as exc:  # transport / not-connected / timeout
            raise TransportError(
                f"the injected connection could not run the command: {exc}"
            ) from exc
        result = normalize_result(command, raw)
        self.evidence.append(_command_evidence(result))
        return result

    def require_ok(self, result: CommandResult, *, what: str) -> CommandResult:
        if not result.ok:
            raise _refuse(
                "adapter_command_failed",
                f"{what} exited with status {result.exit_code}: "
                f"{(result.stderr or result.stdout).strip() or 'no output'}.",
                command=result.command,
                exit_code=result.exit_code,
            )
        return result

    # -- helper operations ------------------------------------------------
    def read_file(self, path: str, *, operation: str) -> Optional[str]:
        reader = getattr(self.connection, "read_file", None)
        if callable(reader):
            try:
                text = reader(path)
            except Exception:  # noqa: BLE001 - a missing file is an expected answer
                self.evidence.append(
                    _operation_evidence(
                        kind="read_file", operation=operation, path=path, payload="",
                        exit_code=1,
                    )
                )
                return None
            text = "" if text is None else str(text)
            self.evidence.append(
                _operation_evidence(
                    kind="read_file", operation=operation, path=path, payload=text
                )
            )
            return text
        result = self.execute(f"cat -- {_quote(path)}")
        if not result.ok:
            return None
        return result.stdout

    def write_file(self, content: str, path: str, *, operation: str) -> str:
        writer = getattr(self.connection, "write_file", None)
        if callable(writer):
            try:
                writer(content, path)
            except Exception as exc:  # noqa: BLE001 - surfaced as a refusal
                raise _refuse(
                    "adapter_remote_write_failed",
                    f"the connection's write_file failed for {path!r}: {exc}.",
                    path=path,
                ) from exc
            self.evidence.append(
                _operation_evidence(
                    kind="write_file", operation=operation, path=path, payload=content
                )
            )
            return "write_file"
        data = content.encode("utf-8")
        if len(data) > MAX_INLINE_BYTES:
            raise _refuse(
                "adapter_remote_write_failed",
                f"the payload for {path!r} is {len(data)} bytes, above the "
                f"{MAX_INLINE_BYTES} byte inline cap; supply a connection with a "
                "write_file method.",
                path=path,
                bytes=len(data),
            )
        encoded = base64.b64encode(data).decode("ascii")
        result = self.execute(f"printf %s {_quote(encoded)} | base64 -d > {_quote(path)}")
        self.require_ok(result, what=f"writing {path!r}")
        self.evidence.append(
            _operation_evidence(
                kind="write_file", operation=operation, path=path, payload=content
            )
        )
        return "base64"

    def mkdir_p(self, path: str, *, operation: str) -> None:
        maker = getattr(self.connection, "mkdir_p", None)
        if callable(maker):
            try:
                maker(path)
            except Exception as exc:  # noqa: BLE001
                raise _refuse(
                    "adapter_remote_write_failed",
                    f"the connection's mkdir_p failed for {path!r}: {exc}.",
                    path=path,
                ) from exc
            self.evidence.append(
                _operation_evidence(
                    kind="mkdir_p", operation=operation, path=path, payload=""
                )
            )
            return
        result = self.execute(f"mkdir -p -- {_quote(path)}")
        self.require_ok(result, what=f"mkdir -p {path!r}")

    def remote_sha256(self, path: str, *, operation: str) -> str:
        result = self.execute(f"sha256sum -- {_quote(path)}")
        self.require_ok(result, what=f"sha256sum of {path!r}")
        for line in result.stdout.splitlines():
            match = _SHA256_LINE_RE.match(line.strip())
            if match:
                return match.group("sha")
        raise _refuse(
            "adapter_output_malformed",
            f"sha256sum of {path!r} produced no parsable digest line.",
            path=path,
            operation=operation,
            stdout=result.stdout,
        )


def _quote(value: str) -> str:
    return shlex.quote(value)


def _safe_token(value: Any, *, label: str) -> str:
    text = _text(value)
    if not text or not _SAFE_TOKEN_RE.match(text):
        raise _refuse(
            "adapter_command_rejected",
            f"{label} {value!r} is not a safe token; it is never interpolated into a "
            "command.",
            label=label,
            value=str(value),
        )
    return text


# ---------------------------------------------------------------------------
# Parsed scheduler rows
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SqueueRow:
    """One ``squeue`` row."""

    job_id: str
    state: str
    name: str
    partition: str
    user: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "state": self.state,
            "name": self.name,
            "partition": self.partition,
            "user": self.user,
        }


@dataclass(frozen=True)
class SacctRow:
    """One ``sacct`` job row (step rows are ignored)."""

    job_id: str
    name: str
    state: str
    partition: str
    exit_code: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "name": self.name,
            "state": self.state,
            "partition": self.partition,
            "exit_code": self.exit_code,
        }


@dataclass(frozen=True)
class AssociationRow:
    """One ``sacctmgr show assoc`` row."""

    partition: str
    qos: str
    max_jobs_pu: Optional[int]
    max_submit_jobs_pu: Optional[int]
    grp_tres: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "partition": self.partition,
            "qos": self.qos,
            "max_jobs_pu": self.max_jobs_pu,
            "max_submit_jobs_pu": self.max_submit_jobs_pu,
            "grp_tres": self.grp_tres,
        }


def _split_rows(text: str, *, fields: int, command: str) -> List[List[str]]:
    rows: List[List[str]] = []
    for line_number, raw in enumerate(str(text).splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) != fields:
            raise _spec_refuse(
                "snapshot_invalid",
                f"the scheduler returned a malformed row on line {line_number}: "
                f"{raw!r}; expected {fields} pipe-delimited fields. A malformed "
                "answer is never treated as an empty one.",
                command=command,
                line=raw,
                line_number=line_number,
            )
        rows.append([part.strip() for part in parts])
    return rows


def _normalise_state(raw: str, *, command: str) -> str:
    token = str(raw).strip().upper().split(" ", 1)[0]
    if token.endswith("+"):
        token = token[:-1]
    mapped = _SLURM_STATE_MAP.get(token)
    if mapped is None:
        raise _spec_refuse(
            "snapshot_invalid",
            f"the scheduler reported the unknown state {raw!r}; this adapter never "
            "maps an unknown state to pending or to an empty answer.",
            command=command,
            state=str(raw),
        )
    return mapped


def parse_squeue_output(
    text: str, *, command: str = SQUEUE_COMMAND
) -> Tuple[SqueueRow, ...]:
    rows = []
    for job_id, state, name, partition, user in _split_rows(
        text, fields=_SQUEUE_FIELDS, command=command
    ):
        if not job_id or not JOB_ID_RE.match(job_id):
            raise _spec_refuse(
                "snapshot_invalid",
                f"squeue reported the unusable job id {job_id!r}.",
                command=command,
                job_id=job_id,
            )
        rows.append(
            SqueueRow(
                job_id=job_id,
                state=_normalise_state(state, command=command),
                name=name,
                partition=partition,
                user=user,
            )
        )
    return tuple(rows)


def parse_sacct_output(text: str, *, command: str) -> Tuple[SacctRow, ...]:
    rows = []
    for job_id, name, state, partition, exit_code in _split_rows(
        text, fields=_SACCT_FIELDS, command=command
    ):
        if "." in job_id:  # a job step row, not the allocation
            continue
        if not job_id or not JOB_ID_RE.match(job_id):
            raise _spec_refuse(
                "snapshot_invalid",
                f"sacct reported the unusable job id {job_id!r}.",
                command=command,
                job_id=job_id,
            )
        rows.append(
            SacctRow(
                job_id=job_id,
                name=name,
                state=_normalise_state(state, command=command),
                partition=partition,
                exit_code=exit_code,
            )
        )
    return tuple(rows)


def _optional_int(raw: str, *, command: str, field: str) -> Optional[int]:
    text = str(raw).strip()
    if not text or text.lower() in {"n/a", "na", "none", "-"}:
        return None
    try:
        return int(text)
    except (TypeError, ValueError) as exc:
        raise _spec_refuse(
            "snapshot_invalid",
            f"sacctmgr reported a non-integer {field} value {raw!r}.",
            command=command,
            field=field,
            value=str(raw),
        ) from exc


def parse_sacctmgr_output(text: str, *, command: str) -> Tuple[AssociationRow, ...]:
    rows = []
    for partition, qos, max_jobs, max_submit, grp_tres in _split_rows(
        text, fields=_SACCTMGR_FIELDS, command=command
    ):
        rows.append(
            AssociationRow(
                partition=partition,
                qos=qos,
                max_jobs_pu=_optional_int(max_jobs, command=command, field="MaxJobsPU"),
                max_submit_jobs_pu=_optional_int(
                    max_submit, command=command, field="MaxSubmitJobsPU"
                ),
                grp_tres=grp_tres,
            )
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InventorySnapshot:
    """The read-only scheduler inventory with its command provenance."""

    partitions: Tuple[PartitionInfo, ...] = ()
    pools: Tuple[PoolCapability, ...] = ()
    associations: Tuple[AssociationRow, ...] = ()
    squeue_rows: Tuple[SqueueRow, ...] = ()
    limits: LimitSnapshot = field(default_factory=LimitSnapshot)
    evidence: Tuple[CommandEvidence, ...] = ()

    def __post_init__(self) -> None:
        for name in ("partitions", "pools", "associations", "squeue_rows", "evidence"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @property
    def inventory_hash(self) -> str:
        return hash_payload(self.to_dict())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "partitions": [item.to_dict() for item in self.partitions],
            "pools": [pool.to_dict() for pool in self.pools],
            "associations": [row.to_dict() for row in self.associations],
            "squeue_rows": [row.to_dict() for row in self.squeue_rows],
            "limits": self.limits.to_dict(),
            "evidence": [item.to_dict() for item in self.evidence],
        }


def _pool_device_class(partition: PartitionInfo) -> str:
    return DEVICE_CLASS_GPU if partition.gpu_count > 0 else DEVICE_CLASS_CPU


def _nodes_from_mapping(
    partition: str, supplied: Mapping[str, Sequence[Mapping[str, Any]]]
) -> Tuple[NodeCapability, ...]:
    entries = supplied.get(partition) or ()
    nodes: List[NodeCapability] = []
    for item in entries:
        if not isinstance(item, Mapping):
            raise _spec_refuse(
                "snapshot_invalid",
                f"the supplied node mapping for pool {partition!r} contains a "
                "non-mapping entry.",
                partition=partition,
            )
        nodes.append(
            NodeCapability(
                name=str(item.get("name", "")),
                gpu_model=str(item.get("gpu_model", "")),
                gpu_count=int(item.get("gpu_count", 0) or 0),
                driver_version=str(item.get("driver_version", "")),
                runtime_version=str(item.get("runtime_version", "")),
            )
        )
    return tuple(nodes)


def _build_pool(
    partition: PartitionInfo,
    *,
    node_models: Mapping[str, Sequence[Mapping[str, Any]]],
    requested_gres: Mapping[str, str],
    evidence: Sequence[CommandEvidence],
) -> PoolCapability:
    device_class = _pool_device_class(partition)
    nodes = _nodes_from_mapping(partition.name, node_models)
    verified = bool(nodes)
    if device_class == DEVICE_CLASS_GPU and not any(
        node.gpu_model.strip() and node.gpu_count > 0 for node in nodes
    ):
        verified = False
    verification_hash = hash_payload(
        {
            "partition": partition.to_dict(),
            "nodes": [node.to_dict() for node in nodes],
            "command_evidence": [
                item.evidence_hash
                for item in evidence
                if item.command in (SINFO_COMMAND, SQUEUE_COMMAND)
            ],
        }
    )
    notes = [
        "sinfo node and CPU counters are descriptive metadata and are never claimed "
        "to be free capacity.",
    ]
    if not nodes:
        notes.append(
            "no verified node model mapping was supplied for this pool, so the pool "
            "is flagged unverified; GPU model names are never invented."
        )
    gres = requested_gres.get(partition.name, "")
    if gres and device_class != DEVICE_CLASS_GPU:
        raise _spec_refuse(
            "snapshot_invalid",
            f"a GRES was supplied for pool {partition.name!r}, but sinfo reports no "
            "GPU for it; the supplied facts contradict the scheduler.",
            partition=partition.name,
            gres=gres,
        )
    if gres and not GRES_RE.match(gres):
        raise _spec_refuse(
            "snapshot_invalid",
            f"the supplied GRES {gres!r} for pool {partition.name!r} does not match "
            f"{GRES_RE.pattern}.",
            partition=partition.name,
            gres=gres,
        )
    if device_class == DEVICE_CLASS_GPU and not gres:
        notes.append(
            "no --gres request was supplied for this GPU pool, so the pool stays "
            "ineligible; the sinfo GRES field is never used as a request."
        )
    return PoolCapability(
        partition=partition.name,
        device_class=device_class,
        verified=verified,
        verification_hash=verification_hash if verified else "",
        time_limit=partition.time_limit,
        gres=gres,
        nodes=nodes,
        notes=tuple(notes),
    )


def _association_caps(
    associations: Sequence[AssociationRow], allow: Sequence[str]
) -> Tuple[Optional[int], Optional[int]]:
    """Return ``(qos_cap, account_cap)``.

    A row **without** a partition applies to the account / global cap and is
    never ignored, even when a partition allowlist is supplied.
    """

    allowed = {str(item) for item in allow}
    partition_values = [
        row.max_jobs_pu
        for row in associations
        if row.partition and row.max_jobs_pu is not None
        and (not allowed or row.partition in allowed)
    ]
    account_values = [
        row.max_jobs_pu
        for row in associations
        if not row.partition and row.max_jobs_pu is not None
    ]
    return (
        min(partition_values) if partition_values else None,
        min(account_values) if account_values else None,
    )


def _external_occupancy(
    squeue_rows: Sequence[SqueueRow],
    *,
    own_ids: Sequence[str],
    own_names: Sequence[str],
) -> Tuple[Dict[str, int], Dict[str, int]]:
    ids = {str(item) for item in own_ids}
    names = {str(item) for item in own_names}
    running: Dict[str, int] = {}
    pending: Dict[str, int] = {}
    for row in squeue_rows:
        if row.job_id in ids or row.name in names:
            continue
        target = running if row.state == "running" else pending if row.state == "pending" else None
        if target is None:
            continue
        target[row.partition] = target.get(row.partition, 0) + 1
    return running, pending


def discover_inventory(
    connection: Any,
    *,
    verified_node_models: Optional[Mapping[str, Sequence[Mapping[str, Any]]]] = None,
    pool_gres: Optional[Mapping[str, str]] = None,
    user: str = "",
    partitions: Sequence[str] = (),
    configured_global_cap: Optional[int] = None,
    configured_pool_caps: Optional[Mapping[str, int]] = None,
    own_job_ids: Sequence[str] = (),
    own_job_names: Sequence[str] = (),
    timeout: int = 30,
    evidence: Optional[List[CommandEvidence]] = None,
) -> InventorySnapshot:
    """Run the fixed read-only queries and build pools and limits.

    ``verified_node_models`` is required for a pool to be marked verified: GPU
    model names are never invented.  ``pool_gres`` supplies the ``--gres``
    request per pool; it is never derived from the ``sinfo`` GRES field, because
    that field describes what a node offers, not what a job should request.
    """

    ops = ConnectionOps(connection, timeout=timeout, evidence=evidence)
    node_models = dict(verified_node_models or {})
    requested_gres = {
        str(key): str(value).strip() for key, value in (pool_gres or {}).items()
    }

    sinfo_result = ops.execute(SINFO_COMMAND)
    ops.require_ok(sinfo_result, what="the read-only sinfo discovery command")
    try:
        parsed_partitions = tuple(parse_sinfo_output(sinfo_result.stdout))
    except Exception as exc:  # ResourceDiscoveryError and friends
        raise _spec_refuse(
            "snapshot_invalid",
            f"the sinfo answer could not be parsed: {exc}.",
            command=SINFO_COMMAND,
        ) from exc

    squeue_result = ops.execute(SQUEUE_COMMAND)
    ops.require_ok(squeue_result, what="the read-only squeue query")
    squeue_rows = parse_squeue_output(squeue_result.stdout)

    associations: Tuple[AssociationRow, ...] = ()
    if _text(user):
        token = _safe_token(user, label="user")
        command = f"sacctmgr -nP show assoc user={_quote(token)} format={SACCTMGR_FORMAT}"
        assoc_result = ops.execute(command)
        ops.require_ok(assoc_result, what="the read-only sacctmgr association query")
        associations = parse_sacctmgr_output(assoc_result.stdout, command=command)

    pools = tuple(
        _build_pool(
            partition,
            node_models=node_models,
            requested_gres=requested_gres,
            evidence=ops.evidence,
        )
        for partition in parsed_partitions
    )
    qos_cap, account_cap = _association_caps(associations, partitions)
    external_running, external_pending = _external_occupancy(
        squeue_rows, own_ids=own_job_ids, own_names=own_job_names
    )

    limits = LimitSnapshot(
        configured_global_cap=configured_global_cap,
        configured_pool_caps=dict(configured_pool_caps or {}),
        qos_max_running=qos_cap,
        account_max_running=account_cap,
        group_max_running=None,
        external_running=0,
        external_pending=0,
        external_pool_running=external_running,
        external_pool_pending=external_pending,
    )

    return InventorySnapshot(
        partitions=parsed_partitions,
        pools=pools,
        associations=associations,
        squeue_rows=squeue_rows,
        limits=limits,
        evidence=tuple(ops.evidence),
    )


# ---------------------------------------------------------------------------
# Scheduler snapshot
# ---------------------------------------------------------------------------


def extract_job_name(script: str) -> str:
    """Return the single ``#SBATCH --job-name`` value of a rendered script."""

    matches = _JOB_NAME_RE.findall(str(script))
    if len(matches) != 1:
        raise _refuse(
            "adapter_job_name_unavailable",
            f"the rendered script declares {len(matches)} job names; exactly one is "
            "required.",
            count=len(matches),
        )
    return matches[0]


def job_name_for_action(
    *, spec: FastSurferSpec, action: SubmissionAction, task: StageTask
) -> str:
    """The remote job name the rendered script of one action carries."""

    return extract_job_name(render_action_script(spec=spec, action=action, task=task))


def _task_for_record(dag: StageDag, task_key: str, attempt_id: str) -> StageTask:
    task = dag.task(task_key)
    if task is None or task.attempt.attempt_id != attempt_id:
        raise _refuse(
            "adapter_submission_missing",
            f"the DAG has no task {task_key!r} for attempt {attempt_id!r}.",
            task_key=task_key,
            attempt_id=attempt_id,
        )
    return task


def _job_name_for_record(
    *, spec: FastSurferSpec, dag: StageDag, record: Any, pools: Sequence[PoolCapability], gres: str
) -> str:
    task = _task_for_record(dag, record.task_key, record.attempt_id)
    partition = _text(record.partition)
    if not partition:
        raise _refuse(
            "adapter_job_name_unavailable",
            f"submission {record.submission_key!r} records no partition, so its job "
            "name cannot be reproduced.",
            submission_key=record.submission_key,
        )
    pool_gres = gres
    if not pool_gres:
        for pool in pools:
            if pool.partition == partition:
                pool_gres = pool.gres
                break
    if task.device_class == DEVICE_CLASS_GPU and not pool_gres:
        raise _refuse(
            "adapter_job_name_unavailable",
            f"the GPU pool {partition!r} has no verified GRES, so the job name of "
            f"submission {record.submission_key!r} cannot be reproduced.",
            submission_key=record.submission_key,
            partition=partition,
        )
    return extract_job_name(
        render_stage_script(
            spec=spec,
            task=task,
            partition=partition,
            pool=_text(record.pool) or partition,
            gres=pool_gres,
        )
    )


def _sacct_command(*, job_ids: Sequence[str] = (), name: str = "", starttime: str = "") -> str:
    parts = ["sacct", "-X", "-nP"]
    if starttime:
        parts.extend(["-S", _safe_token(starttime, label="sacct starttime")])
    if job_ids:
        tokens = ",".join(_safe_token(item, label="job id") for item in job_ids)
        parts.extend(["-j", tokens])
    if name:
        parts.extend(["--name", _quote(_safe_token(name, label="job name"))])
    parts.append(f"--format={SACCT_FORMAT}")
    return " ".join(parts)


def _verify_remote_manifest(
    ops: ConnectionOps,
    *,
    spec: FastSurferSpec,
    dag: StageDag,
    record: Any,
    pools: Sequence[PoolCapability],
    notes: List[str],
) -> bool:
    task = _task_for_record(dag, record.task_key, record.attempt_id)
    session_input = spec.session_for(task.subject, task.session)
    if session_input is None:
        notes.append(f"no session for {task.task_key}; manifest not verified.")
        return False
    gres = next(
        (pool.gres for pool in pools if pool.partition == record.partition), ""
    )
    payload = build_stage_manifest(
        spec=spec,
        task=task,
        partition=record.partition,
        pool=record.pool or record.partition,
        gres=gres,
        t1=session_input,
    )
    expected = manifest_expected_fields(payload)
    text = ops.read_file(task.manifest_path, operation="read stage manifest")
    if text is None:
        notes.append(f"manifest {task.manifest_path} is absent; not verified.")
        return False
    try:
        document = json.loads(text)
    except (TypeError, ValueError) as exc:
        notes.append(f"manifest {task.manifest_path} is not valid JSON: {exc}.")
        return False
    if not isinstance(document, Mapping):
        notes.append(f"manifest {task.manifest_path} is not a JSON object.")
        return False
    refusals = verify_manifest_document(document, expected)
    if refusals:
        notes.append(
            f"manifest {task.manifest_path} failed verification: "
            + "; ".join(item.message for item in refusals)
        )
        return False
    return True


def build_scheduler_snapshot(
    connection: Any,
    *,
    spec: FastSurferSpec,
    dag: StageDag,
    state: Optional[SchedulerState],
    pools: Sequence[PoolCapability],
    sequence: int,
    limits: Optional[LimitSnapshot] = None,
    timeout: int = 60,
    fetch_manifests: bool = True,
    evidence: Optional[List[CommandEvidence]] = None,
    notes: Optional[List[str]] = None,
) -> SchedulerSnapshot:
    """Build a :class:`SchedulerSnapshot` from read-only scheduler queries.

    This run's jobs are separated from external occupancy **by job id** (and by
    job name for a record that never received a job id), so no job is counted
    twice.  A confirmed job absent from ``squeue`` is looked up in ``sacct``; a
    job that appears in neither is refused rather than assumed finished.  Only
    an explicit ``COMPLETED`` plus a verified remote manifest sets
    ``manifest_verified=True``, which is what gates a downstream stage.
    """

    ops = ConnectionOps(connection, timeout=timeout, evidence=evidence)
    notes_out: List[str] = notes if notes is not None else []
    pool_list = tuple(pools)

    records = tuple(state.submissions) if state is not None else ()
    own_job_ids = {record.job_id for record in records if _text(record.job_id)}
    own_job_names: Dict[str, str] = {}
    for record in records:
        if _text(record.job_id):
            continue
        try:
            own_job_names[
                _job_name_for_record(
                    spec=spec, dag=dag, record=record, pools=pool_list, gres=""
                )
            ] = record.submission_key
        except (AdapterRefused, SpecRefused) as exc:
            notes_out.append(f"job name unavailable for {record.submission_key}: {exc}")

    squeue_result = ops.execute(SQUEUE_COMMAND)
    ops.require_ok(squeue_result, what="the read-only squeue query")
    squeue_rows = parse_squeue_output(squeue_result.stdout)

    by_id: Dict[str, SqueueRow] = {}
    for row in squeue_rows:
        if row.job_id in own_job_ids or row.name in own_job_names:
            by_id.setdefault(row.job_id, row)

    missing = sorted(own_job_ids - set(by_id))
    sacct_rows: Dict[str, SacctRow] = {}
    if missing:
        command = _sacct_command(job_ids=missing)
        sacct_result = ops.execute(command)
        ops.require_ok(sacct_result, what="the read-only sacct query")
        for row in parse_sacct_output(sacct_result.stdout, command=command):
            if row.job_id in own_job_ids:
                sacct_rows.setdefault(row.job_id, row)

    tasks: List[ObservedTask] = []
    for record in records:
        job_id = _text(record.job_id)
        if not job_id:
            continue  # an unconfirmed record is never observed
        queue_row = by_id.get(job_id)
        acct_row = sacct_rows.get(job_id)
        if queue_row is not None:
            status, partition = queue_row.state, queue_row.partition
        elif acct_row is not None:
            status, partition = acct_row.state, acct_row.partition
        else:
            raise _spec_refuse(
                "snapshot_invalid",
                f"job {job_id} of submission {record.submission_key!r} appears in "
                "neither squeue nor sacct; an absent answer is never treated as a "
                "finished job. Reconcile the submission before building a snapshot.",
                job_id=job_id,
                submission_key=record.submission_key,
            )
        manifest_verified = False
        if status == "completed" and fetch_manifests:
            manifest_verified = _verify_remote_manifest(
                ops,
                spec=spec,
                dag=dag,
                record=record,
                pools=pool_list,
                notes=notes_out,
            )
        tasks.append(
            ObservedTask(
                task_key=record.task_key,
                attempt_id=record.attempt_id,
                stage=record.stage,
                status=status,
                pool=record.pool or partition,
                error_kind="none",
                manifest_verified=manifest_verified,
                job_id=job_id,
            )
        )

    external_running, external_pending = _external_occupancy(
        squeue_rows, own_ids=sorted(own_job_ids), own_names=sorted(own_job_names)
    )
    base = limits if limits is not None else LimitSnapshot()
    if (
        base.external_running
        or base.external_pending
        or base.external_pool_running
        or base.external_pool_pending
    ):
        raise _spec_refuse(
            "snapshot_invalid",
            "the supplied limits already carry external occupancy; the occupancy of "
            "this snapshot is measured here and must not be supplied twice.",
        )

    return SchedulerSnapshot(
        sequence=int(sequence),
        spec_hash=spec.spec_hash,
        config_hash=spec.config_hash,
        pools=pool_list,
        limits=LimitSnapshot(
            configured_global_cap=base.configured_global_cap,
            configured_pool_caps=dict(base.configured_pool_caps),
            qos_max_running=base.qos_max_running,
            account_max_running=base.account_max_running,
            group_max_running=base.group_max_running,
            external_running=0,
            external_pending=0,
            external_pool_running=external_running,
            external_pool_pending=external_pending,
        ),
        tasks=tuple(tasks),
    )


# ---------------------------------------------------------------------------
# Remote lock
# ---------------------------------------------------------------------------


def _staging_base(work_root: str, spec_hash: str, *, label: str) -> str:
    """Return the per-spec staging directory, refusing an unusable spec hash.

    ``spec_hash`` must be a single safe path token: an empty value would
    collapse the base onto the shared ``fastsurfer/staging`` prefix itself and a
    separator or traversal segment would escape it, so both are refused here
    rather than relying on path normalisation alone.
    """

    token = _text(spec_hash)
    if not token or "/" in token or "\\" in token or token in (".", ".."):
        raise _refuse(
            "adapter_command_rejected",
            f"the spec hash {spec_hash!r} is not a safe single path token; it is never "
            "interpolated into a remote path.",
            label=label,
            value=str(spec_hash),
        )
    root = posixpath.normpath(str(work_root))
    return assert_within_root(
        root,
        posixpath.join(root, STAGING_ROOT_PREFIX, token),
        label=label,
    )


def _lock_paths(work_root: str, spec_hash: str) -> Tuple[str, str, str]:
    """Return ``(base, lock_dir, owner_file)`` for one run spec.

    The lock lives **inside** the per-spec staging directory --
    ``<work_root>/fastsurfer/staging/<spec_hash>/lock`` -- so the whole
    per-spec staging tree is a single cleanup unit that
    :func:`utils.fastsurfer_transfer.cleanup_staging` may remove.  A lock
    release only ever removes the owner file and then ``rmdir``s the lock
    directory; it never runs ``rm -rf``.
    """

    base = _staging_base(work_root, spec_hash, label="run work root")
    lock_dir = assert_within_root(
        base, posixpath.join(base, "lock"), label="run lock directory"
    )
    owner_file = assert_within_root(
        lock_dir, posixpath.join(lock_dir, "owner.json"), label="lock owner file"
    )
    return base, lock_dir, owner_file


def _owner_document(
    *, owner_token: str, hostname: str, submission_key: str, now: str
) -> Dict[str, Any]:
    return {
        "owner_token": owner_token,
        "hostname": hostname,
        "pid": os.getpid(),
        "timestamp": now,
        "submission_key": submission_key,
    }


def _read_owner(ops: ConnectionOps, owner_file: str) -> Optional[Mapping[str, Any]]:
    text = ops.read_file(owner_file, operation="read remote lock owner")
    if text is None:
        return None
    try:
        document = json.loads(text)
    except (TypeError, ValueError):
        return None
    return document if isinstance(document, Mapping) else None


def _acquire_remote_lock(
    ops: ConnectionOps,
    *,
    work_root: str,
    spec_hash: str,
    hostname: str,
    submission_key: str,
    now: str,
) -> Tuple[str, str, str, Dict[str, Any]]:
    """Acquire the per-run-spec remote lock and write its owner document."""

    base, lock_dir, owner_file = _lock_paths(work_root, spec_hash)
    ops.mkdir_p(base, operation="create run work root")
    result = ops.execute(f"mkdir -- {_quote(lock_dir)}")
    if not result.ok:
        owner = _read_owner(ops, owner_file)
        raise _refuse(
            "adapter_remote_lock_held",
            "another controller holds the remote lock directory for this run spec; "
            "nothing was written locally and nothing was submitted.",
            path=lock_dir,
            exit_code=result.exit_code,
            owner=dict(owner) if owner else {"unreadable": True},
        )
    owner_token = uuid.uuid4().hex
    document = _owner_document(
        owner_token=owner_token,
        hostname=hostname,
        submission_key=submission_key,
        now=now,
    )
    payload = json.dumps(document, sort_keys=True)
    ops.write_file(payload, owner_file, operation="write remote lock owner")
    remote_sha = ops.remote_sha256(owner_file, operation="verify remote lock owner")
    if remote_sha != sha256_text(payload):
        raise _refuse(
            "adapter_remote_hash_mismatch",
            "the remote lock owner document hashes "
            f"{remote_sha!r}, not the written {sha256_text(payload)!r}.",
            path=owner_file,
        )
    return lock_dir, owner_file, owner_token, document


def _append_lock_release_warning(
    notes: List[str],
    *,
    lock_dir: str,
    owner_file: str,
    stage: str,
    exit_code: Optional[int],
    owner_removed: Optional[bool],
    reason: str = "",
) -> None:
    """Record a structured warning when a lock release leaves the lock behind."""

    warning = {
        "warning": "remote_lock_release_failed",
        "lock_dir": lock_dir,
        "owner_file": owner_file,
        "stage": stage,
        "exit_code": exit_code,
        "lock_still_present": True,
        "owner_document_removed": owner_removed,
    }
    if reason:
        warning["reason"] = reason
    notes.append(
        "lock_release_warning: "
        + json.dumps(warning, sort_keys=True)
        + f"; the remote lock at {lock_dir} is still present and was left for the "
        "explicit release API."
    )


def _release_own_lock(
    ops: ConnectionOps, *, lock_dir: str, owner_file: str, owner_token: str, notes: List[str]
) -> None:
    """Release a lock this process owns.  Never removes anything else.

    Every exit code is checked.  If the owner removal or ``rmdir`` fails, a
    structured warning is appended to ``notes`` (returned as outcome
    diagnostics) and the lock is never reported as released.
    """

    owner = _read_owner(ops, owner_file)
    if owner is None or _text(owner.get("owner_token")) != owner_token:
        notes.append(
            f"the remote lock at {lock_dir} is no longer owned by this controller; it "
            "was left in place for the explicit release API."
        )
        return
    try:
        removed = ops.execute(f"rm -- {_quote(owner_file)}")
        if not removed.ok:
            _append_lock_release_warning(
                notes,
                lock_dir=lock_dir,
                owner_file=owner_file,
                stage="remove_owner",
                exit_code=removed.exit_code,
                owner_removed=False,
                reason=f"rm exited with status {removed.exit_code}",
            )
            return
        rmdir_result = ops.execute(f"rmdir -- {_quote(lock_dir)}")
        if not rmdir_result.ok:
            _append_lock_release_warning(
                notes,
                lock_dir=lock_dir,
                owner_file=owner_file,
                stage="rmdir",
                exit_code=rmdir_result.exit_code,
                owner_removed=True,
                reason=f"rmdir exited with status {rmdir_result.exit_code}",
            )
            return
    except (AdapterRefused, TransportError) as exc:
        _append_lock_release_warning(
            notes,
            lock_dir=lock_dir,
            owner_file=owner_file,
            stage="exception",
            exit_code=None,
            owner_removed=None,
            reason=str(exc),
        )


def release_stale_remote_lock(
    connection: Any,
    *,
    lock_path: str,
    expected_owner_token: str,
    approval_id: str,
    timeout: int = 60,
    evidence: Optional[List[CommandEvidence]] = None,
) -> Dict[str, Any]:
    """Release a remote run lock left behind by a dead controller.

    An approval id is always required.  When an owner document exists it must
    carry exactly ``expected_owner_token``; the owner file is removed and the
    directory is then removed with ``rmdir``.  When **no** owner document
    exists, only ``rmdir`` is attempted -- which is safe because ``rmdir``
    refuses a non-empty directory, so a lock that still holds a file is never
    removed.  Every exit code is checked: a failed removal is reported as a
    refusal that names the lock as still present, never as a silent success.
    This never runs ``rm -rf`` on a lock directory.
    """

    ops = ConnectionOps(connection, timeout=timeout, evidence=evidence)
    lock_dir = posixpath.normpath(str(lock_path))
    owner_file = posixpath.join(lock_dir, "owner.json")
    if not _text(approval_id):
        raise _refuse(
            "adapter_release_approval_missing",
            "releasing a stale remote lock requires an explicit approval id.",
            path=lock_dir,
        )
    owner = _read_owner(ops, owner_file)
    if owner is not None:
        if _text(owner.get("owner_token")) != _text(expected_owner_token):
            raise _refuse(
                "adapter_lock_owner_mismatch",
                "the owner token does not match the recorded owner; nothing was "
                "removed.",
                path=owner_file,
                recorded=dict(owner),
            )
        removed = ops.execute(f"rm -- {_quote(owner_file)}")
        if not removed.ok:
            raise _refuse(
                "adapter_lock_release_failed",
                f"removing the lock owner file exited with status "
                f"{removed.exit_code}; the lock at {lock_dir} is still present.",
                path=owner_file,
                exit_code=removed.exit_code,
                lock_still_present=True,
            )
    rmdir_result = ops.execute(f"rmdir -- {_quote(lock_dir)}")
    if not rmdir_result.ok:
        raise _refuse(
            "adapter_lock_release_failed",
            f"rmdir exited with status {rmdir_result.exit_code}; the lock at "
            f"{lock_dir} is still present.",
            path=lock_dir,
            exit_code=rmdir_result.exit_code,
            lock_still_present=True,
        )
    return {
        "path": lock_dir,
        "owner": dict(owner) if owner is not None else None,
        "owner_document_present": owner is not None,
        "approval_id": _text(approval_id),
        "released": True,
    }


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubmissionOutcome:
    """The outcome of one :func:`submit_action` call."""

    submission_key: str
    action_key: str
    phase: str
    job_id: str = ""
    job_name: str = ""
    script_path: str = ""
    script_sha256: str = ""
    dry_run: bool = False
    commands: Tuple[str, ...] = ()
    evidence: Tuple[CommandEvidence, ...] = ()
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "submission_key": self.submission_key,
            "action_key": self.action_key,
            "phase": self.phase,
            "job_id": self.job_id,
            "job_name": self.job_name,
            "script_path": self.script_path,
            "script_sha256": self.script_sha256,
            "dry_run": self.dry_run,
            "commands": list(self.commands),
            "evidence": [item.to_dict() for item in self.evidence],
            "notes": list(self.notes),
        }


def _process_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PROCESS_LOCKS[key] = lock
        return lock


def _staging_paths(work_root: str, spec_hash: str, action_key: str) -> Tuple[str, str, str]:
    """Return ``(base, final, temporary)`` for one staged action script.

    The staged script lives at
    ``<work_root>/fastsurfer/staging/<spec_hash>/<action_key>.sh`` -- the same
    per-spec staging directory that holds the run lock and that
    :func:`utils.fastsurfer_transfer.cleanup_staging` is allowed to remove.
    """

    base = _staging_base(work_root, spec_hash, label="staging root")
    final = assert_within_root(
        base, posixpath.join(base, f"{action_key}.sh"), label="staging script"
    )
    temporary = assert_within_root(
        base, posixpath.join(base, f"{action_key}.sh.tmp"), label="staging temp"
    )
    return base, final, temporary


def _meta_path(state_path: Path) -> Path:
    return state_path.with_name(state_path.name + ".submit-meta.json")


def _read_submit_meta(state_path: Path) -> Dict[str, Any]:
    path = _meta_path(state_path)
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


def _write_submit_meta(state_path: Path, submission_key: str, planned_at: str) -> None:
    document = _read_submit_meta(state_path)
    document[submission_key] = {"planned_at": planned_at}
    atomic_write_json(_meta_path(state_path), document)


def _read_state_or_none(path: Path) -> Optional[SchedulerState]:
    try:
        return load_state(path)
    except SpecRefused as exc:
        if any(item.code == "state_invalid" for item in exc.refusals):
            return None
        raise


def _assert_state_binding(state: SchedulerState, spec: FastSurferSpec) -> None:
    if state.spec_hash and state.spec_hash != spec.spec_hash:
        raise _spec_refuse(
            "stale_state",
            "the persisted state belongs to a different spec. The session roster is "
            "immutable for the lifetime of a spec and of its state: build a NEW spec "
            "and a NEW run state instead of submitting into this one.",
            state_spec_hash=state.spec_hash,
            spec_hash=spec.spec_hash,
            recorded_task_keys=sorted({record.task_key for record in state.submissions}),
        )
    if state.config_hash and state.config_hash != spec.config_hash:
        raise _spec_refuse(
            "stale_state",
            "the persisted state was created with a different configuration; the "
            "configuration is immutable for the lifetime of a run.",
            state_config_hash=state.config_hash,
            config_hash=spec.config_hash,
        )


def _parse_sbatch(stdout: str) -> Optional[str]:
    for line in str(stdout).splitlines():
        match = _SBATCH_RE.match(line.strip())
        if match:
            return match.group("job")
    return None


def _void_pre_sbatch(
    *,
    state_path: Path,
    state: SchedulerState,
    submission_key: str,
    state_hash: str,
    approval_id: str,
    reason: str,
    notes: List[str],
) -> None:
    """Void a planned record for a failure that provably happened before sbatch."""

    result = reconcile_unconfirmed(
        state=state,
        submission_key=submission_key,
        evidence=ReconcileEvidence(kind="proven_absent", approval_id=approval_id),
        expected_state_hash=state_hash,
    )
    save_state(path=state_path, state=result.state, expected_state_hash=state_hash)
    notes.append(f"the planned record was voided before sbatch: {reason}")


def submit_action(
    connection: Any,
    *,
    state_path: Any,
    action: SubmissionAction,
    spec: FastSurferSpec,
    dag: StageDag,
    sequence: int,
    work_root: str,
    approval_id: str = "",
    hostname: str = "",
    now: str = "",
    timeout: int = 60,
    dry_run: bool = False,
    evidence: Optional[List[CommandEvidence]] = None,
    notes: Optional[List[str]] = None,
) -> SubmissionOutcome:
    """Submit one action in two phases, under a remote run lock.

    Order of operations:

    1. the script is rendered (pure, no side effect);
    2. the **remote** run lock is acquired and its owner document written and
       hash-verified -- a held lock writes no local state at all;
    3. ``begin_submission`` + ``save_state`` record the planned submission;
    4. the script is written to a staging path confined to the work root, its
       remote SHA-256 is verified and it is renamed atomically, and the remote
       SLURM log directory (``task.log_dir``, the parent of the rendered
       ``--output`` / ``--error`` paths) is created -- SLURM opens those files
       before it runs the batch script, so a missing directory would fail the
       job only after ``sbatch`` had already accepted it;
    5. ``sbatch`` runs and an exact ``Submitted batch job <digits>`` line marks
       the record submitted.

    A failure in step 4 -- where ``sbatch`` was provably never called -- voids
    the planned record so the same operator may retry with a **new attempt id**.
    ``dry_run=True`` returns before any of this and makes zero remote calls, so
    it never creates the log directory either.
    A timeout or an unparsable ``sbatch`` answer in step 5 leaves the record
    ``uncertain`` and raises :class:`ReconciliationRequired`; nothing is
    resubmitted.

    A hung ``sbatch`` cannot be detected here: ``HPCConnection.execute`` waits
    for the remote exit status, so a command that never returns blocks until the
    transport gives up.  Reconciliation through ``squeue`` / ``sacct`` is the
    only way to learn what the scheduler did.
    """

    target = Path(state_path)
    notes_out: List[str] = notes if notes is not None else []
    effective_approval = _text(approval_id) or _text(action.approval_id)
    if not effective_approval:
        raise _refuse(
            "adapter_submission_approval_missing",
            "a submission requires an explicit approval id; it is also the approval "
            "that authorises voiding a pre-sbatch failure.",
            submission_key=action.submission_key,
        )

    task = _task_for_record(dag, action.task_key, action.attempt_id)
    script = render_action_script(spec=spec, action=action, task=task)
    job_name = extract_job_name(script)
    script_sha = sha256_text(script)
    base, final_path, temporary_path = _staging_paths(
        work_root, spec.spec_hash, action.action_key
    )

    if dry_run:
        return SubmissionOutcome(
            submission_key=action.submission_key,
            action_key=action.action_key,
            phase="dry_run",
            job_name=job_name,
            script_path=final_path,
            script_sha256=script_sha,
            dry_run=True,
            commands=(
                f"mkdir -p -- {_quote(base)}",
                f"write {temporary_path}",
                f"sha256sum -- {_quote(temporary_path)}",
                f"mv -f -- {_quote(temporary_path)} {_quote(final_path)}",
                f"sbatch {_quote(final_path)}",
            ),
        )

    ops = ConnectionOps(connection, timeout=timeout, evidence=evidence)
    planned_at = _text(now)
    lock_path = target.with_name(target.name + ".submit.lock")
    with _process_lock(target):
        with file_lock(lock_path):
            lock_dir, owner_file, owner_token, _owner = _acquire_remote_lock(
                ops,
                work_root=work_root,
                spec_hash=spec.spec_hash,
                hostname=_text(hostname),
                submission_key=action.submission_key,
                now=planned_at,
            )
            outcome: Optional[SubmissionOutcome] = None
            try:
                outcome = _submit_locked(
                    ops,
                    target=target,
                    action=action,
                    spec=spec,
                    task=task,
                    state_path=target,
                    sequence=sequence,
                    base=base,
                    final_path=final_path,
                    temporary_path=temporary_path,
                    script=script,
                    script_sha=script_sha,
                    job_name=job_name,
                    approval_id=effective_approval,
                    planned_at=planned_at,
                    notes=notes_out,
                )
            finally:
                _release_own_lock(
                    ops,
                    lock_dir=lock_dir,
                    owner_file=owner_file,
                    owner_token=owner_token,
                    notes=notes_out,
                )
            return replace(
                outcome,
                evidence=tuple(ops.evidence),
                notes=tuple(notes_out),
            )


def _submit_locked(
    ops: ConnectionOps,
    *,
    target: Path,
    action: SubmissionAction,
    spec: FastSurferSpec,
    task: StageTask,
    state_path: Path,
    sequence: int,
    base: str,
    final_path: str,
    temporary_path: str,
    script: str,
    script_sha: str,
    job_name: str,
    approval_id: str,
    planned_at: str,
    notes: List[str],
) -> SubmissionOutcome:
    existing = _read_state_or_none(state_path)
    if existing is None:
        state = new_state(spec_hash=spec.spec_hash, config_hash=spec.config_hash)
        disk_expected = ""
    else:
        state = existing
        disk_expected = existing.state_hash
        _assert_state_binding(state, spec)

    recorded = state.submission(action.submission_key)
    if recorded is not None:
        raise _spec_refuse(
            "duplicate_submission",
            f"submission {action.submission_key!r} already exists in phase "
            f"{recorded.phase!r}"
            + (f" with job id {recorded.job_id!r}" if recorded.job_id else "")
            + "; a submission is never repeated. Reconcile an uncertain record, or "
            "create a new attempt with a new attempt id and an explicit approval id.",
            submission_key=action.submission_key,
            phase=recorded.phase,
            job_id=recorded.job_id,
        )

    result = begin_submission(
        state=state,
        action=action,
        sequence=int(sequence),
        expected_state_hash=state.state_hash,
    )
    saved_hash = save_state(
        path=state_path, state=result.state, expected_state_hash=disk_expected
    )
    state = result.state

    try:
        # The plan timestamp is part of the pre-sbatch bookkeeping: a failure
        # here must void the planned record exactly like a staging failure, so
        # the operator may retry with a new attempt id.
        _write_submit_meta(state_path, action.submission_key, planned_at)
        ops.mkdir_p(base, operation="create staging root")
        ops.write_file(script, temporary_path, operation="write rendered script")
        remote_sha = ops.remote_sha256(
            temporary_path, operation="verify rendered script"
        )
        if remote_sha != script_sha:
            raise _refuse(
                "adapter_remote_hash_mismatch",
                f"the remotely written script hashes {remote_sha!r}, not the rendered "
                f"{script_sha!r}; sbatch was not called.",
                path=temporary_path,
                expected=script_sha,
                actual=remote_sha,
            )
        move = ops.execute(
            f"mv -f -- {_quote(temporary_path)} {_quote(final_path)}"
        )
        ops.require_ok(move, what="the atomic rename of the staging script")
        # SLURM opens --output / --error before it runs the batch script, so the
        # log directory must already exist on the remote side; otherwise sbatch
        # accepts the job and the job then fails to start.  This is still inside
        # the pre-sbatch block, so a failure here voids the planned record and
        # releases the remote lock exactly like a staging failure.
        ops.mkdir_p(task.log_dir, operation="create remote SLURM log directory")
    except Exception as exc:  # noqa: BLE001 - re-raised after voiding
        # Nothing in this block can have called sbatch, so the planned record
        # must not block a retry with a new attempt id.  The original error is
        # re-raised unchanged after the record is voided.
        _void_pre_sbatch(
            state_path=state_path,
            state=state,
            submission_key=action.submission_key,
            state_hash=saved_hash,
            approval_id=approval_id,
            reason=str(exc),
            notes=notes,
        )
        raise

    try:
        sbatch = ops.execute(f"sbatch {_quote(final_path)}")
    except TransportError as exc:
        _record_uncertain(state_path, state, action.submission_key, saved_hash)
        raise ReconciliationRequired(
            "sbatch did not return: the submission is recorded as uncertain and must "
            "be reconciled by an operator through squeue / sacct. Nothing was marked "
            "failed, nothing was voided and nothing was resubmitted. A hung sbatch "
            "cannot be detected here because HPCConnection.execute waits for the "
            "remote exit status.",
            submission_key=action.submission_key,
            action_key=action.action_key,
            job_name=job_name,
            cause=str(exc),
        ) from exc

    job_id = _parse_sbatch(sbatch.stdout)
    if job_id is None or not sbatch.ok:
        _record_uncertain(state_path, state, action.submission_key, saved_hash)
        raise ReconciliationRequired(
            "sbatch returned no parsable 'Submitted batch job <id>' line; the "
            "submission is recorded as uncertain and must be reconciled by an operator "
            "through squeue / sacct. Nothing was resubmitted.",
            submission_key=action.submission_key,
            action_key=action.action_key,
            job_name=job_name,
            stdout=sbatch.stdout,
            stderr=sbatch.stderr,
            exit_code=sbatch.exit_code,
        )

    marked = mark_submitted(
        state=state,
        submission_key=action.submission_key,
        job_id=job_id,
        expected_state_hash=state.state_hash,
    )
    try:
        save_state(
            path=state_path, state=marked.state, expected_state_hash=state.state_hash
        )
    except SpecRefused as exc:
        raise ReconciliationRequired(
            f"sbatch returned job {job_id} but the state document changed before the "
            "submitted phase could be recorded; the record stays planned and must be "
            "reconciled.",
            submission_key=action.submission_key,
            action_key=action.action_key,
            job_name=job_name,
            job_id=job_id,
            cause=str(exc),
        ) from exc

    return SubmissionOutcome(
        submission_key=action.submission_key,
        action_key=action.action_key,
        phase="submitted",
        job_id=job_id,
        job_name=job_name,
        script_path=final_path,
        script_sha256=script_sha,
        commands=(f"sbatch {_quote(final_path)}",),
        evidence=tuple(ops.evidence),
        notes=tuple(notes),
    )


def _record_uncertain(
    path: Path, state: SchedulerState, submission_key: str, state_hash: str
) -> None:
    result = reconcile_unconfirmed(
        state=state,
        submission_key=submission_key,
        evidence=ReconcileEvidence(kind="unknown"),
        expected_state_hash=state_hash,
    )
    save_state(path=path, state=result.state, expected_state_hash=state_hash)


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReconcileOutcome:
    """The outcome of one operator reconciliation."""

    submission_key: str
    kind: str
    job_id: str = ""
    job_name: str = ""
    phase: str = ""
    plan_timestamp: str = ""
    sacct_starttime: str = ""
    window: str = ""
    evidence: Tuple[CommandEvidence, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "submission_key": self.submission_key,
            "kind": self.kind,
            "job_id": self.job_id,
            "job_name": self.job_name,
            "phase": self.phase,
            "plan_timestamp": self.plan_timestamp,
            "sacct_starttime": self.sacct_starttime,
            "window": self.window,
            "evidence": [item.to_dict() for item in self.evidence],
        }


def _resolve_starttime(
    *, state_path: Path, submission_key: str, override: str
) -> str:
    """Return the recorded plan timestamp, or the documented epoch fallback."""

    if _text(override):
        candidate = _text(override)
    else:
        meta = _read_submit_meta(state_path).get(submission_key) or {}
        candidate = _text(meta.get("planned_at"))
    if not candidate:
        return DEFAULT_SACCT_STARTTIME
    if not _STARTTIME_RE.match(candidate):
        raise _refuse(
            "adapter_reconcile_window_invalid",
            f"the recorded plan timestamp {candidate!r} is not an ISO "
            "'YYYY-MM-DDTHH:MM:SS' value; the sacct window is never guessed.",
            submission_key=submission_key,
            value=candidate,
        )
    return candidate


def _widen_starttime(starttime: str, *, margin_hours: int) -> str:
    """Move *starttime* backwards by *margin_hours* to absorb clock skew.

    The controller clock and the cluster clock are not assumed to agree, so a
    job that was submitted a moment before the recorded plan timestamp must
    still be inside the ``sacct`` window.
    """

    if margin_hours < 0:
        raise _refuse(
            "adapter_reconcile_window_invalid",
            "the reconciliation window margin must not be negative.",
            margin_hours=margin_hours,
        )
    if not _STARTTIME_RE.match(starttime):
        raise _refuse(
            "adapter_reconcile_window_invalid",
            f"the window start {starttime!r} is not an ISO "
            "'YYYY-MM-DDTHH:MM:SS' value.",
            value=starttime,
        )
    moment = datetime.strptime(starttime, "%Y-%m-%dT%H:%M:%S") - timedelta(
        hours=int(margin_hours)
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def reconcile_submission(
    connection: Any,
    *,
    state_path: Any,
    spec: FastSurferSpec,
    dag: StageDag,
    submission_key: str,
    pools: Sequence[PoolCapability] = (),
    gres: str = "",
    operator_decision: str = "",
    approval_id: str = "",
    starttime: str = "",
    window_margin_hours: int = DEFAULT_WINDOW_MARGIN_HOURS,
    timeout: int = 60,
    evidence: Optional[List[CommandEvidence]] = None,
) -> ReconcileOutcome:
    """Reconcile a submission that never returned a confirmed job id.

    The lookup is by the **unique remote job name** of that submission and is
    windowed with ``sacct -X -S <plan timestamp>``: the start time comes from
    the local plan record, so a job submitted before midnight is never lost to
    a default-midnight window.  A failed query is a command failure and is
    never read as "no job exists".  A single match marks the record submitted;
    several matches are ambiguous and are refused.  With no match, only an
    explicit ``proven_absent`` operator decision **plus** an approval id voids
    the record; anything else leaves it ``uncertain``.  No path here submits
    anything.
    """

    target = Path(state_path)
    ops = ConnectionOps(connection, timeout=timeout, evidence=evidence)
    state = load_state(target)
    record = state.submission(submission_key)
    if record is None:
        raise _refuse(
            "adapter_submission_missing",
            f"no submission record exists for {submission_key!r}.",
            submission_key=submission_key,
        )
    job_name = _job_name_for_record(
        spec=spec, dag=dag, record=record, pools=tuple(pools), gres=gres
    )
    token = _safe_token(job_name, label="job name")
    plan_timestamp = _resolve_starttime(
        state_path=target, submission_key=submission_key, override=starttime
    )
    resolved_start = (
        plan_timestamp
        if plan_timestamp == DEFAULT_SACCT_STARTTIME
        else _widen_starttime(
            plan_timestamp, margin_hours=int(window_margin_hours)
        )
    )
    window = f"{resolved_start}..now"

    queue_command = f"{SQUEUE_COMMAND} --name={_quote(token)}"
    queue_result = ops.execute(queue_command)
    ops.require_ok(queue_result, what="the read-only squeue name query")

    found: Dict[str, str] = {}
    for row in parse_squeue_output(queue_result.stdout, command=queue_command):
        if row.name == job_name:
            found.setdefault(row.job_id, row.state)

    sacct_command = _sacct_command(name=token, starttime=resolved_start)
    sacct_result = ops.execute(sacct_command)
    ops.require_ok(sacct_result, what="the read-only sacct name query")
    for row in parse_sacct_output(sacct_result.stdout, command=sacct_command):
        if row.name == job_name:
            found.setdefault(row.job_id, row.state)

    if _text(record.job_id):
        id_command = _sacct_command(job_ids=[record.job_id], starttime=resolved_start)
        id_result = ops.execute(id_command)
        ops.require_ok(id_result, what="the read-only sacct job-id query")
        for row in parse_sacct_output(id_result.stdout, command=id_command):
            if row.job_id == record.job_id:
                found.setdefault(row.job_id, row.state)

    if len(found) > 1:
        raise _refuse(
            "adapter_reconcile_ambiguous",
            f"{len(found)} jobs carry the name {job_name!r}; an ambiguous "
            "reconciliation is refused and nothing is resubmitted.",
            job_name=job_name,
            job_ids=sorted(found),
        )

    if len(found) == 1:
        job_id = next(iter(found))
        result = reconcile_unconfirmed(
            state=state,
            submission_key=submission_key,
            evidence=ReconcileEvidence(kind="found", job_id=job_id),
            expected_state_hash=state.state_hash,
        )
        save_state(path=target, state=result.state, expected_state_hash=state.state_hash)
        return ReconcileOutcome(
            submission_key=submission_key,
            kind="found",
            job_id=job_id,
            job_name=job_name,
            phase="submitted",
            plan_timestamp=plan_timestamp,
            sacct_starttime=resolved_start,
            window=window,
            evidence=tuple(ops.evidence),
        )

    if operator_decision == "proven_absent":
        if not _text(approval_id):
            raise _refuse(
                "adapter_release_approval_missing",
                "a 'proven_absent' reconciliation requires an explicit operator "
                "approval id.",
                submission_key=submission_key,
            )
        result = reconcile_unconfirmed(
            state=state,
            submission_key=submission_key,
            evidence=ReconcileEvidence(
                kind="proven_absent", approval_id=_text(approval_id)
            ),
            expected_state_hash=state.state_hash,
        )
        save_state(path=target, state=result.state, expected_state_hash=state.state_hash)
        return ReconcileOutcome(
            submission_key=submission_key,
            kind="proven_absent",
            job_name=job_name,
            phase="voided",
            plan_timestamp=plan_timestamp,
            sacct_starttime=resolved_start,
            window=window,
            evidence=tuple(ops.evidence),
        )

    result = reconcile_unconfirmed(
        state=state,
        submission_key=submission_key,
        evidence=ReconcileEvidence(kind="unknown"),
        expected_state_hash=state.state_hash,
    )
    save_state(path=target, state=result.state, expected_state_hash=state.state_hash)
    return ReconcileOutcome(
        submission_key=submission_key,
        kind="unknown",
        job_name=job_name,
        phase="uncertain",
        plan_timestamp=plan_timestamp,
        sacct_starttime=resolved_start,
        window=window,
        evidence=tuple(ops.evidence),
    )
