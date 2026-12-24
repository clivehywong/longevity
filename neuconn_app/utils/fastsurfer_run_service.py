"""Run-level service layer for the adaptive FastSurfer ACT-HSVS workflow.

Stage 2b-i of the HPC-WORKFLOW lane.  Pure Python plus the stage-1 / stage-2a
modules and the three sibling service modules; ``streamlit``, ``paramiko`` and
``utils.hpc`` are never imported.  A connection object is only ever received as
an argument from the caller.

What this module owns
---------------------
* the project-level stores under ``<project.root>/.neuconn/fastsurfer/``:
  ``image_target.json``, ``capability_evidence.json`` and ``pool_inventory.json``
  plus their append-only ``*_history.jsonl`` siblings;
* the per-run directory ``<project.root>/.neuconn/fastsurfer/runs/<spec_hash>/``
  with ``spec.json``, ``state.json``, ``run_meta.json`` and the hash-chained
  ``actions.jsonl`` audit log;
* spec and DAG building, observation-only polling, approved submission,
  reconciliation, remote lock release, remote QC, verified download and staging
  cleanup.

Controller ordering
-------------------
``fastsurfer_state.apply_decision`` records **every** action of a decision as
``planned``, while ``fastsurfer_hpc_adapter.submit_action`` refuses a task that
already has a submission record and performs its own two-phase
``begin_submission`` -> ``sbatch`` -> ``mark_submitted``.  A poll therefore
merges observations with an **observation-only** decision (``actions=()``) and
never creates a ``planned`` record; a submission goes through
``submit_approved_action``, which always builds an ``intent="execute"`` DAG and
only submits an action that ``plan_submissions`` recommended verbatim.

Fail-closed rules
-----------------
* A poll that raises (``snapshot_invalid`` and friends) writes nothing locally.
* ``submit_approved_action`` refuses an action that is not exactly the action
  ``plan_submissions`` recommended, refuses while a cleanup is in progress, and
  re-checks the per-session input approvals before ``sbatch``.
* A corrupt ``actions.jsonl`` chain refuses the whole run; nothing is skipped.
* A dry run makes zero remote calls and zero local writes.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_approvals import (
    MIN_REASON_LENGTH,
    ServiceRefusal,
    current_state,
    hash_payload,
    refuse,
    require_current_input_approvals,
    resolve_admin_actor,
    resolve_approval_actor,
    utc_now_iso,
)
from .fastsurfer_cohort_view import (
    enumerate_session_t1,
    identity_evidence_for_session,
)
from .fastsurfer_hpc_adapter import (
    ConnectionOps,
    InventorySnapshot,
    ReconcileOutcome,
    SubmissionOutcome,
    build_scheduler_snapshot,
    reconcile_submission,
    release_stale_remote_lock,
    submit_action,
)
from .fastsurfer_qc import QcReport, evaluate_fastsurfer_qc
from .fastsurfer_scheduler import (
    LimitSnapshot,
    SchedulerDecision,
    SchedulerSnapshot,
    SubmissionAction,
    plan_submissions,
    render_action_script,
)
from .fastsurfer_slurm import (
    STAGE_SEG,
    STAGE_SURF,
    AttemptRecord,
    StageDag,
    StageTask,
    build_stage_dag,
)
from .fastsurfer_spec import (
    EVIDENCE_RECORDED,
    EVIDENCE_SYNTHETIC,
    INTENT_EXECUTE,
    INTENT_PLAN,
    CapabilityEvidenceSet,
    FastSurferSpec,
    ImageCapabilityEvidence,
    PoolCapability,
    T1Input,
    normalize_session_label,
    normalize_subject_label,
)
from .fastsurfer_state import (
    SchedulerState,
    TransitionResult,
    apply_decision,
    load_state,
    new_state,
    save_state,
)
from .fastsurfer_t1 import PREP_WORK_PREFIX, prep_bids_root_for, prep_work_dir
from .fastsurfer_t1_runner import expand_remote_path
from .fastsurfer_transfer import (
    CleanupRequest,
    CleanupResult,
    DownloadResult,
    build_download_request,
    cleanup_staging,
    download_and_verify,
    find_dag_task,
    make_rsync_download_runner,
)
from .fastsurfer_workflow import (
    CohortInventory,
    ImageMetadata,
    assert_same_roster,
    build_fastsurfer_spec,
    build_image_pin,
    roster_session_keys,
)
from .paths import atomic_write_json, file_lock

__all__ = [
    "RUN_META_SCHEMA_VERSION",
    "ACTION_LOG_SCHEMA_VERSION",
    "LoadedRun",
    "PollResult",
    "runs_root",
    "project_state_root",
    "image_target_path",
    "record_image_target",
    "load_image_target",
    "capability_evidence_path",
    "load_capability_evidence",
    "record_capability_evidence",
    "pool_inventory_path",
    "record_pool_inventory",
    "load_pool_inventory",
    "load_pool_inventory_models",
    "caps_limit_snapshot",
    "create_run",
    "load_run",
    "list_runs",
    "save_run_meta",
    "append_action_event",
    "read_action_events",
    "verify_action_log",
    "build_run_spec",
    "build_run_dag",
    "register_retry_attempt",
    "merge_observations_only",
    "poll_run",
    "preview_action_script",
    "submit_approved_action",
    "reconcile_run_submission",
    "read_remote_lock_owner",
    "release_run_remote_lock",
    "evaluate_remote_task_qc",
    "default_local_download_root",
    "download_task_outputs",
    "build_cleanup_request",
    "preview_cleanup",
    "execute_cleanup",
    "clear_stuck_cleaning_flag",
]

#: Schema version of ``run_meta.json``.
RUN_META_SCHEMA_VERSION = 1

#: Schema version of one ``actions.jsonl`` event.
ACTION_LOG_SCHEMA_VERSION = 1

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ACTION_EVENT_FIELDS: Tuple[str, ...] = (
    "schema_version",
    "event_id",
    "timestamp",
    "spec_hash",
    "action",
    "actor",
    "role",
    "approval_id",
    "reason",
    "details",
    "prev_hash",
    "event_hash",
)


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _require_mapping(value: Any, *, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise refuse(
            "service_input_invalid",
            f"{label} must be a mapping, not {type(value).__name__}.",
            label=label,
        )
    return value


def _require_sequence(value: Any, *, label: str) -> Tuple[Any, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise refuse(
            "service_input_invalid",
            f"{label} must be a sequence, not {type(value).__name__}.",
            label=label,
        )
    return tuple(value)


def _require_sha256(value: Any, *, label: str) -> str:
    text = _text(value).lower()
    if not _SHA256_RE.match(text):
        raise refuse(
            "service_input_invalid",
            f"{label} must be a lowercase 64-character SHA-256 hex digest.",
            label=label,
            value=str(value),
        )
    return text


def _require_reason(value: Any, *, label: str = "reason") -> str:
    text = _text(value)
    if len(text) < MIN_REASON_LENGTH:
        raise refuse(
            "approval_reason_too_short",
            f"{label} must document at least {MIN_REASON_LENGTH} characters "
            f"(got {len(text)}).",
            label=label,
            length=len(text),
        )
    return text


def _optional_int(value: Any, *, label: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise refuse(
            "service_input_invalid", f"{label} must be an integer or null.", label=label
        )
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise refuse(
            "service_input_invalid",
            f"{label} must be an integer or null.",
            label=label,
            value=str(value),
        ) from exc


def _int_mapping(value: Any, *, label: str) -> Dict[str, int]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise refuse("service_input_invalid", f"{label} must be a mapping.", label=label)
    result: Dict[str, int] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise refuse(
                "service_input_invalid", f"{label} keys must be strings.", label=label
            )
        parsed = _optional_int(item, label=f"{label}.{key}")
        result[key] = 0 if parsed is None else parsed
    return result


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:  # pragma: no cover - best effort on exotic file systems
        pass


def _plan_timestamp(value: Any) -> str:
    """Return a SLURM-compatible ``YYYY-MM-DDTHH:MM:SS`` UTC timestamp.

    The adapter stores this value verbatim and later requires exactly that
    shape when it widens the reconciliation window, so a timestamp with an
    explicit offset is normalised here rather than rejected there.
    """

    text = _text(value)
    if not text:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        moment = datetime.fromisoformat(candidate)
    except (TypeError, ValueError) as exc:
        raise refuse(
            "service_input_invalid",
            f"the timestamp {value!r} is not an ISO-8601 value.",
            value=str(value),
        ) from exc
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def _project_id(project: Any) -> str:
    project_id = _text(getattr(project, "id", ""))
    if not project_id:
        raise refuse(
            "service_input_invalid",
            "the project exposes no id, so no approval actor can be resolved.",
        )
    return project_id


def project_state_root(project: Any) -> Path:
    """``<project.root>/.neuconn/fastsurfer`` (never created here)."""

    root = getattr(project, "root", None)
    if not root:
        raise refuse(
            "service_input_invalid",
            "the project exposes no root, so no run state can be located.",
        )
    return Path(root) / ".neuconn" / "fastsurfer"


def _read_json_document(path: Path, *, code: str, label: str) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise refuse(
            code, f"the {label} at {path} could not be read: {exc}.", path=str(path)
        ) from exc
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise refuse(
            code, f"the {label} at {path} is not valid JSON: {exc}.", path=str(path)
        ) from exc


def _append_history(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    line = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with file_lock(path.with_name(path.name + ".lock")):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    _chmod(path, 0o600)


# ---------------------------------------------------------------------------
# Image target store
# ---------------------------------------------------------------------------


def image_target_path(project: Any) -> Path:
    return project_state_root(project) / "image_target.json"


def _image_target_history_path(project: Any) -> Path:
    return project_state_root(project) / "image_target_history.jsonl"


def record_image_target(
    project: Any,
    *,
    sif_path: str,
    sif_sha256: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    config: Mapping[str, Any],
    now: str = "",
) -> Dict[str, Any]:
    """Record the concrete SIF target this project runs."""

    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    settings = _require_mapping(config, label="config")
    pin = build_image_pin(
        config=settings,
        sif_path=sif_path,
        sif_sha256=sif_sha256,
        intent=INTENT_EXECUTE,
    )
    metadata = ImageMetadata.from_config(settings)
    payload = {
        "sif_path": pin.reference,
        "sif_sha256": pin.sif_sha256.lower(),
        "image_metadata": metadata.to_dict(),
        "recorded_by": actor["username"],
        "recorded_role": actor["role"],
        "recorded_at": _text(now) or utc_now_iso(),
        "reason": reason_text,
    }
    path = image_target_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    atomic_write_json(path, payload, mode=0o600)
    _append_history(_image_target_history_path(project), payload)
    return payload


def load_image_target(project: Any) -> Optional[Dict[str, Any]]:
    """The recorded image target, or ``None`` when none was ever recorded."""

    path = image_target_path(project)
    if not path.exists():
        return None
    document = _read_json_document(
        path, code="image_target_store_invalid", label="image target"
    )
    if not isinstance(document, Mapping):
        raise refuse(
            "image_target_store_invalid",
            f"the image target at {path} is not a JSON object.",
            path=str(path),
        )
    return dict(document)


# ---------------------------------------------------------------------------
# Capability evidence store
# ---------------------------------------------------------------------------


def capability_evidence_path(project: Any) -> Path:
    return project_state_root(project) / "capability_evidence.json"


def _capability_history_path(project: Any) -> Path:
    return project_state_root(project) / "capability_evidence_history.jsonl"


def load_capability_evidence(project: Any) -> CapabilityEvidenceSet:
    """Load the recorded capability evidence; corruption is never empty."""

    path = capability_evidence_path(project)
    if not path.exists():
        return CapabilityEvidenceSet()
    document = _read_json_document(
        path, code="capability_store_invalid", label="capability evidence store"
    )
    if not isinstance(document, Mapping):
        raise refuse(
            "capability_store_invalid",
            f"the capability evidence store at {path} is not a JSON object.",
            path=str(path),
        )
    try:
        return CapabilityEvidenceSet.from_dict(document)
    except Exception as exc:  # noqa: BLE001 - a structured refusal is rewrapped
        raise refuse(
            "capability_store_invalid",
            f"the capability evidence store at {path} is not usable: {exc}.",
            path=str(path),
        ) from exc


def record_capability_evidence(
    project: Any,
    *,
    evidence: ImageCapabilityEvidence,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    config: Mapping[str, Any],
    now: str = "",
) -> CapabilityEvidenceSet:
    """Record one capability evidence record after a role and target check."""

    if not isinstance(evidence, ImageCapabilityEvidence):
        raise refuse(
            "service_input_invalid",
            "evidence must be an ImageCapabilityEvidence instance, not "
            f"{type(evidence).__name__}.",
        )
    reason_text = _require_reason(reason)
    settings = _require_mapping(config, label="config")
    project_id = _project_id(project)
    if evidence.evidence_kind == EVIDENCE_RECORDED:
        actor = resolve_admin_actor(auth, username, project_id)
    elif evidence.evidence_kind == EVIDENCE_SYNTHETIC:
        actor = resolve_approval_actor(auth, username, project_id)
    else:  # pragma: no cover - the dataclass already refuses unknown kinds
        raise refuse(
            "service_input_invalid",
            f"unknown evidence kind {evidence.evidence_kind!r}.",
        )
    _require_sha256(
        evidence.verification_evidence_hash, label="verification_evidence_hash"
    )

    metadata = ImageMetadata.from_config(settings)
    if _text(evidence.image_version) != metadata.image_version:
        raise refuse(
            "capability_version_mismatch",
            f"the evidence records image version {_text(evidence.image_version)!r}, "
            f"but the configured target is {metadata.image_version!r}.",
            recorded=_text(evidence.image_version),
            expected=metadata.image_version,
        )
    expected_image_sha = metadata.digest("manifest").split(":", 1)[1].lower()
    if _text(evidence.image_sha256).lower() != expected_image_sha:
        raise refuse(
            "capability_image_mismatch",
            "the evidence records a different image SHA-256 than the configured "
            "manifest digest; stage 1 could never find this record.",
            recorded=_text(evidence.image_sha256),
            expected=expected_image_sha,
        )
    target = load_image_target(project)
    if target is not None:
        target_sif = _text(target.get("sif_sha256")).lower()
        if evidence.evidence_kind == EVIDENCE_RECORDED and (
            _text(evidence.sif_sha256).lower() != target_sif
        ):
            raise refuse(
                "capability_image_mismatch",
                "the recorded evidence was verified against a different SIF than the "
                "recorded image target.",
                recorded=_text(evidence.sif_sha256),
                expected=target_sif,
            )

    existing = load_capability_evidence(project)
    for record in existing.records:
        if (
            record.image_version == evidence.image_version
            and record.image_sha256 == evidence.image_sha256
            and record.device == evidence.device
        ):
            raise refuse(
                "capability_conflicting",
                "an evidence record already exists for this image and device; "
                "ambiguous evidence is never created and never overwritten.",
                image_version=evidence.image_version,
                device=evidence.device,
            )
    merged = CapabilityEvidenceSet(records=existing.records + (evidence,))
    path = capability_evidence_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    atomic_write_json(path, merged.to_dict(), mode=0o600)
    _append_history(
        _capability_history_path(project),
        {
            "recorded_at": _text(now) or utc_now_iso(),
            "recorded_by": actor["username"],
            "recorded_role": actor["role"],
            "reason": reason_text,
            "evidence_hash": evidence.evidence_hash,
            "evidence": evidence.to_dict(),
        },
    )
    return merged


# ---------------------------------------------------------------------------
# Pool inventory store
# ---------------------------------------------------------------------------


def pool_inventory_path(project: Any) -> Path:
    return project_state_root(project) / "pool_inventory.json"


def _pool_inventory_history_path(project: Any) -> Path:
    return project_state_root(project) / "pool_inventory_history.jsonl"


def caps_limit_snapshot(limits_dict: Mapping[str, Any]) -> LimitSnapshot:
    """Build a **caps-only** :class:`LimitSnapshot` from a mapping.

    Only the five configured cap fields are read, so a caller may pass a full
    ``LimitSnapshot.to_dict()`` (which carries external occupancy) without ever
    tripping the double-external refusal of ``build_scheduler_snapshot``.
    """

    mapping = _require_mapping(limits_dict, label="limits")
    return LimitSnapshot(
        configured_global_cap=_optional_int(
            mapping.get("configured_global_cap"), label="configured_global_cap"
        ),
        configured_pool_caps=_int_mapping(
            mapping.get("configured_pool_caps"), label="configured_pool_caps"
        ),
        qos_max_running=_optional_int(
            mapping.get("qos_max_running"), label="qos_max_running"
        ),
        account_max_running=_optional_int(
            mapping.get("account_max_running"), label="account_max_running"
        ),
        group_max_running=_optional_int(
            mapping.get("group_max_running"), label="group_max_running"
        ),
    )


def record_pool_inventory(
    project: Any,
    snapshot: InventorySnapshot,
    *,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    config: Mapping[str, Any],
    now: str = "",
) -> Dict[str, Any]:
    """Persist one read-only scheduler inventory snapshot locally."""

    if not isinstance(snapshot, InventorySnapshot):
        raise refuse(
            "service_input_invalid",
            "snapshot must be an InventorySnapshot, not "
            f"{type(snapshot).__name__}.",
        )
    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    _require_mapping(config, label="config")
    limits = snapshot.limits
    payload = {
        "schema_version": RUN_META_SCHEMA_VERSION,
        "pools": [pool.to_dict() for pool in snapshot.pools],
        "limits_caps": {
            "configured_global_cap": limits.configured_global_cap,
            "configured_pool_caps": dict(limits.configured_pool_caps),
            "qos_max_running": limits.qos_max_running,
            "account_max_running": limits.account_max_running,
            "group_max_running": limits.group_max_running,
        },
        "limits_full": limits.to_dict(),
        "associations": [row.to_dict() for row in snapshot.associations],
        "inventory_hash": snapshot.inventory_hash,
        "evidence": [item.to_dict() for item in snapshot.evidence],
        "captured_at": _text(now) or utc_now_iso(),
        "recorded_by": actor["username"],
        "recorded_role": actor["role"],
        "reason": reason_text,
    }
    path = pool_inventory_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    atomic_write_json(path, payload, mode=0o600)
    _append_history(_pool_inventory_history_path(project), payload)
    return payload


def load_pool_inventory(project: Any) -> Optional[Dict[str, Any]]:
    path = pool_inventory_path(project)
    if not path.exists():
        return None
    document = _read_json_document(
        path, code="pool_inventory_store_invalid", label="pool inventory"
    )
    if not isinstance(document, Mapping):
        raise refuse(
            "pool_inventory_store_invalid",
            f"the pool inventory at {path} is not a JSON object.",
            path=str(path),
        )
    return dict(document)


def load_pool_inventory_models(
    project: Any,
) -> Tuple[Tuple[PoolCapability, ...], LimitSnapshot]:
    """Rebuild the pool models and a caps-only limit snapshot from the store."""

    document = load_pool_inventory(project)
    if document is None:
        return (), LimitSnapshot()
    pools_payload = document.get("pools")
    if not isinstance(pools_payload, Sequence) or isinstance(pools_payload, (str, bytes)):
        raise refuse(
            "pool_inventory_store_invalid",
            "the pool inventory carries no pools list.",
        )
    try:
        pools = tuple(PoolCapability.from_dict(item) for item in pools_payload)
    except Exception as exc:  # noqa: BLE001 - a structured refusal is rewrapped
        raise refuse(
            "pool_inventory_store_invalid",
            f"the stored pools are not usable: {exc}.",
        ) from exc
    return pools, caps_limit_snapshot(document.get("limits_caps") or {})


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def runs_root(project: Any) -> Path:
    """``<project.root>/.neuconn/fastsurfer/runs`` (never created here)."""

    return project_state_root(project) / "runs"


@dataclass(frozen=True)
class LoadedRun:
    """One fully loaded, hash-verified run."""

    run_dir: Path
    spec: FastSurferSpec
    meta: Dict[str, Any]
    state: SchedulerState
    actions: Tuple[Dict[str, Any], ...] = ()

    @property
    def state_path(self) -> Path:
        return self.run_dir / "state.json"

    @property
    def meta_path(self) -> Path:
        return self.run_dir / "run_meta.json"

    @property
    def actions_path(self) -> Path:
        return self.run_dir / "actions.jsonl"


def _meta_hash(meta: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in meta.items() if key != "meta_hash"}
    return hash_payload(payload)


def _read_meta(path: Path) -> Dict[str, Any]:
    document = _read_json_document(
        path, code="run_meta_invalid", label="run metadata"
    )
    if not isinstance(document, Mapping):
        raise refuse(
            "run_meta_invalid",
            f"the run metadata at {path} is not a JSON object.",
            path=str(path),
        )
    recorded = _text(document.get("meta_hash"))
    if not recorded or _meta_hash(document) != recorded:
        raise refuse(
            "run_meta_invalid",
            f"the run metadata at {path} does not carry a matching meta hash.",
            path=str(path),
        )
    return dict(document)


def _write_meta(path: Path, meta: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in meta.items() if key != "meta_hash"}
    new_hash = hash_payload(payload)
    stored = dict(payload)
    stored["meta_hash"] = new_hash
    atomic_write_json(path, stored, mode=0o600)
    return new_hash


def _action_event_hash(event: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_hash"}
    return hash_payload(payload)


def read_action_events(project: Any, spec_hash: str) -> Tuple[Dict[str, Any], ...]:
    """Read and verify the hash-chained ``actions.jsonl`` of one run."""

    digest = _require_sha256(spec_hash, label="spec_hash")
    path = runs_root(project) / digest / "actions.jsonl"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise refuse(
            "run_audit_corrupt",
            f"the action log at {path} could not be read: {exc}.",
            path=str(path),
        ) from exc
    events: List[Dict[str, Any]] = []
    previous = ""
    for line_number, line in enumerate(raw.splitlines(keepends=True), start=1):
        if not line.strip():
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log is blank; a blank line is never "
                "skipped.",
                line=line_number,
            )
        try:
            parsed = json.loads(line)
        except (ValueError, TypeError) as exc:
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log is not valid JSON: {exc}.",
                line=line_number,
            ) from exc
        if not isinstance(parsed, dict):
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log is not a JSON object.",
                line=line_number,
            )
        missing = [name for name in _ACTION_EVENT_FIELDS if name not in parsed]
        if missing:
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log is missing {missing}.",
                line=line_number,
                missing=missing,
            )
        if str(parsed.get("prev_hash", "")) != previous:
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log does not chain onto the previous "
                "event.",
                line=line_number,
            )
        if str(parsed.get("event_hash", "")) != _action_event_hash(parsed):
            raise refuse(
                "run_audit_corrupt",
                f"line {line_number} of the action log carries an event hash that does "
                "not match its content.",
                line=line_number,
            )
        previous = str(parsed["event_hash"])
        events.append(dict(parsed))
    return tuple(events)


def verify_action_log(project: Any, spec_hash: str) -> bool:
    """``True`` when the run's action log is absent or fully verifiable."""

    try:
        read_action_events(project, spec_hash)
    except Exception:  # noqa: BLE001 - a verifier never raises
        return False
    return True


def append_action_event(
    project: Any,
    spec_hash: str,
    *,
    action: str,
    actor: str,
    role: str,
    approval_id: str = "",
    reason: str = "",
    details: Mapping[str, Any],
    now: str = "",
) -> Dict[str, Any]:
    """Append one hash-chained audit event to a run's ``actions.jsonl``."""

    digest = _require_sha256(spec_hash, label="spec_hash")
    action_name = _text(action)
    if not action_name:
        raise refuse("service_input_invalid", "an action name is required.")
    body = _require_mapping(details, label="details")
    path = runs_root(project) / digest / "actions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    with file_lock(path.with_name(path.name + ".lock")):
        events = read_action_events(project, digest)  # re-read inside the lock
        previous = str(events[-1]["event_hash"]) if events else ""
        event: Dict[str, Any] = {
            "schema_version": ACTION_LOG_SCHEMA_VERSION,
            "event_id": uuid.uuid4().hex,
            "timestamp": _text(now) or utc_now_iso(),
            "spec_hash": digest,
            "action": action_name,
            "actor": _text(actor),
            "role": _text(role),
            "approval_id": _text(approval_id),
            "reason": _text(reason),
            "details": dict(body),
            "prev_hash": previous,
        }
        event["event_hash"] = _action_event_hash(event)
        line = json.dumps(
            event, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        _chmod(path, 0o600)
    return event


def create_run(
    project: Any,
    *,
    spec: FastSurferSpec,
    inventory_hash: str,
    attempts: Mapping[str, AttemptRecord],
    default_attempt: AttemptRecord,
    pools: Sequence[PoolCapability],
    limits_caps: Mapping[str, Any],
    pre_run_existing_roots: Sequence[str],
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    now: str = "",
) -> Path:
    """Create the local run directory of one spec; never overwrites a run."""

    if not isinstance(spec, FastSurferSpec):
        raise refuse(
            "service_input_invalid",
            f"spec must be a FastSurferSpec, not {type(spec).__name__}.",
        )
    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    digest = _require_sha256(spec.spec_hash, label="spec.spec_hash")
    _require_sha256(spec.config_hash, label="spec.config_hash")
    inventory = _require_sha256(inventory_hash, label="inventory_hash")

    attempts_map = _require_mapping(attempts, label="attempts")
    records: Dict[str, AttemptRecord] = {}
    for key, value in attempts_map.items():
        if not isinstance(key, str) or not key:
            raise refuse(
                "service_input_invalid", "every attempts key must be a task key string."
            )
        if isinstance(value, AttemptRecord):
            records[key] = value
        elif isinstance(value, Mapping):
            records[key] = AttemptRecord.from_dict(value)
        else:
            raise refuse(
                "service_input_invalid",
                f"attempts[{key!r}] must be an AttemptRecord or a mapping.",
            )
    if isinstance(default_attempt, AttemptRecord):
        default = default_attempt
    elif isinstance(default_attempt, Mapping):
        default = AttemptRecord.from_dict(default_attempt)
    else:
        raise refuse(
            "service_input_invalid",
            "default_attempt must be an AttemptRecord or a mapping.",
        )
    pool_list = []
    for index, pool in enumerate(_require_sequence(pools, label="pools")):
        if isinstance(pool, PoolCapability):
            pool_list.append(pool)
        elif isinstance(pool, Mapping):
            pool_list.append(PoolCapability.from_dict(pool))
        else:
            raise refuse(
                "service_input_invalid",
                f"pools[{index}] must be a PoolCapability or a mapping.",
            )
    limits = caps_limit_snapshot(limits_caps)
    existing_roots = set()
    for index, item in enumerate(_require_sequence(pre_run_existing_roots, label="pre_run_existing_roots")):
        text = _text(item)
        if not text or not text.startswith("/"):
            raise refuse(
                "service_input_invalid",
                f"pre_run_existing_roots[{index}] must be an absolute remote path.",
                value=str(item),
            )
        existing_roots.add(posixpath.normpath(text))

    run_dir = runs_root(project) / digest
    if run_dir.exists():
        raise refuse(
            "run_already_exists",
            f"a run already exists for spec {digest}; a run is never overwritten.",
            spec_hash=digest,
            path=str(run_dir),
        )
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    _chmod(run_dir.parent, 0o700)
    run_dir.mkdir(parents=False, exist_ok=False)
    _chmod(run_dir, 0o700)

    atomic_write_json(run_dir / "spec.json", spec.to_dict(), mode=0o600)
    save_state(
        path=run_dir / "state.json",
        state=new_state(spec_hash=spec.spec_hash, config_hash=spec.config_hash),
        expected_state_hash="",
    )
    _chmod(run_dir / "state.json", 0o600)

    meta: Dict[str, Any] = {
        "schema_version": RUN_META_SCHEMA_VERSION,
        "spec_hash": spec.spec_hash,
        "config_hash": spec.config_hash,
        "batch_hash": spec.batch_hash,
        "session_ids": list(roster_session_keys(spec)),
        "inventory_hash": inventory,
        "attempts": {key: value.to_dict() for key, value in sorted(records.items())},
        "default_attempt": default.to_dict(),
        "pools": [pool.to_dict() for pool in pool_list],
        "limits_caps": {
            "configured_global_cap": limits.configured_global_cap,
            "configured_pool_caps": dict(limits.configured_pool_caps),
            "qos_max_running": limits.qos_max_running,
            "account_max_running": limits.account_max_running,
            "group_max_running": limits.group_max_running,
        },
        "pre_run_existing_roots": sorted(existing_roots),
        "created_by": actor["username"],
        "created_role": actor["role"],
        "approval_reason": reason_text,
        "created_at": _text(now) or utc_now_iso(),
        "last_poll_sequence": 0,
        "cleaning": False,
    }
    _write_meta(run_dir / "run_meta.json", meta)

    actions_path = run_dir / "actions.jsonl"
    with open(actions_path, "w", encoding="utf-8"):
        pass
    _chmod(actions_path, 0o600)
    return run_dir


def load_run(project: Any, spec_hash: str) -> LoadedRun:
    """Load and cross-verify one run; any inconsistency refuses."""

    digest = _require_sha256(spec_hash, label="spec_hash")
    run_dir = runs_root(project) / digest
    spec_path = run_dir / "spec.json"
    state_path = run_dir / "state.json"
    meta_path = run_dir / "run_meta.json"
    if not (spec_path.is_file() and state_path.is_file() and meta_path.is_file()):
        raise refuse(
            "run_not_found",
            f"no complete run exists for spec {digest}.",
            spec_hash=digest,
            path=str(run_dir),
        )
    spec_document = _read_json_document(
        spec_path, code="run_spec_invalid", label="run spec"
    )
    if not isinstance(spec_document, Mapping):
        raise refuse(
            "run_spec_invalid",
            f"the run spec at {spec_path} is not a JSON object.",
            path=str(spec_path),
        )
    spec = FastSurferSpec.from_dict(spec_document)
    state = load_state(state_path)
    meta = _read_meta(meta_path)
    if meta.get("spec_hash") != spec.spec_hash or state.spec_hash != spec.spec_hash:
        raise refuse(
            "run_binding_mismatch",
            "the run metadata, the spec and the state do not agree on the spec hash.",
            spec_hash=digest,
        )
    if meta.get("config_hash") != spec.config_hash or state.config_hash != spec.config_hash:
        raise refuse(
            "run_binding_mismatch",
            "the run metadata, the spec and the state do not agree on the "
            "configuration hash.",
            spec_hash=digest,
        )
    actions = read_action_events(project, digest)
    return LoadedRun(
        run_dir=run_dir, spec=spec, meta=meta, state=state, actions=actions
    )


def list_runs(project: Any) -> List[Dict[str, Any]]:
    """Summarise every local run; one corrupt run never breaks the listing."""

    root = runs_root(project)
    if not root.is_dir():
        return []
    summaries: List[Dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        meta_path = entry / "run_meta.json"
        try:
            meta = _read_meta(meta_path)
        except ServiceRefusal as exc:
            summaries.append(
                {"spec_hash": entry.name, "error": exc.code, "created_at": ""}
            )
            continue
        except Exception as exc:  # noqa: BLE001 - a listing never raises
            summaries.append(
                {"spec_hash": entry.name, "error": type(exc).__name__, "created_at": ""}
            )
            continue
        summaries.append(
            {
                "spec_hash": _text(meta.get("spec_hash")),
                "batch_hash": _text(meta.get("batch_hash")),
                "created_at": _text(meta.get("created_at")),
                "created_by": _text(meta.get("created_by")),
                "session_count": len(meta.get("session_ids") or ()),
                "cleaning": bool(meta.get("cleaning")),
                "last_poll_sequence": int(meta.get("last_poll_sequence", 0) or 0),
                "error": "",
            }
        )
    return sorted(summaries, key=lambda item: (_text(item.get("created_at")), item["spec_hash"]), reverse=True)


def save_run_meta(
    project: Any, spec_hash: str, meta: Mapping[str, Any], expected_meta_hash: str
) -> str:
    """Compare-and-swap a run's metadata and return the new meta hash."""

    digest = _require_sha256(spec_hash, label="spec_hash")
    path = runs_root(project) / digest / "run_meta.json"
    document = _require_mapping(meta, label="meta")
    with file_lock(path.with_name(path.name + ".lock")):
        current = _read_meta(path)
        current_hash = _meta_hash(current)
        if current_hash != _text(expected_meta_hash):
            raise refuse(
                "run_meta_stale",
                "the persisted run metadata changed since it was read; nothing was "
                "written.",
                expected=_text(expected_meta_hash),
                actual=current_hash,
            )
        return _write_meta(path, document)


# ---------------------------------------------------------------------------
# Spec and DAG
# ---------------------------------------------------------------------------


def _work_root_from_spec(spec: FastSurferSpec) -> str:
    bids_root = posixpath.normpath(str(spec.remote.bids_root))
    marker = f"/{PREP_WORK_PREFIX}/t1prep/"
    index = bids_root.find(marker)
    if index <= 0:
        raise refuse(
            "remote_path_unresolved",
            "the preparation BIDS root of this spec does not live under a "
            "<work_root>/fastsurfer/t1prep/ prefix, so the work root cannot be "
            "derived.",
            bids_root=bids_root,
        )
    return bids_root[:index]


def _resolve_work_root(config: Mapping[str, Any], spec: FastSurferSpec) -> str:
    settings = _require_mapping(config, label="config")
    hpc = settings.get("hpc")
    remote = hpc.get("remote_paths") if isinstance(hpc, Mapping) else None
    if not isinstance(remote, Mapping) or not _text(remote.get("work")):
        raise refuse(
            "remote_path_unresolved",
            "hpc.remote_paths.work is not configured.",
            key="hpc.remote_paths.work",
        )
    expanded = expand_remote_path(settings, remote.get("work"))
    derived = _work_root_from_spec(spec)
    if expanded != derived:
        raise refuse(
            "remote_path_unresolved",
            "the configured work root does not match the work root this run's "
            "preparation BIDS root was derived from.",
            configured=expanded,
            derived=derived,
        )
    return expanded


def _entry_key(entry: Any) -> str:
    return (
        f"{normalize_subject_label(getattr(entry, 'subject', ''))}/"
        f"{normalize_session_label(getattr(entry, 'session', ''))}"
    )


def build_run_spec(
    project: Any,
    config: Mapping[str, Any],
    *,
    inventory: CohortInventory,
    t1_inputs: Mapping[str, T1Input],
    sif_path: str,
    sif_sha256: str,
    intent: str = INTENT_PLAN,
    notes: Sequence[str] = (),
    auth: Optional[Mapping[str, Any]] = None,
) -> FastSurferSpec:
    """Build the run spec of one verified roster, re-checking every approval."""

    settings = _require_mapping(config, label="config")
    if not isinstance(inventory, CohortInventory):
        raise refuse(
            "service_input_invalid",
            f"inventory must be a CohortInventory, not {type(inventory).__name__}.",
        )
    supplied = _require_mapping(t1_inputs, label="t1_inputs")
    pin = build_image_pin(
        config=settings, sif_path=sif_path, sif_sha256=sif_sha256, intent=intent
    )

    selected = [entry for entry in inventory.entries if entry.included]
    if not selected:
        raise refuse(
            "run_roster_empty",
            "the inventory includes no session, so no run spec can be built.",
        )
    wanted_keys = [_entry_key(entry) for entry in selected]
    by_key: Dict[str, T1Input] = {}
    for key, value in supplied.items():
        if not isinstance(value, T1Input):
            raise refuse(
                "service_input_invalid",
                f"t1_inputs[{key!r}] must be a T1Input, not {type(value).__name__}.",
            )
        by_key[_entry_key(value)] = value
    missing = sorted(key for key in wanted_keys if key not in by_key)
    if missing:
        raise refuse(
            "t1_input_missing_for_roster",
            "a verified T1 input is missing for an included session; a session is "
            "never silently dropped from the roster.",
            missing=missing,
        )
    extra = sorted(key for key in by_key if key not in set(wanted_keys))
    if extra:
        raise refuse(
            "t1_input_not_in_roster",
            "a verified T1 input was supplied for a session that is not in the "
            "selected roster.",
            extra=extra,
        )

    evidence_by_session: Dict[str, str] = {}
    for key in wanted_keys:
        t1_input = by_key[key]
        subject_label = t1_input.subject_label
        session_label = t1_input.session_label
        current_runs = enumerate_session_t1(project, subject_label, session_label)
        current_pairs = {
            (run.relative_path, run.sha256.lower()) for run in current_runs
        }
        prepared_pairs = {
            (run.relative_path, run.sha256.lower()) for run in t1_input.runs
        }
        if current_pairs != prepared_pairs:
            raise refuse(
                "t1_source_changed_since_prep",
                "the local T1w runs differ from the runs the verified T1 input was "
                "prepared from; re-run the T1 preparation.",
                session=key,
            )
        identity = identity_evidence_for_session(project, subject_label, session_label)
        evidence_by_session[key] = identity["identity_evidence_sha256"]
        current = require_current_input_approvals(
            project,
            subject=subject_label,
            session=session_label,
            current_runs=current_runs,
            identity_evidence_sha256=identity["identity_evidence_sha256"],
            allow_pilot_identity=True,
            auth=auth,
        )
        if current.geometry_approval_id != _text(t1_input.geometry_approval_id):
            raise refuse(
                "approval_superseded_since_prep",
                "the geometry approval the T1 input was prepared under is no longer "
                "the current one; re-run the T1 preparation.",
                session=key,
                recorded=_text(t1_input.geometry_approval_id),
                current=current.geometry_approval_id,
            )
        if current.identity_approval_id != _text(t1_input.identity_approval_id):
            raise refuse(
                "approval_superseded_since_prep",
                "the identity approval the T1 input was prepared under is no longer "
                "the current one; re-run the T1 preparation.",
                session=key,
                recorded=_text(t1_input.identity_approval_id),
                current=current.identity_approval_id,
            )
        if len(current_runs) == 1:
            exception = t1_input.single_run_exception
            if exception is None or current.single_run_exception is None:
                raise refuse(
                    "approval_superseded_since_prep",
                    "the session has a single run but the verified T1 input carries no "
                    "single-run exception.",
                    session=key,
                )
            if exception.approval_id != current.single_run_exception.approval_id:
                raise refuse(
                    "approval_superseded_since_prep",
                    "the single-run exception the T1 input was prepared under is no "
                    "longer the current one.",
                    session=key,
                )

    view = current_state(project)
    geometry_ledger_id = f"fs-approvals-{view.head_hash}"
    identity_ledger_id = "identity-" + hash_payload(
        {
            "session_identity_evidence": dict(sorted(evidence_by_session.items())),
            "approvals_head": view.head_hash,
        }
    )
    for label, value in (
        ("geometry_ledger_id", geometry_ledger_id),
        ("identity_ledger_id", identity_ledger_id),
    ):
        if not value or not re.match(r"^[A-Za-z0-9._-]+$", value):
            raise refuse(
                "service_input_invalid",
                f"the derived {label} is not a safe label.",
                label=label,
                value=value,
            )

    hpc = settings.get("hpc")
    remote = hpc.get("remote_paths") if isinstance(hpc, Mapping) else None
    if not isinstance(remote, Mapping) or not _text(remote.get("work")):
        raise refuse(
            "remote_path_unresolved",
            "hpc.remote_paths.work is not configured.",
            key="hpc.remote_paths.work",
        )
    work_root = expand_remote_path(settings, remote.get("work"))
    prep_bids_root = prep_bids_root_for(
        work_root=work_root, inventory_hash=inventory.inventory_hash
    )
    spec = build_fastsurfer_spec(
        config=settings,
        image_pin=pin,
        sessions=sorted(
            (by_key[key] for key in wanted_keys),
            key=lambda item: (item.subject_label, item.session_label),
        ),
        geometry_ledger_id=geometry_ledger_id,
        identity_ledger_id=identity_ledger_id,
        prep_bids_root=prep_bids_root,
        pipeline_version=pin.image_version,
        notes=tuple(notes),
    )
    t1prep_prefix = posixpath.join(work_root, PREP_WORK_PREFIX, "t1prep")
    if not spec.remote.bids_root.startswith(t1prep_prefix + "/"):
        raise refuse(
            "bids_immutability_violation",
            "the spec's BIDS root is not the isolated preparation work copy.",
            bids_root=spec.remote.bids_root,
            required_prefix=t1prep_prefix,
        )
    protected = expand_remote_path(settings, remote.get("bids"))
    if spec.remote.bids_root == protected or spec.remote.bids_root.startswith(
        protected.rstrip("/") + "/"
    ):
        raise refuse(
            "bids_immutability_violation",
            "the spec's BIDS root resolves inside the original remote BIDS tree.",
            bids_root=spec.remote.bids_root,
            protected_bids_root=protected,
        )
    return spec


def _pools_from_meta(meta: Mapping[str, Any]) -> Tuple[PoolCapability, ...]:
    payload = meta.get("pools")
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise refuse("run_meta_invalid", "the run metadata carries no pools list.")
    try:
        return tuple(PoolCapability.from_dict(item) for item in payload)
    except Exception as exc:  # noqa: BLE001 - a structured refusal is rewrapped
        raise refuse("run_meta_invalid", f"the stored pools are not usable: {exc}.") from exc


def _attempts_from_meta(
    meta: Mapping[str, Any]
) -> Tuple[Dict[str, AttemptRecord], AttemptRecord]:
    raw = meta.get("attempts")
    if not isinstance(raw, Mapping):
        raise refuse("run_meta_invalid", "the run metadata carries no attempts mapping.")
    attempts = {str(key): AttemptRecord.from_dict(value) for key, value in raw.items()}
    default_payload = meta.get("default_attempt")
    if not isinstance(default_payload, Mapping):
        raise refuse(
            "run_meta_invalid", "the run metadata carries no default_attempt mapping."
        )
    return attempts, AttemptRecord.from_dict(default_payload)


def build_run_dag(
    run: LoadedRun,
    capability_evidence: CapabilityEvidenceSet,
    *,
    intent: str = INTENT_PLAN,
    strict_pool_time_limits: bool = False,
) -> StageDag:
    """Rebuild the stage DAG of a run from its recorded pools and attempts."""

    if not isinstance(run, LoadedRun):
        raise refuse(
            "service_input_invalid",
            f"run must be a LoadedRun, not {type(run).__name__}.",
        )
    if not isinstance(capability_evidence, CapabilityEvidenceSet):
        raise refuse(
            "service_input_invalid",
            "capability_evidence must be a CapabilityEvidenceSet, not "
            f"{type(capability_evidence).__name__}.",
        )
    pools = _pools_from_meta(run.meta)
    attempts, default_attempt = _attempts_from_meta(run.meta)
    protected = {
        f"{record.task_key}|{record.attempt_id}" for record in run.state.submissions
    } | {
        f"{task.task_key}|{task.attempt_id}" for task in run.state.tasks
    } | {record.submission_key for record in run.state.submissions}
    existing = tuple(str(item) for item in (run.meta.get("pre_run_existing_roots") or ()))
    return build_stage_dag(
        spec=run.spec,
        pools=pools,
        evidence=capability_evidence,
        attempts=attempts,
        default_attempt=default_attempt,
        intent=intent,
        existing_roots=existing,
        protected_submission_keys=protected,
        strict_pool_time_limits=strict_pool_time_limits,
    )


def register_retry_attempt(
    project: Any,
    spec_hash: str,
    *,
    task_key: str,
    new_attempt_id: str,
    reason: str,
    approval_id: str,
    auth: Mapping[str, Any],
    username: str,
    now: str = "",
) -> Dict[str, Any]:
    """Register a NEW attempt id for one task; never touches prior attempts."""

    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    approval = _text(approval_id)
    if not approval:
        raise refuse(
            "service_input_invalid", "a retry attempt requires an explicit approval id."
        )
    run = load_run(project, spec_hash)
    valid_keys = set()
    for session in run.spec.sessions:
        valid_keys.add(f"{session.subject_label}/{session.session_label}/{STAGE_SEG}")
        valid_keys.add(f"{session.subject_label}/{session.session_label}/{STAGE_SURF}")
    wanted = _text(task_key)
    if wanted not in valid_keys:
        raise refuse(
            "service_input_invalid",
            f"task_key {wanted!r} is not a task of this run.",
            task_key=wanted,
            available=sorted(valid_keys),
        )
    record = AttemptRecord(attempt_id=new_attempt_id, reason="retry", approval_id=approval)
    attempts, _default = _attempts_from_meta(run.meta)
    previous = attempts.get(wanted)
    if previous is not None and previous.attempt_id == record.attempt_id:
        raise refuse(
            "attempt_already_registered",
            f"task {wanted!r} already uses attempt id {record.attempt_id!r}.",
            task_key=wanted,
            attempt_id=record.attempt_id,
        )
    for submission in run.state.submissions:
        if submission.task_key == wanted and submission.attempt_id == record.attempt_id:
            raise refuse(
                "attempt_already_used",
                f"attempt id {record.attempt_id!r} was already submitted for task "
                f"{wanted!r}; a used attempt id is never reused.",
                task_key=wanted,
                attempt_id=record.attempt_id,
            )
    for task in run.state.tasks:
        if task.task_key == wanted and task.attempt_id == record.attempt_id:
            raise refuse(
                "attempt_already_used",
                f"attempt id {record.attempt_id!r} was already observed for task "
                f"{wanted!r}; a used attempt id is never reused.",
                task_key=wanted,
                attempt_id=record.attempt_id,
            )

    meta = dict(run.meta)
    updated_attempts = dict(meta.get("attempts") or {})
    updated_attempts[wanted] = record.to_dict()
    meta["attempts"] = updated_attempts
    new_hash = save_run_meta(project, spec_hash, meta, _meta_hash(run.meta))
    append_action_event(
        project,
        spec_hash,
        action="new_attempt",
        actor=actor["username"],
        role=actor["role"],
        approval_id=approval,
        reason=reason_text,
        details={
            "task_key": wanted,
            "previous_attempt_id": previous.attempt_id if previous else "",
            "new_attempt_id": record.attempt_id,
        },
        now=now,
    )
    return {"task_key": wanted, "attempt": record.to_dict(), "meta_hash": new_hash}


# ---------------------------------------------------------------------------
# Observation-only merge and polling
# ---------------------------------------------------------------------------


def merge_observations_only(
    state: SchedulerState,
    snapshot: SchedulerSnapshot,
    *,
    pause: bool = False,
    pause_reason: str = "",
) -> TransitionResult:
    """Merge snapshot observations without ever creating a ``planned`` record."""

    if not isinstance(state, SchedulerState):
        raise refuse(
            "service_input_invalid",
            f"state must be a SchedulerState, not {type(state).__name__}.",
        )
    if not isinstance(snapshot, SchedulerSnapshot):
        raise refuse(
            "service_input_invalid",
            f"snapshot must be a SchedulerSnapshot, not {type(snapshot).__name__}.",
        )
    decision = SchedulerDecision(
        sequence=snapshot.sequence,
        spec_hash=snapshot.spec_hash,
        config_hash=snapshot.config_hash,
        snapshot_hash=snapshot.snapshot_hash,
        actions=(),
        blocked=(),
        pool_caps={},
        pool_occupancy={},
        global_cap=0,
        global_occupancy=0,
        paused=bool(pause),
        pause_reason=_text(pause_reason),
    )
    return apply_decision(
        state=state,
        decision=decision,
        snapshot=snapshot,
        expected_state_hash=state.state_hash,
    )


@dataclass(frozen=True)
class PollResult:
    """The outcome of one read-only scheduler poll."""

    snapshot: SchedulerSnapshot
    decision: SchedulerDecision
    state: SchedulerState
    applied: bool
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "snapshot": self.snapshot.to_dict(),
            "decision": self.decision.to_dict(),
            "state": self.state.to_dict(),
            "applied": self.applied,
            "notes": list(self.notes),
        }


def poll_run(
    connection: Any,
    project: Any,
    spec_hash: str,
    *,
    sequence: Optional[int] = None,
    timeout: int = 60,
    persist: bool = True,
    username: str = "local",
    now: str = "",
) -> PollResult:
    """Poll the scheduler read-only and merge observations.

    ``persist=False`` writes nothing locally.  A poll never submits anything:
    the recommended actions of ``plan_submissions`` are returned for the caller
    to approve and submit individually.
    """

    run = load_run(project, spec_hash)
    pools = _pools_from_meta(run.meta)
    limits = caps_limit_snapshot(run.meta.get("limits_caps") or {})
    evidence = load_capability_evidence(project)
    dag = build_run_dag(run, evidence, intent=INTENT_PLAN)
    state = run.state

    if sequence is None:
        seq = max(
            int(run.meta.get("last_poll_sequence", 0) or 0),
            int(state.last_sequence or 0),
        ) + 1
    else:
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            raise refuse(
                "snapshot_sequence_invalid",
                "sequence must be an integer.",
                value=str(sequence),
            )
        floor = max(
            int(run.meta.get("last_poll_sequence", 0) or 0),
            int(state.last_sequence or 0),
        )
        if sequence <= floor:
            raise refuse(
                "snapshot_sequence_invalid",
                f"sequence {sequence} is not newer than the applied sequence {floor}.",
                sequence=sequence,
                applied_sequence=floor,
            )
        seq = sequence

    evidence_list: List[Any] = []
    notes_list: List[str] = []
    snapshot = build_scheduler_snapshot(
        connection,
        spec=run.spec,
        dag=dag,
        state=state,
        pools=pools,
        sequence=seq,
        limits=limits,
        timeout=timeout,
        evidence=evidence_list,
        notes=notes_list,
    )
    decision = plan_submissions(snapshot=snapshot, dag=dag, state=state)

    if not persist:
        return PollResult(
            snapshot=snapshot,
            decision=decision,
            state=state,
            applied=False,
            notes=tuple(notes_list) + ("persist=False: nothing was written locally.",),
        )

    merged = merge_observations_only(
        state,
        snapshot,
        pause=decision.paused,
        pause_reason=decision.pause_reason,
    )
    save_state(
        path=run.state_path, state=merged.state, expected_state_hash=state.state_hash
    )
    _chmod(run.state_path, 0o600)
    meta = dict(run.meta)
    meta["last_poll_sequence"] = seq
    save_run_meta(project, spec_hash, meta, _meta_hash(run.meta))
    append_action_event(
        project,
        spec_hash,
        action="poll",
        actor=_text(username) or "local",
        role="",
        reason="",
        details={
            "sequence": seq,
            "snapshot_hash": snapshot.snapshot_hash,
            "task_count": len(snapshot.tasks),
            "recommended_action_count": len(decision.actions),
            "blocked_count": len(decision.blocked),
            "paused": decision.paused,
            "evidence_hashes": [
                item.evidence_hash for item in evidence_list if hasattr(item, "evidence_hash")
            ],
            "notes": list(notes_list),
        },
        now=now,
    )
    return PollResult(
        snapshot=snapshot,
        decision=decision,
        state=load_state(run.state_path),
        applied=True,
        notes=tuple(notes_list) + tuple(merged.notes),
    )


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


def preview_action_script(
    project: Any,
    spec_hash: str,
    *,
    action: SubmissionAction,
    capability_evidence: Optional[CapabilityEvidenceSet] = None,
) -> str:
    """Render the byte-exact script of one action with a plan-intent DAG."""

    if not isinstance(action, SubmissionAction):
        raise refuse(
            "service_input_invalid",
            f"action must be a SubmissionAction, not {type(action).__name__}.",
        )
    run = load_run(project, spec_hash)
    evidence = (
        capability_evidence
        if capability_evidence is not None
        else load_capability_evidence(project)
    )
    dag = build_run_dag(run, evidence, intent=INTENT_PLAN)
    task = find_dag_task(dag, action.task_key, action.attempt_id)
    return render_action_script(spec=run.spec, action=action, task=task)


def submit_approved_action(
    connection: Any,
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    snapshot: SchedulerSnapshot,
    action: SubmissionAction,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    approval_id: str = "",
    hostname: str = "",
    now: str = "",
    timeout: int = 60,
    dry_run: bool = False,
) -> SubmissionOutcome:
    """Submit exactly one action that ``plan_submissions`` recommended.

    The DAG is always built with ``intent="execute"``, so synthetic capability
    evidence refuses the submission even in a dry run.
    """

    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    if not isinstance(action, SubmissionAction):
        raise refuse(
            "service_input_invalid",
            f"action must be a SubmissionAction, not {type(action).__name__}.",
        )
    if not isinstance(snapshot, SchedulerSnapshot):
        raise refuse(
            "service_input_invalid",
            f"snapshot must be a SchedulerSnapshot, not {type(snapshot).__name__}.",
        )
    run = load_run(project, spec_hash)
    if bool(run.meta.get("cleaning")):
        raise refuse(
            "run_cleanup_in_progress",
            "a staging cleanup is in progress for this run; no new submission is "
            "started.",
            spec_hash=run.spec.spec_hash,
        )
    assert_same_roster(
        spec=run.spec,
        expected_batch_hash=_text(run.meta.get("batch_hash")),
        expected_session_keys=tuple(run.meta.get("session_ids") or ()),
    )
    if snapshot.spec_hash != run.spec.spec_hash or snapshot.config_hash != run.spec.config_hash:
        raise refuse(
            "action_not_ready",
            "the supplied snapshot does not belong to this run.",
            snapshot_spec_hash=snapshot.spec_hash,
            spec_hash=run.spec.spec_hash,
        )
    evidence = load_capability_evidence(project)
    dag = build_run_dag(run, evidence, intent=INTENT_EXECUTE)
    decision = plan_submissions(snapshot=snapshot, dag=dag, state=run.state)
    candidate = next(
        (
            item
            for item in decision.actions
            if item.submission_key == action.submission_key
        ),
        None,
    )
    if candidate is None or candidate != action:
        blocked = next(
            (
                item
                for item in decision.blocked
                if item.task_key == action.task_key
                and item.attempt_id == action.attempt_id
            ),
            None,
        )
        raise refuse(
            "action_not_ready",
            "the supplied action is not the action the controller recommended for "
            "this snapshot; nothing was submitted.",
            submission_key=action.submission_key,
            blocked_reason=blocked.reason if blocked else "",
            blocked_detail=blocked.detail if blocked else "",
        )

    task = find_dag_task(dag, action.task_key, action.attempt_id)
    session_input = run.spec.session_for(task.subject, task.session)
    if session_input is None:
        raise refuse(
            "action_not_ready",
            "the task's session is not part of this spec's roster.",
            task_key=task.task_key,
        )
    current_runs = enumerate_session_t1(
        project, session_input.subject_label, session_input.session_label
    )
    identity = identity_evidence_for_session(
        project, session_input.subject_label, session_input.session_label
    )
    require_current_input_approvals(
        project,
        subject=session_input.subject_label,
        session=session_input.session_label,
        current_runs=current_runs,
        identity_evidence_sha256=identity["identity_evidence_sha256"],
        allow_pilot_identity=True,
        auth=auth,
    )

    effective_approval = _text(approval_id) or uuid.uuid4().hex
    work_root = _resolve_work_root(config, run.spec)
    seq = (
        max(
            [int(run.state.last_sequence or 0), int(run.meta.get("last_poll_sequence", 0) or 0)]
            + [int(record.sequence) for record in run.state.submissions]
            + [0]
        )
        + 1
    )
    if not hostname:
        import socket  # noqa: PLC0415 - deliberately local

        hostname = socket.gethostname()
    evidence_list: List[Any] = []
    notes_list: List[str] = []
    try:
        outcome = submit_action(
            connection,
            state_path=run.state_path,
            action=action,
            spec=run.spec,
            dag=dag,
            sequence=seq,
            work_root=work_root,
            approval_id=effective_approval,
            hostname=hostname,
            now=_plan_timestamp(now),
            timeout=timeout,
            dry_run=dry_run,
            evidence=evidence_list,
            notes=notes_list,
        )
    except Exception as exc:  # noqa: BLE001 - audited, then re-raised unchanged
        if not dry_run:
            from .fastsurfer_refusals import ReconciliationRequired

            if isinstance(exc, ReconciliationRequired):
                append_action_event(
                    project,
                    spec_hash,
                    action="submit_uncertain",
                    actor=actor["username"],
                    role=actor["role"],
                    approval_id=effective_approval,
                    reason=reason_text,
                    details={
                        "submission_key": action.submission_key,
                        "action_key": action.action_key,
                        "job_name": str(getattr(exc, "job_name", "") or ""),
                        "job_id": str(getattr(exc, "job_id", "") or ""),
                        "error": type(exc).__name__,
                    },
                    now=now,
                )
            else:
                append_action_event(
                    project,
                    spec_hash,
                    action="submit_refused",
                    actor=actor["username"],
                    role=actor["role"],
                    approval_id=effective_approval,
                    reason=reason_text,
                    details={
                        "submission_key": action.submission_key,
                        "action_key": action.action_key,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    },
                    now=now,
                )
        raise

    if not dry_run:
        append_action_event(
            project,
            spec_hash,
            action="submit",
            actor=actor["username"],
            role=actor["role"],
            approval_id=effective_approval,
            reason=reason_text,
            details={
                "submission_key": outcome.submission_key,
                "action_key": outcome.action_key,
                "job_id": outcome.job_id,
                "job_name": outcome.job_name,
                "phase": outcome.phase,
                "script_sha256": outcome.script_sha256,
                "evidence_hashes": [
                    item.evidence_hash for item in outcome.evidence
                    if hasattr(item, "evidence_hash")
                ],
            },
            now=now,
        )
    return outcome


# ---------------------------------------------------------------------------
# Reconciliation and remote lock
# ---------------------------------------------------------------------------


def reconcile_run_submission(
    connection: Any,
    project: Any,
    spec_hash: str,
    *,
    submission_key: str,
    auth: Mapping[str, Any],
    username: str,
    operator_decision: str = "",
    reason: str = "",
    approval_id: str = "",
    timeout: int = 60,
    now: str = "",
) -> ReconcileOutcome:
    """Reconcile an unconfirmed submission; nothing is ever submitted."""

    run = load_run(project, spec_hash)
    key = _text(submission_key)
    record = run.state.submission(key)
    if record is None:
        raise refuse(
            "submission_record_missing",
            f"no submission record {key!r} exists in this run.",
            submission_key=key,
        )
    if record.phase == "submitted":
        raise refuse(
            "submission_already_submitted",
            f"submission {key!r} is already submitted with job id {record.job_id!r}; "
            "use a poll to observe it.",
            submission_key=key,
            job_id=record.job_id,
        )
    decision = _text(operator_decision)
    if decision not in ("", "proven_absent"):
        raise refuse(
            "service_input_invalid",
            "operator_decision must be '' or 'proven_absent'.",
            operator_decision=decision,
        )
    project_id = _project_id(project)
    if decision == "proven_absent":
        actor = resolve_admin_actor(auth, username, project_id)
        reason_text = _require_reason(reason)
        if not _text(approval_id):
            raise refuse(
                "service_input_invalid",
                "a proven_absent reconciliation requires an explicit approval id.",
            )
    else:
        actor = resolve_approval_actor(auth, username, project_id)
        reason_text = _text(reason)

    dag = build_run_dag(run, load_capability_evidence(project), intent=INTENT_PLAN)
    pools = _pools_from_meta(run.meta)
    outcome = reconcile_submission(
        connection,
        state_path=run.state_path,
        spec=run.spec,
        dag=dag,
        submission_key=key,
        pools=pools,
        gres="",
        operator_decision=decision,
        approval_id=_text(approval_id),
        starttime="",
        window_margin_hours=24,
        timeout=timeout,
    )
    append_action_event(
        project,
        spec_hash,
        action="reconcile",
        actor=actor["username"],
        role=actor["role"],
        approval_id=_text(approval_id),
        reason=reason_text,
        details={
            "submission_key": key,
            "kind": outcome.kind,
            "phase": outcome.phase,
            "job_id": outcome.job_id,
            "job_name": outcome.job_name,
            "window": outcome.window,
            "sacct_starttime": outcome.sacct_starttime,
            "operator_decision": decision,
        },
        now=now,
    )
    return outcome


def read_remote_lock_owner(
    connection: Any, project: Any, spec_hash: str, *, timeout: int = 30
) -> Optional[Dict[str, Any]]:
    """Read the remote run-lock owner document; ``None`` when it is absent."""

    run = load_run(project, spec_hash)
    work_root = _work_root_from_spec(run.spec)
    lock_dir = posixpath.join(work_root, "fastsurfer", "staging", run.spec.spec_hash, "lock")
    owner_file = posixpath.join(lock_dir, "owner.json")
    ops = ConnectionOps(connection, timeout=timeout)
    raw = ops.read_file(owner_file, operation="read remote lock owner")
    if raw is None:
        return None
    try:
        document = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(document, Mapping):
        return None
    return dict(document)


def release_run_remote_lock(
    connection: Any,
    project: Any,
    spec_hash: str,
    *,
    expected_owner_token: str,
    approval_id: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    timeout: int = 60,
    now: str = "",
) -> Dict[str, Any]:
    """Release a stale remote run lock after an exact owner-token check."""

    actor = resolve_admin_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    token = _text(expected_owner_token)
    approval = _text(approval_id)
    if not token or not approval:
        raise refuse(
            "service_input_invalid",
            "releasing a stale remote lock requires both an expected owner token and "
            "an approval id.",
        )
    run = load_run(project, spec_hash)
    work_root = _work_root_from_spec(run.spec)
    lock_path = posixpath.join(work_root, "fastsurfer", "staging", run.spec.spec_hash, "lock")
    result = release_stale_remote_lock(
        connection,
        lock_path=lock_path,
        expected_owner_token=token,
        approval_id=approval,
        timeout=timeout,
    )
    append_action_event(
        project,
        spec_hash,
        action="release_lock",
        actor=actor["username"],
        role=actor["role"],
        approval_id=approval,
        reason=reason_text,
        details={"lock_path": lock_path, "owner_token": token},
        now=now,
    )
    return result


# ---------------------------------------------------------------------------
# QC and download
# ---------------------------------------------------------------------------


def _first_output_line(text: str) -> str:
    """The first non-empty, stripped line of a remote command's stdout."""

    for line in str(text).splitlines():
        candidate = line.strip()
        if candidate:
            return candidate
    return ""


def _remote_realpath(ops: ConnectionOps, path: str) -> Optional[str]:
    """The canonical remote path of *path*, or ``None`` when it does not resolve.

    GNU ``realpath`` still prints a path for a dangling symlink and for a
    missing last component, but fails when a parent component is missing, so a
    ``None`` here means "unresolvable" (for example a symlink loop or a missing
    parent component), not "broken" -- the regular-file test of the caller is
    what rejects a broken link.
    """

    result = ops.execute("realpath -- " + shlex.quote(path))
    if not result.ok:
        return None
    return _first_output_line(result.stdout) or None


def evaluate_remote_task_qc(
    connection: Any,
    project: Any,
    spec_hash: str,
    *,
    task: StageTask,
    timeout: int = 60,
) -> QcReport:
    """Evaluate QC from the **current** remote subject files and stats.

    The remote subject tree is listed twice: ``find ... -type f`` for regular
    files and ``find ... -type l`` for symlinks.  Real FastSurfer 2.6.1 writes
    ``stats/aseg+DKT.stats`` as a **relative symlink** to ``aseg+DKT.VINN.stats``
    inside the subject root, so a required file may legitimately be a link.

    A link is counted as present only when it canonicalises (``realpath``) to a
    **regular file strictly inside the canonical subject root**:

    * a valid internal link is accepted, and its stats are read from the
      validated canonical target -- never through the link blindly;
    * a link whose canonical target escapes the canonical subject root is
      **refused** (``qc_remote_symlink_escape``): external content is never
      followed, never read and never counted as present;
    * a broken link, a symlink loop and a link to anything that is not a
      regular file are simply not present, so a broken **required** link fails
      QC through the ordinary missing-file finding.

    The lexical ``subject_dir`` prefix and the hidden-file rules are unchanged,
    and a symlinked **base** (for example ``/home``) is still accepted because
    containment is checked against the canonical root.
    """

    if not isinstance(task, StageTask):
        raise refuse(
            "service_input_invalid",
            f"task must be a StageTask, not {type(task).__name__}.",
        )
    run = load_run(project, spec_hash)
    ops = ConnectionOps(connection, timeout=timeout)
    subject_dir = posixpath.normpath(str(task.subject_dir))
    probe = ops.execute("test -d " + shlex.quote(subject_dir))
    present: List[str] = []
    stats_texts: Dict[str, str] = {}
    if probe.exit_code == 0:
        root_result = ops.execute("realpath -- " + shlex.quote(subject_dir))
        ops.require_ok(
            root_result, what=f"resolving the remote subject directory {subject_dir!r}"
        )
        canonical_root = _first_output_line(root_result.stdout)
        if not canonical_root:
            raise refuse(
                "qc_remote_listing_failed",
                f"realpath of the remote subject directory {subject_dir!r} produced "
                "no path; QC is refused rather than evaluated against an unknown "
                "root.",
                subject_dir=subject_dir,
            )
        listing = ops.execute(
            "find " + shlex.quote(subject_dir) + " -maxdepth 5 -type f"
        )
        ops.require_ok(listing, what=f"listing the remote subject directory {subject_dir!r}")
        link_listing = ops.execute(
            "find " + shlex.quote(subject_dir) + " -maxdepth 5 -type l"
        )
        ops.require_ok(
            link_listing,
            what=f"listing the remote subject symlinks of {subject_dir!r}",
        )
        prefix = subject_dir.rstrip("/") + "/"
        for line in listing.stdout.splitlines():
            path = line.strip()
            if not path or not path.startswith(prefix):
                continue
            relative = posixpath.relpath(path, subject_dir)
            if (
                relative.startswith("..")
                or relative.startswith(".")
                or "/." in relative
            ):
                continue
            present.append(relative)
            if relative.startswith("stats/") and relative.endswith(".stats"):
                text = ops.read_file(path, operation="read remote stats file")
                if text is not None:
                    stats_texts[relative] = text
        for line in link_listing.stdout.splitlines():
            path = line.strip()
            if not path or not path.startswith(prefix):
                continue
            relative = posixpath.relpath(path, subject_dir)
            if (
                relative.startswith("..")
                or relative.startswith(".")
                or "/." in relative
            ):
                continue
            resolved = _remote_realpath(ops, path)
            if resolved is None:
                # unresolvable (for example a symlink loop): never present
                continue
            if not resolved.startswith(canonical_root.rstrip("/") + "/"):
                raise refuse(
                    "qc_remote_symlink_escape",
                    f"the remote subject file {relative!r} is a symlink whose "
                    f"canonical target {resolved!r} is outside the canonical subject "
                    f"root {canonical_root!r}; external content is never followed, "
                    "never read and never counted as present.",
                    subject_dir=subject_dir,
                    canonical_root=canonical_root,
                    file=relative,
                    path=path,
                    resolved=resolved,
                )
            regular = ops.execute("test -f " + shlex.quote(resolved))
            if not regular.ok:
                # broken link or a non-regular target: never followed
                continue
            present.append(relative)
            if relative.startswith("stats/") and relative.endswith(".stats"):
                text = ops.read_file(resolved, operation="read remote stats file")
                if text is not None:
                    stats_texts[relative] = text
    elif probe.exit_code == 1 and not probe.stderr.strip():
        present = []
    else:
        ops.require_ok(probe, what=f"probing the remote subject directory {subject_dir!r}")

    task_state = next(
        (
            item
            for item in run.state.tasks
            if item.task_key == task.task_key
            and item.attempt_id == task.attempt.attempt_id
        ),
        None,
    )
    surf_complete = bool(
        task.stage == STAGE_SURF
        and task_state is not None
        and task_state.status == "completed"
        and task_state.manifest_verified
    )
    return evaluate_fastsurfer_qc(
        stage=task.stage,
        present_files=sorted(set(present)),
        stats_texts=stats_texts,
        surf_complete=surf_complete,
    )


def default_local_download_root(
    project: Any, config: Mapping[str, Any], task: StageTask, attempt_id: str
) -> Path:
    """The default local download root of one task attempt (never created)."""

    if not isinstance(task, StageTask):
        raise refuse(
            "service_input_invalid",
            f"task must be a StageTask, not {type(task).__name__}.",
        )
    settings = _require_mapping(config, label="config")
    root = getattr(project, "root", None)
    if not root:
        raise refuse("service_input_invalid", "the project exposes no root.")
    context = {"project_root": _text(settings.get("project_root")) or str(root)}
    paths = settings.get("paths")
    derivatives = paths.get("derivatives_dir") if isinstance(paths, Mapping) else None
    base: Path
    if isinstance(derivatives, str) and derivatives.strip():
        text = derivatives
        for _ in range(10):
            replaced = re.sub(
                r"\$\{(\w+)\}",
                lambda match: context.get(match.group(1), match.group(0)),
                text,
            )
            if replaced == text:
                break
            text = replaced
        text = os.path.expandvars(os.path.expanduser(text))
        if "${" in text:
            base = Path(root) / "derivatives"
        else:
            candidate = Path(text)
            base = candidate if candidate.is_absolute() else Path(root) / "derivatives"
    else:
        base = Path(root) / "derivatives"

    version = ImageMetadata.from_config(settings).image_version
    local_root = (
        base
        / "preprocessing"
        / "fastsurfer"
        / "adaptive"
        / version
        / "cross_sectional"
        / str(task.session_hash)
        / str(attempt_id)
        / str(task.stage)
    )
    bids_dir = getattr(project, "bids_dir", None)
    if bids_dir:
        try:
            resolved = local_root.resolve()
            bids_resolved = Path(bids_dir).resolve()
            resolved.relative_to(bids_resolved)
        except (OSError, ValueError):
            pass
        else:
            raise refuse(
                "download_root_refused",
                "the local download root resolves inside the local BIDS tree; a "
                "download never writes into BIDS.",
                local_root=str(local_root),
            )
    return local_root


def download_task_outputs(
    connection: Any,
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    task_key: str,
    attempt_id: str,
    auth: Mapping[str, Any],
    username: str,
    approval_id: str = "",
    reason: str = "",
    local_root: Any = None,
    declared_files: Optional[Mapping[str, Any]] = None,
    include_stage_logs: bool = True,
    require_act_hsvs_ready: Optional[bool] = None,
    timeout: int = 60,
    dry_run: bool = False,
    runner: Optional[Callable[[str, str, Sequence[str]], Any]] = None,
    rsync_host: str = "",
    rsync_user: str = "",
    rsync_port: Any = None,
    now: str = "",
) -> DownloadResult:
    """Download and verify one completed task; remote outputs are never altered."""

    actor = resolve_approval_actor(auth, username, _project_id(project))
    reason_text = _text(reason)
    if not dry_run:
        reason_text = _require_reason(reason)
    run = load_run(project, spec_hash)
    dag = build_run_dag(run, load_capability_evidence(project), intent=INTENT_PLAN)
    task = find_dag_task(dag, task_key, attempt_id)
    session_input = run.spec.session_for(task.subject, task.session)
    if session_input is None:
        raise refuse(
            "download_task_invalid",
            "the task's session is not part of this spec's roster.",
            task_key=task.task_key,
        )
    resolved_local = (
        Path(local_root)
        if local_root is not None
        else default_local_download_root(project, config, task, attempt_id)
    )
    bids_dir = getattr(project, "bids_dir", None)
    if bids_dir:
        try:
            resolved_local.resolve().relative_to(Path(bids_dir).resolve())
        except (OSError, ValueError):
            pass
        else:
            raise refuse(
                "download_root_refused",
                "the supplied local root resolves inside the local BIDS tree; a "
                "download never writes into BIDS.",
                local_root=str(resolved_local),
            )

    task_record = next(
        (
            item
            for item in run.state.tasks
            if item.task_key == task.task_key and item.attempt_id == attempt_id
        ),
        None,
    )
    if not dry_run and (task_record is None or task_record.status != "completed"):
        raise refuse(
            "download_task_not_completed",
            "the task is not recorded as completed in the run state; nothing is "
            "downloaded.",
            task_key=task.task_key,
            attempt_id=str(attempt_id),
            status=task_record.status if task_record else "",
        )

    require_ready = (
        bool(require_act_hsvs_ready)
        if require_act_hsvs_ready is not None
        else task.stage == STAGE_SURF
    )

    if dry_run:
        request = build_download_request(
            spec=run.spec,
            task=task,
            session_input=session_input,
            local_root=resolved_local,
            declared_files=declared_files,
            manifest_document=None,
            qc_report=QcReport(
                stage=task.stage, status="pass", act_hsvs_ready=False, required_files=()
            ),
            attempt_id=attempt_id,
            require_act_hsvs_ready=require_ready,
            dry_run=True,
            now=_text(now) or utc_now_iso(),
            timeout=timeout,
            include_stage_logs=include_stage_logs,
        )
        return download_and_verify(connection, request, runner=None)

    qc_report = evaluate_remote_task_qc(
        connection, project, spec_hash, task=task, timeout=timeout
    )
    request = build_download_request(
        spec=run.spec,
        task=task,
        session_input=session_input,
        local_root=resolved_local,
        declared_files=declared_files,
        manifest_document=None,
        qc_report=qc_report,
        attempt_id=attempt_id,
        require_act_hsvs_ready=require_ready,
        dry_run=False,
        now=_text(now) or utc_now_iso(),
        timeout=timeout,
        include_stage_logs=include_stage_logs,
    )
    effective_runner = (
        runner
        if runner is not None
        else make_rsync_download_runner(
            connection, host=rsync_host, user=rsync_user, port=rsync_port
        )
    )
    result = download_and_verify(connection, request, runner=effective_runner)
    append_action_event(
        project,
        spec_hash,
        action="download",
        actor=actor["username"],
        role=actor["role"],
        approval_id=_text(approval_id),
        reason=reason_text,
        details={
            "task_key": task.task_key,
            "attempt_id": str(attempt_id),
            "local_root": result.local_root,
            "verified_sha256": result.verified_sha256,
            "file_count": len(result.files) + len(result.stage_logs),
            "qc_status": qc_report.status,
            "act_hsvs_ready": qc_report.act_hsvs_ready,
        },
        now=now,
    )
    return result


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def _build_cleanup_request(
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    target_kind: str,
    session_id: str,
    attempt_id: str,
    download_verified_path: Any,
    cleanup_id: str,
    token: str,
    approval_id: str,
    dry_run: bool,
    timeout: int,
    state: SchedulerState,
    run: LoadedRun,
) -> CleanupRequest:
    kind = _text(target_kind)
    if kind not in ("staging", "t1prep"):
        raise refuse(
            "cleanup_target_invalid",
            "target_kind must be 'staging' or 't1prep'.",
            target_kind=kind,
        )
    identifier = _text(cleanup_id)
    if not identifier or not _SAFE_TOKEN_RE.match(identifier) or ".." in identifier:
        raise refuse(
            "cleanup_id_invalid",
            f"cleanup_id {cleanup_id!r} must match {_SAFE_TOKEN_RE.pattern} and must "
            "not contain '..'.",
            cleanup_id=str(cleanup_id),
        )
    session_key = _text(session_id)
    if session_key not in roster_session_keys(run.spec):
        raise refuse(
            "cleanup_session_invalid",
            f"session {session_key!r} is not the canonical id of a session of this run.",
            session=session_key,
            known=list(roster_session_keys(run.spec)),
        )
    if not _text(attempt_id):
        raise refuse("cleanup_attempt_invalid", "an attempt id is required.")

    work_root = _resolve_work_root(config, run.spec)
    if kind == "staging":
        target = posixpath.join(work_root, "fastsurfer", "staging", run.spec.spec_hash)
    else:
        session = next(
            item for item in run.spec.sessions if item.session_id == session_key
        )
        target = prep_work_dir(
            prep_bids_root=run.spec.remote.bids_root,
            subject=session.subject_label,
            session=session.session_label,
        )
    marker_path = run.run_dir / "cleanup_markers" / f"{identifier}.json"
    return CleanupRequest(
        spec=run.spec,
        work_root=work_root,
        target=target,
        cleanup_id=identifier,
        attempt_id=_text(attempt_id),
        session_id=session_key,
        download_verified_path=download_verified_path,
        local_marker_path=marker_path,
        token=token,
        approval_id=_text(approval_id),
        state=state,
        now=utc_now_iso(),
        dry_run=dry_run,
        timeout=timeout,
    )


def build_cleanup_request(
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    target_kind: str,
    session_id: str,
    attempt_id: str,
    download_verified_path: Any,
    cleanup_id: str,
    token: str,
    approval_id: str,
    dry_run: bool,
    timeout: int = 60,
) -> CleanupRequest:
    """Build one cleanup request against the **persisted** run state (pure)."""

    run = load_run(project, spec_hash)
    return _build_cleanup_request(
        project,
        config,
        spec_hash,
        target_kind=target_kind,
        session_id=session_id,
        attempt_id=attempt_id,
        download_verified_path=download_verified_path,
        cleanup_id=cleanup_id,
        token=token,
        approval_id=approval_id,
        dry_run=dry_run,
        timeout=timeout,
        state=run.state,
        run=run,
    )


def _validate_cleanup_preconditions(
    project: Any,
    *,
    cleanup_id: str,
    token: str,
    approval_id: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
) -> Tuple[Dict[str, Any], str, str]:
    """The local gates shared by :func:`preview_cleanup` and :func:`execute_cleanup`.

    Both entry points run exactly these gates in exactly this order, so a
    request that a preview refuses is also refused by the execution and with the
    same code.  Only the remote checks (``realpath``, the remote lock probe and
    the removal itself) and the ``cleaning`` serialisation flag are exclusive to
    the execution path.
    """

    actor = resolve_admin_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    approval = _text(approval_id)
    if not approval:
        raise refuse(
            "cleanup_approval_missing", "a cleanup requires an explicit approval id."
        )
    identifier = _text(cleanup_id)
    if _text(token) != f"CLEANUP {identifier}":
        raise refuse(
            "cleanup_token_invalid",
            f"cleanup requires the typed token 'CLEANUP {identifier}'.",
            expected=f"CLEANUP {identifier}",
        )
    return actor, reason_text, approval


def _assert_cleanup_marker_absent(run: LoadedRun, cleanup_id: str) -> Path:
    """Refuse a ``cleanup_id`` whose local audit marker already exists."""

    marker_path = run.run_dir / "cleanup_markers" / f"{_text(cleanup_id)}.json"
    if marker_path.exists():
        raise refuse(
            "cleanup_marker_exists",
            f"a cleanup marker already exists at {marker_path}; a cleanup audit "
            "marker is never overwritten, so every cleanup needs a fresh "
            "cleanup_id.",
            path=str(marker_path),
        )
    return marker_path


def preview_cleanup(
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    target_kind: str,
    session_id: str,
    attempt_id: str,
    download_verified_path: Any,
    cleanup_id: str,
    token: str,
    approval_id: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    timeout: int = 60,
) -> CleanupResult:
    """Preview one cleanup; **no connection exists** and nothing is written.

    Every local pre-condition of :func:`execute_cleanup` is enforced here with
    the same code: a fresh administrator account, a non-empty ``approval_id``, a
    reason of at least ten characters, the exact typed token, an absent local
    cleanup marker, a valid ``target_kind`` / ``cleanup_id`` / ``session_id``,
    and -- through ``cleanup_staging(dry_run=True)`` -- the token, marker,
    session-idle and state-binding gates.  The remote-only checks (``realpath``,
    the remote lock probe and the removal itself) never run in a preview.
    """

    _actor, _reason_text, approval = _validate_cleanup_preconditions(
        project,
        cleanup_id=cleanup_id,
        token=token,
        approval_id=approval_id,
        reason=reason,
        auth=auth,
        username=username,
    )
    run = load_run(project, spec_hash)
    _assert_cleanup_marker_absent(run, cleanup_id)
    request = _build_cleanup_request(
        project,
        config,
        spec_hash,
        target_kind=target_kind,
        session_id=session_id,
        attempt_id=attempt_id,
        download_verified_path=download_verified_path,
        cleanup_id=cleanup_id,
        token=token,
        approval_id=approval,
        dry_run=True,
        timeout=timeout,
        state=run.state,
        run=run,
    )
    return cleanup_staging(None, request)


def execute_cleanup(
    connection: Any,
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    *,
    target_kind: str,
    session_id: str,
    attempt_id: str,
    download_verified_path: Any,
    cleanup_id: str,
    token: str,
    approval_id: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    timeout: int = 60,
    now: str = "",
) -> CleanupResult:
    """Execute one cleanup under a local serialisation lock and a cleaning flag."""

    actor, reason_text, approval = _validate_cleanup_preconditions(
        project,
        cleanup_id=cleanup_id,
        token=token,
        approval_id=approval_id,
        reason=reason,
        auth=auth,
        username=username,
    )
    run = load_run(project, spec_hash)
    _assert_cleanup_marker_absent(run, cleanup_id)

    lock_path = run.run_dir / "cleanup.lock"
    with file_lock(lock_path):
        latest = _read_meta(run.meta_path)
        if bool(latest.get("cleaning")):
            raise refuse(
                "run_cleanup_in_progress",
                "another cleanup is already in progress for this run.",
                spec_hash=run.spec.spec_hash,
            )
        expected_meta_hash = _meta_hash(latest)
        latest["cleaning"] = True
        save_run_meta(project, spec_hash, latest, expected_meta_hash)
        try:
            state = load_state(run.state_path)
            request = _build_cleanup_request(
                project,
                config,
                spec_hash,
                target_kind=target_kind,
                session_id=session_id,
                attempt_id=attempt_id,
                download_verified_path=download_verified_path,
                cleanup_id=cleanup_id,
                token=token,
                approval_id=approval,
                dry_run=False,
                timeout=timeout,
                state=state,
                run=run,
            )
            result = cleanup_staging(connection, request)
            append_action_event(
                project,
                spec_hash,
                action="cleanup",
                actor=actor["username"],
                role=actor["role"],
                approval_id=approval,
                reason=reason_text,
                details={
                    "cleanup_id": result.cleanup_id,
                    "target": result.target,
                    "command": result.command,
                    "marker_path": result.marker_path,
                    "evidence_hashes": [
                        item.evidence_hash
                        for item in result.evidence
                        if hasattr(item, "evidence_hash")
                    ],
                },
                now=now,
            )
        finally:
            try:
                current = _read_meta(run.meta_path)
                current_expected = _meta_hash(current)
                current["cleaning"] = False
                save_run_meta(project, spec_hash, current, current_expected)
            except ServiceRefusal:
                pass  # never mask the cleanup outcome
        return result


def clear_stuck_cleaning_flag(
    project: Any,
    spec_hash: str,
    *,
    reason: str,
    approval_id: str,
    auth: Mapping[str, Any],
    username: str,
    now: str = "",
) -> Dict[str, Any]:
    """Clear a ``cleaning`` flag left behind by a controller that died mid-cleanup.

    Administrator only, with a documented reason and an explicit approval id.
    The local ``cleanup.lock`` is taken first, so this serialises with any live
    cleanup: if a real cleanup still holds the lock this waits and then observes
    that the flag has already been cleared, which is reported as an idempotent
    no-op with no audit event.
    """

    actor = resolve_admin_actor(auth, username, _project_id(project))
    reason_text = _require_reason(reason)
    approval = _text(approval_id)
    if not approval:
        raise refuse(
            "cleanup_approval_missing",
            "clearing a stuck cleaning flag requires an explicit approval id.",
        )
    digest = _require_sha256(spec_hash, label="spec_hash")
    run_dir = runs_root(project) / digest
    meta_path = run_dir / "run_meta.json"
    if not meta_path.is_file():
        raise refuse(
            "run_not_found",
            f"no run exists for spec {digest}.",
            spec_hash=digest,
            path=str(run_dir),
        )
    with file_lock(run_dir / "cleanup.lock"):
        meta = _read_meta(meta_path)
        if not bool(meta.get("cleaning")):
            return {
                "cleared": False,
                "cleaning": False,
                "spec_hash": digest,
                "reason": reason_text,
                "approval_id": approval,
                "cleared_by": actor["username"],
            }
        expected_meta_hash = _meta_hash(meta)
        meta["cleaning"] = False
        new_hash = save_run_meta(project, spec_hash, meta, expected_meta_hash)
        append_action_event(
            project,
            spec_hash,
            action="clear_cleaning_flag",
            actor=actor["username"],
            role=actor["role"],
            approval_id=approval,
            reason=reason_text,
            details={"spec_hash": digest, "previous_cleaning": True},
            now=now,
        )
    return {
        "cleared": True,
        "cleaning": False,
        "spec_hash": digest,
        "meta_hash": new_hash,
        "reason": reason_text,
        "approval_id": approval,
        "cleared_by": actor["username"],
    }
