"""Pure, Streamlit-free helpers for the FastSurfer ACT-HSVS workflow pages.

This module deliberately contains **no** Streamlit import and creates **no**
Streamlit widget: every function takes explicit arguments and returns plain
data.  That keeps it out of the A3 shared-helper registry (there is nothing to
discover) and keeps every widget call in the six page modules where the help
registry can see it.

What lives here
---------------
* session-state key / navigation constants shared by the six pages,
* a lazy :func:`open_hpc_connection` factory (the transport modules are only
  imported when a button handler really opens a connection),
* status-badge and error-text formatting,
* row builders that turn service objects into ``list[dict]`` tables,
* small bridges (approved T1 plan, verified-bundle path, cleanup signature)
  that combine stage-2a/2b-i services without ever touching a transport.

Nothing here opens a network connection, writes a project file or reads real
study data; every path is derived from the supplied project / configuration.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_approvals import (
    ServiceRefusal,
    require_current_input_approvals,
)
from .fastsurfer_cohort_view import (
    enumerate_session_t1,
    identity_evidence_for_session,
)
from .fastsurfer_run_service import LoadedRun, list_runs, load_run
from .fastsurfer_spec import (
    EVIDENCE_SYNTHETIC,
    INTENT_EXECUTE,
    ImageCapabilityEvidence,
    ImagePin,
)
from .fastsurfer_t1 import T1PrepPlan, build_t1_prep_plan
from .fastsurfer_t1_runner import expand_remote_path, source_bids_root_for
from .fastsurfer_transfer import DOWNLOAD_VERIFIED_FILENAME
from .fastsurfer_workflow import ImageMetadata, build_image_pin

__all__ = [
    "SESSION_KEY_SPEC_HASH",
    "PAGE_OPTIONS",
    "MODULES",
    "BADGE_NOT_STARTED",
    "BADGE_IN_PROGRESS",
    "BADGE_COMPLETED",
    "BADGE_FAILED",
    "open_hpc_connection",
    "session_username",
    "short_hash",
    "safe_error_text",
    "session_status_badge",
    "aggregate_session_status",
    "local_session_status_map",
    "build_approved_t1_plan",
    "verified_t1_bundle_path",
    "new_cleanup_id",
    "cleanup_preview_signature",
    "dashboard_rows",
    "pool_rows",
    "task_status_rows",
    "unconfirmed_rows",
    "prep_state_rows",
    "run_selector_labels",
    "run_summary_rows",
    "run_pools",
    "run_limits",
    "next_snapshot_sequence",
    "default_download_marker_path",
    "find_download_verified_path",
    "attempt_id_for_task",
    "current_attempt_map",
    "attempt_rows",
    "refusal_summary_rows",
    "action_rows",
    "blocked_rows",
    "qc_rows",
    "capability_rows",
    "t1_plan_rows",
    "upload_report_rows",
    "execute_capability_gate",
    "json_preview",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Session-state key that carries the selected run across the six pages.
SESSION_KEY_SPEC_HASH = "fastsurfer_selected_spec_hash"

#: The six sidebar navigation labels, in navigation order.  ``app.py`` renders
#: exactly these literals in its ``Preprocessing:`` selectbox.
PAGE_OPTIONS: Tuple[str, ...] = (
    "FastSurfer Dashboard",
    "FastSurfer Upload & T1 Prep",
    "FastSurfer Processing",
    "FastSurfer Monitoring",
    "FastSurfer Download",
    "FastSurfer Cleanup",
)

#: ``label -> (module_name, filename)`` used by ``app.py`` dispatch.
MODULES: Mapping[str, Tuple[str, str]] = {
    "FastSurfer Dashboard": ("fastsurfer_dashboard", "00_fastsurfer_dashboard.py"),
    "FastSurfer Upload & T1 Prep": ("fastsurfer_upload", "01_fastsurfer_upload.py"),
    "FastSurfer Processing": ("fastsurfer_processing", "02_fastsurfer_processing.py"),
    "FastSurfer Monitoring": ("fastsurfer_monitoring", "03_fastsurfer_monitoring.py"),
    "FastSurfer Download": ("fastsurfer_download", "04_fastsurfer_download.py"),
    "FastSurfer Cleanup": ("fastsurfer_cleanup", "05_fastsurfer_cleanup.py"),
}

BADGE_NOT_STARTED = "⚪ not started"
BADGE_IN_PROGRESS = "🔄 in progress"
BADGE_COMPLETED = "✅ completed"
BADGE_FAILED = "❌ failed"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_MAX_ERROR_CHARS = 2000
_UNCERTAIN_PREFIX = (
    "UNCERTAIN SUBMISSION — reconciliation required. Do NOT resubmit."
)

_IN_PROGRESS_STATES = frozenset(
    {"running", "pending", "submitted", "planned", "queued", "configuring", "completing"}
)
_FAILED_STATES = frozenset(
    {"failed", "cancelled", "canceled", "timeout", "timelimit", "nodefail", "outofmemory"}
)


# ---------------------------------------------------------------------------
# Connection factory (lazy; only ever used inside a button handler)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def open_hpc_connection(config: Mapping[str, Any]):
    """Yield a connected :class:`utils.hpc.HPCConnection`.

    ``utils.hpc`` is imported **inside** this function so importing this module
    never pulls in the transport (and never needs ``paramiko``).  The connection
    is always closed on the way out; a failing ``connect()`` never masks its own
    error because ``disconnect()`` is best-effort.
    """

    from .hpc import HPCConfig, HPCConnection

    connection = HPCConnection(HPCConfig.from_config(dict(config)))
    try:
        connection.connect()
        yield connection
    finally:
        try:
            connection.disconnect()
        except Exception:  # noqa: BLE001 - never mask the original outcome
            pass


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def session_username(user: Optional[Mapping[str, Any]]) -> str:
    """The username of a session user mapping, or ``""``."""

    if not isinstance(user, Mapping):
        return ""
    return str(user.get("username") or "").strip()


def short_hash(value: Any, n: int = 12) -> str:
    """A safe ``n``-character prefix of a non-empty string, else ``""``."""

    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise ValueError("n must be a positive integer")
    text = str(value or "")
    if not text:
        return ""
    return text[:n]


def _clean(text: Any) -> str:
    """Strip control characters and collapse the result to one line."""

    return _CONTROL_RE.sub(" ", str(text if text is not None else "")).strip()


def _refusal_lines(refusals: Any) -> List[str]:
    lines: List[str] = []
    for item in tuple(refusals or ()):
        code = ""
        message = ""
        if isinstance(item, Mapping):
            code = _clean(item.get("code"))
            message = _clean(item.get("message"))
        else:
            code = _clean(getattr(item, "code", ""))
            message = _clean(getattr(item, "message", ""))
        if code and message:
            lines.append(f"[{code}] {message}")
        elif code:
            lines.append(f"[{code}]")
        elif message:
            lines.append(message)
    return lines


def safe_error_text(exc: BaseException) -> str:
    """A short, traceback-free, secret-free rendering of a refusal or error."""

    if not isinstance(exc, BaseException):
        return _clean(exc)[:_MAX_ERROR_CHARS]

    from .fastsurfer_refusals import ReconciliationRequired
    from .fastsurfer_t1_runner import T1PrepReconciliationRequired

    parts: List[str] = []
    if isinstance(exc, (T1PrepReconciliationRequired, ReconciliationRequired)):
        parts.append(_UNCERTAIN_PREFIX)

    if isinstance(exc, ServiceRefusal):
        parts.append(f"[{_clean(exc.code)}] {_clean(exc.message)}")
        parts.extend(_refusal_lines(exc.refusals))
    else:
        refusals = getattr(exc, "refusals", None)
        if refusals:
            parts.extend(_refusal_lines(refusals))
        else:
            parts.append(f"{type(exc).__name__}: {_clean(exc)[:400]}")

    text = " ".join(part for part in parts if part)
    if not text:
        text = f"{type(exc).__name__}"
    if len(text) > _MAX_ERROR_CHARS:
        text = text[: _MAX_ERROR_CHARS - 3] + "..."
    return text


def session_status_badge(
    status: str,
    *,
    identity_status: str = "",
    included: bool = True,
    excluded_reason: str = "",
) -> str:
    """The traffic-light badge of one session.

    An ``excluded_reason`` (a ``bids_excluded`` label) always wins and renders
    the word ``Excluded`` so an operator can never mistake an excluded session
    for a merely unfinished one.  ``identity_status`` never changes the badge:
    an identity review is reported in the Identity column of the dashboard, not
    as a completion state.
    """

    reason = _clean(excluded_reason)
    if reason:
        return f"⛔ Excluded ({reason})"
    if not included:
        return BADGE_NOT_STARTED

    token = _clean(status).lower()
    if not token:
        return BADGE_NOT_STARTED
    if token == "completed":
        return BADGE_COMPLETED
    if token in _IN_PROGRESS_STATES:
        return BADGE_IN_PROGRESS
    if token in _FAILED_STATES:
        return BADGE_FAILED
    return BADGE_NOT_STARTED


def aggregate_session_status(statuses: Sequence[str]) -> str:
    """Collapse per-task statuses into one session status token."""

    tokens = {_clean(item).lower() for item in tuple(statuses or ()) if _clean(item)}
    if not tokens:
        return "not_started"
    if tokens & _FAILED_STATES:
        return "failed"
    if tokens & _IN_PROGRESS_STATES:
        return "running"
    if tokens == {"completed"}:
        return "completed"
    return "not_started"


def current_attempt_map(run: LoadedRun) -> Dict[str, str]:
    """``{task_key: attempt_id}`` for the current attempt of every task."""

    meta = getattr(run, "meta", {}) or {}
    attempts = meta.get("attempts")
    default = meta.get("default_attempt")
    default_id = ""
    if isinstance(default, Mapping):
        default_id = _clean(default.get("attempt_id"))
    mapping: Dict[str, str] = {}
    for session in getattr(getattr(run, "spec", None), "sessions", ()) or ():
        session_id = getattr(session, "session_id", "")
        for stage in ("seg", "surf"):
            task_key = f"{session_id}/{stage}"
            record = attempts.get(task_key) if isinstance(attempts, Mapping) else None
            attempt_id = ""
            if isinstance(record, Mapping):
                attempt_id = _clean(record.get("attempt_id"))
            mapping[task_key] = attempt_id or default_id
    return mapping


def attempt_id_for_task(run: LoadedRun, task_key: str) -> str:
    """The current attempt id of one task key (``""`` when unknown)."""

    return current_attempt_map(run).get(_clean(task_key), "")


def attempt_rows(run: LoadedRun) -> List[Dict[str, Any]]:
    """One row per task that carries a registered attempt."""

    meta = getattr(run, "meta", {}) or {}
    attempts = meta.get("attempts")
    rows: List[Dict[str, Any]] = []
    if isinstance(attempts, Mapping):
        for task_key in sorted(attempts):
            record = attempts[task_key]
            if not isinstance(record, Mapping):
                continue
            rows.append(
                {
                    "Task": _clean(task_key),
                    "Attempt": _clean(record.get("attempt_id")),
                    "Reason": _clean(record.get("reason")),
                    "Approval": short_hash(record.get("approval_id")),
                }
            )
    return rows


# ---------------------------------------------------------------------------
# Local run summaries
# ---------------------------------------------------------------------------


def run_selector_labels(project: Any) -> Tuple[Dict[str, str], List[str]]:
    """``(label -> spec_hash, ordered labels)`` for every valid local run."""

    mapping: Dict[str, str] = {}
    labels: List[str] = []
    for summary in list_runs(project):
        if not isinstance(summary, Mapping):
            continue
        spec_hash = _clean(summary.get("spec_hash")).lower()
        if not _SHA256_RE.match(spec_hash):
            continue  # a corrupt run directory is never offered as a selection
        created_at = _clean(summary.get("created_at")) or "unknown time"
        session_count = summary.get("session_count")
        try:
            count = int(session_count)
        except (TypeError, ValueError):
            count = 0
        label = f"{short_hash(spec_hash)} · {created_at} · {count} sessions"
        if label in mapping:
            label = f"{label} · {spec_hash[-6:]}"
        mapping[label] = spec_hash
        labels.append(label)
    return mapping, labels


def run_summary_rows(project: Any) -> List[Dict[str, Any]]:
    """A transparent table of every local run directory, including broken ones."""

    rows: List[Dict[str, Any]] = []
    for summary in list_runs(project):
        if not isinstance(summary, Mapping):
            continue
        rows.append(
            {
                "Spec": short_hash(summary.get("spec_hash")),
                "Created": _clean(summary.get("created_at")),
                "Created by": _clean(summary.get("created_by")),
                "Sessions": summary.get("session_count", 0),
                "Cleaning": "yes" if summary.get("cleaning") else "no",
                "Error": _clean(summary.get("error")),
            }
        )
    return rows


def run_pools(run: LoadedRun) -> Tuple[Any, ...]:
    """The pool capability records a run was created with."""

    from .fastsurfer_spec import PoolCapability

    payload = (getattr(run, "meta", {}) or {}).get("pools")
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        return ()
    pools = []
    for item in payload:
        try:
            pools.append(PoolCapability.from_dict(item))
        except Exception:  # noqa: BLE001 - a damaged record is never invented
            continue
    return tuple(pools)


def run_limits(run: LoadedRun) -> Any:
    """The caps-only limit snapshot a run was created with."""

    from .fastsurfer_run_service import caps_limit_snapshot

    return caps_limit_snapshot((getattr(run, "meta", {}) or {}).get("limits_caps") or {})


def next_snapshot_sequence(run: LoadedRun, *, floor: int = 0) -> int:
    """A sequence number strictly newer than every applied one."""

    meta = getattr(run, "meta", {}) or {}
    state = getattr(run, "state", None)
    applied = max(
        int(meta.get("last_poll_sequence", 0) or 0),
        int(getattr(state, "last_sequence", 0) or 0),
        int(floor or 0),
    )
    return applied + 1


def local_session_status_map(project: Any) -> Dict[str, str]:
    """``{session_id: status}`` aggregated from every local run state.

    Local files only: no transport is opened and nothing is written.
    """

    per_session: Dict[str, List[str]] = {}
    for summary in list_runs(project):
        if not isinstance(summary, Mapping):
            continue
        spec_hash = _clean(summary.get("spec_hash")).lower()
        if not _SHA256_RE.match(spec_hash):
            continue
        try:
            run = load_run(project, spec_hash)
        except Exception:  # noqa: BLE001 - one unreadable run never breaks the scan
            continue
        for task_key, attempt_id in current_attempt_map(run).items():
            session_id = task_key.rsplit("/", 1)[0]
            statuses = per_session.setdefault(session_id, [])
            for task in run.state.tasks:
                if task.task_key == task_key and task.attempt_id == attempt_id:
                    statuses.append(str(task.status))
    return {
        session_id: aggregate_session_status(statuses)
        for session_id, statuses in per_session.items()
    }


# ---------------------------------------------------------------------------
# Bridges to the stage-2a / 2b-i services
# ---------------------------------------------------------------------------


def build_approved_t1_plan(
    project: Any,
    config: Mapping[str, Any],
    subject: str,
    session: str,
    *,
    inventory_hash: str,
    auth: Optional[Mapping[str, Any]] = None,
) -> T1PrepPlan:
    """Build one T1 preparation plan **only** from current input approvals.

    A plan is never produced for an input that is not currently approved: the
    currency check runs first and its refusal propagates unchanged.  The runs
    handed to the plan carry the approved identity status because
    ``require_current_input_approvals`` has just proved that a current identity
    approval (or an explicit pilot include) covers this exact evidence.
    """

    work_root = expand_remote_path(config, config["hpc"]["remote_paths"]["work"])
    runs = enumerate_session_t1(project, subject, session)
    evidence = identity_evidence_for_session(project, subject, session)
    current = require_current_input_approvals(
        project,
        subject=subject,
        session=session,
        current_runs=runs,
        identity_evidence_sha256=evidence["identity_evidence_sha256"],
        allow_pilot_identity=True,
        auth=auth,
    )
    source_root = source_bids_root_for(
        work_root=work_root, inventory_hash=inventory_hash
    )
    approved_runs = tuple(
        run.with_identity(status="approved", flags=()) for run in runs
    )
    return build_t1_prep_plan(
        config=config,
        work_root=work_root,
        source_bids_root=source_root,
        inventory_hash=inventory_hash,
        subject=subject,
        session=session,
        runs=approved_runs,
        geometry_approval_id=current.geometry_approval_id,
        identity_approval_id=current.identity_approval_id,
        single_run_exception=current.single_run_exception,
    )


def verified_t1_bundle_path(project: Any, inventory_hash: str) -> Path:
    """The local verified-T1 bundle path of one inventory (never created)."""

    digest = _clean(inventory_hash).lower()
    if not _SHA256_RE.match(digest):
        raise ValueError("inventory_hash must be 64 lowercase hex characters")
    return (
        Path(project.root)
        / ".neuconn"
        / "fastsurfer"
        / "t1_verified"
        / f"{digest}.json"
    )


def new_cleanup_id(target_kind: str) -> str:
    """A fresh, safe cleanup reference id for one target kind."""

    kind = _clean(target_kind)
    if kind not in ("staging", "t1prep"):
        raise ValueError("target_kind must be 'staging' or 't1prep'")
    return f"cl-{kind}-{uuid.uuid4().hex[:12]}"


def cleanup_preview_signature(
    *,
    spec_hash: str,
    target_kind: str,
    session_id: str,
    attempt_id: str,
    download_verified_path: str,
    cleanup_id: str,
    token: str,
    approval_id: str,
    reason: str,
) -> str:
    """A canonical hash of every field that decides whether a preview is valid.

    Changing **any** field invalidates an earlier preview, so the execute button
    can be disabled whenever the form no longer matches what was previewed.
    """

    from .fastsurfer_approvals import hash_payload

    return hash_payload(
        {
            "spec_hash": _clean(spec_hash),
            "target_kind": _clean(target_kind),
            "session_id": _clean(session_id),
            "attempt_id": _clean(attempt_id),
            "download_verified_path": _clean(download_verified_path),
            "cleanup_id": _clean(cleanup_id),
            "token": _clean(token),
            "approval_id": _clean(approval_id),
            "reason": _clean(reason),
        }
    )


def execute_capability_gate(
    project: Any,
    config: Mapping[str, Any],
    evidence_set: Any,
) -> Dict[str, Any]:
    """Whether real execution is authorised for the recorded image target.

    ``2.6.1`` is a target pin, never capability evidence: the gate only passes
    when recorded (non-synthetic) evidence matches the pinned image identity.
    """

    from .fastsurfer_run_service import load_image_target
    from .fastsurfer_spec import assert_image_capability

    result: Dict[str, Any] = {
        "cuda_ok": False,
        "cpu_ok": False,
        "ready": False,
        "messages": [],
        "synthetic_present": False,
        "target": None,
    }
    records = tuple(getattr(evidence_set, "records", ()) or ())
    result["synthetic_present"] = any(
        getattr(record, "evidence_kind", "") == EVIDENCE_SYNTHETIC
        for record in records
    )
    target = load_image_target(project)
    result["target"] = target
    if target is None:
        result["messages"].append(
            "no image target is recorded; record the remote SIF path and its "
            "SHA-256 before any execution can be authorised."
        )
        return result

    try:
        pin: ImagePin = build_image_pin(
            config=config,
            sif_path=str(target.get("sif_path", "")),
            sif_sha256=str(target.get("sif_sha256", "")),
            intent=INTENT_EXECUTE,
        )
    except Exception as exc:  # noqa: BLE001 - a bad target is a blocked gate
        result["messages"].append(safe_error_text(exc))
        return result

    for device, need_nv, need_surfaces, key in (
        ("cuda", True, False, "cuda_ok"),
        ("cpu", False, True, "cpu_ok"),
    ):
        try:
            assert_image_capability(
                pin=pin,
                device=device,
                evidence=evidence_set,
                need_surfaces=need_surfaces,
                need_nv=need_nv,
                intent=INTENT_EXECUTE,
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is a blocked gate
            result["messages"].append(f"{device}: {safe_error_text(exc)}")
            continue
        result[key] = True

    result["ready"] = bool(result["cuda_ok"] and result["cpu_ok"])
    return result


# ---------------------------------------------------------------------------
# Download marker paths
# ---------------------------------------------------------------------------


def default_download_marker_path(
    project: Any,
    config: Mapping[str, Any],
    version: str,
    session_hash: str,
    attempt_id: str,
    stage: str,
) -> Path:
    """The default local ``DOWNLOAD_VERIFIED.json`` path of one task attempt.

    Mirrors ``fastsurfer_run_service.default_local_download_root`` exactly; the
    unit tests assert the two agree for a real :class:`StageTask`.
    """

    root = Path(getattr(project, "root"))
    settings = config if isinstance(config, Mapping) else {}
    context = {
        "project_root": _clean(settings.get("project_root")) or str(root),
    }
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
            base = root / "derivatives"
        else:
            candidate = Path(text)
            base = candidate if candidate.is_absolute() else root / "derivatives"
    else:
        base = root / "derivatives"

    local_root = (
        base
        / "preprocessing"
        / "fastsurfer"
        / "adaptive"
        / str(version)
        / "cross_sectional"
        / str(session_hash)
        / str(attempt_id)
        / str(stage)
    )
    return local_root / DOWNLOAD_VERIFIED_FILENAME


def find_download_verified_path(
    project: Any,
    config: Mapping[str, Any],
    spec_hash: str,
    task_key: str,
    attempt_id: str,
    override_root: str = "",
) -> str:
    """The expected local marker path of one task attempt (never created).

    An explicit ``override_root`` wins; otherwise the path is derived from the
    run's own session hash and stage with the same formula the download service
    uses.
    """

    override = _clean(override_root)
    if override:
        return str(Path(override) / DOWNLOAD_VERIFIED_FILENAME)

    session_id, _, stage = _clean(task_key).rpartition("/")
    if not session_id or not stage:
        return ""
    run = load_run(project, spec_hash)
    subject, _, session = session_id.partition("/")
    session_input = run.spec.session_for(subject, session)
    if session_input is None:
        return ""
    version = ImageMetadata.from_config(config).image_version
    return str(
        default_download_marker_path(
            project,
            config,
            version,
            session_input.session_hash,
            attempt_id,
            stage,
        )
    )


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def dashboard_rows(
    project: Any,
    config: Mapping[str, Any],
    inventory: Any,
    excluded_labels: Mapping[str, str],
    local_session_status: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """One dashboard row per session of a local cohort inventory."""

    rows: List[Dict[str, Any]] = []
    statuses = dict(local_session_status or {})
    labels = dict(excluded_labels or {})
    for entry in tuple(getattr(inventory, "entries", ()) or ()):
        session_id = f"{entry.subject}/{entry.session}"
        excluded_reason = _clean(labels.get(session_id, ""))
        approvals_current = False
        approval_status = "not checked"
        try:
            runs = enumerate_session_t1(project, entry.subject, entry.session)
            evidence = identity_evidence_for_session(
                project, entry.subject, entry.session
            )
            require_current_input_approvals(
                project,
                subject=entry.subject,
                session=entry.session,
                current_runs=runs,
                identity_evidence_sha256=evidence["identity_evidence_sha256"],
                allow_pilot_identity=True,
            )
            approvals_current = True
            approval_status = "current"
        except ServiceRefusal as exc:
            approval_status = _clean(exc.code) or "refused"
        except Exception as exc:  # noqa: BLE001 - a scan never breaks the table
            approval_status = type(exc).__name__

        rows.append(
            {
                "Subject": _clean(entry.subject),
                "Session": _clean(entry.session),
                "Session id": session_id,
                "Group": _clean(entry.group),
                "Identity": (
                    "review required"
                    if _clean(entry.identity_status) == "review_required"
                    else _clean(entry.identity_status)
                ),
                "Status": session_status_badge(
                    statuses.get(session_id, "not_started"),
                    identity_status=_clean(entry.identity_status),
                    included=bool(entry.included),
                    excluded_reason=excluded_reason,
                ),
                "Approvals current": "yes" if approvals_current else "no",
                "Approval status": approval_status,
                "Included": "yes" if entry.included else "no",
                "Excluded reason": excluded_reason,
            }
        )
    return rows


def pool_rows(pools: Sequence[Any]) -> List[Dict[str, Any]]:
    """One row per recorded pool capability."""

    rows: List[Dict[str, Any]] = []
    for pool in tuple(pools or ()):
        nodes = tuple(getattr(pool, "nodes", ()) or ())
        rows.append(
            {
                "Partition": _clean(getattr(pool, "partition", "")),
                "Device class": _clean(getattr(pool, "device_class", "")),
                "Verified": "yes" if getattr(pool, "verified", False) else "no",
                "GRES": _clean(getattr(pool, "gres", "")),
                "Time limit": _clean(getattr(pool, "time_limit", "")),
                "Nodes": len(nodes),
                "Notes": "; ".join(_clean(item) for item in tuple(getattr(pool, "notes", ()) or ())),
            }
        )
    return rows


def task_status_rows(run: LoadedRun) -> List[Dict[str, Any]]:
    """One row per ``(session, stage)`` task of a loaded run."""

    attempts = current_attempt_map(run)
    rows: List[Dict[str, Any]] = []
    for session in tuple(getattr(getattr(run, "spec", None), "sessions", ()) or ()):
        session_id = getattr(session, "session_id", "")
        for stage in ("seg", "surf"):
            task_key = f"{session_id}/{stage}"
            attempt_id = attempts.get(task_key, "")
            submission = None
            for record in run.state.submissions:
                if record.task_key == task_key and record.attempt_id == attempt_id:
                    submission = record
            observation = None
            for task in run.state.tasks:
                if task.task_key == task_key and task.attempt_id == attempt_id:
                    observation = task
            rows.append(
                {
                    "Task": task_key,
                    "Attempt": attempt_id,
                    "Stage": stage,
                    "Submission phase": _clean(getattr(submission, "phase", "")),
                    "Observed status": _clean(getattr(observation, "status", "")),
                    "Badge": session_status_badge(
                        _clean(getattr(observation, "status", "")) or "not_started"
                    ),
                    "Job ID": _clean(getattr(observation, "job_id", ""))
                    or _clean(getattr(submission, "job_id", "")),
                    "Pool": _clean(getattr(observation, "pool", ""))
                    or _clean(getattr(submission, "pool", "")),
                    "Partition": _clean(getattr(submission, "partition", "")),
                    "Manifest verified": (
                        "yes" if getattr(observation, "manifest_verified", False) else "no"
                    ),
                    "Error kind": _clean(getattr(observation, "error_kind", "")),
                }
            )
    return rows


def unconfirmed_rows(run: LoadedRun) -> List[Dict[str, Any]]:
    """Every ``planned`` / ``uncertain`` submission record of a run."""

    rows: List[Dict[str, Any]] = []
    for record in run.state.submissions:
        if _clean(record.phase) not in ("planned", "uncertain"):
            continue
        rows.append(
            {
                "Submission key": _clean(record.submission_key),
                "Task": _clean(record.task_key),
                "Attempt": _clean(record.attempt_id),
                "Phase": _clean(record.phase),
                "Job ID": _clean(record.job_id),
                "Note": _clean(record.note),
            }
        )
    return rows


def prep_state_rows(prep_state: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """One row per T1 preparation record."""

    records = prep_state.get("records") if isinstance(prep_state, Mapping) else None
    rows: List[Dict[str, Any]] = []
    if not isinstance(records, Mapping):
        return rows
    for key in sorted(records):
        record = records[key]
        if not isinstance(record, Mapping):
            continue
        rows.append(
            {
                "Record": _clean(key),
                "Session": _clean(record.get("session_id")),
                "Plan": short_hash(record.get("plan_hash")),
                "Attempt": _clean(record.get("prep_attempt_id")),
                "Phase": _clean(record.get("phase")),
                "Job ID": _clean(record.get("job_id")),
                "Job name": _clean(record.get("job_name")),
                "Note": _clean(record.get("note")),
            }
        )
    return rows


def refusal_summary_rows(refusals: Iterable[Any]) -> List[Dict[str, Any]]:
    """``{Code, Message}`` rows for any mixture of refusal objects and dicts."""

    rows: List[Dict[str, Any]] = []
    for item in tuple(refusals or ()):
        if isinstance(item, Mapping):
            code = _clean(item.get("code"))
            message = _clean(item.get("message"))
        else:
            code = _clean(getattr(item, "code", ""))
            message = _clean(getattr(item, "message", ""))
        rows.append({"Code": code, "Message": message})
    return rows


def action_rows(decision: Any) -> List[Dict[str, Any]]:
    """One row per recommended submission action."""

    rows: List[Dict[str, Any]] = []
    for action in tuple(getattr(decision, "actions", ()) or ()):
        rows.append(
            {
                "Action key": _clean(getattr(action, "action_key", "")),
                "Task": _clean(getattr(action, "task_key", "")),
                "Attempt": _clean(getattr(action, "attempt_id", "")),
                "Pool": _clean(getattr(action, "pool", "")),
                "Partition": _clean(getattr(action, "partition", "")),
                "GRES": _clean(getattr(action, "gres", "")),
                "Upstream": _clean(getattr(action, "upstream_task_key", "")),
            }
        )
    return rows


def blocked_rows(decision: Any) -> List[Dict[str, Any]]:
    """One row per blocked task of a scheduler decision."""

    rows: List[Dict[str, Any]] = []
    for item in tuple(getattr(decision, "blocked", ()) or ()):
        rows.append(
            {
                "Task": _clean(getattr(item, "task_key", "")),
                "Attempt": _clean(getattr(item, "attempt_id", "")),
                "Stage": _clean(getattr(item, "stage", "")),
                "Reason": _clean(getattr(item, "reason", "")),
                "Detail": _clean(getattr(item, "detail", "")),
            }
        )
    return rows


def qc_rows(report: Any) -> List[Dict[str, Any]]:
    """One row per QC finding."""

    rows: List[Dict[str, Any]] = []
    for finding in tuple(getattr(report, "findings", ()) or ()):
        rows.append(
            {
                "Severity": _clean(getattr(finding, "severity", "")),
                "Code": _clean(getattr(finding, "code", "")),
                "Message": _clean(getattr(finding, "message", "")),
            }
        )
    return rows


def capability_rows(evidence_set: Any) -> List[Dict[str, Any]]:
    """One row per recorded capability evidence record."""

    rows: List[Dict[str, Any]] = []
    for record in tuple(getattr(evidence_set, "records", ()) or ()):
        if not isinstance(record, ImageCapabilityEvidence):
            rows.append(
                {
                    "Version": "",
                    "Device": "",
                    "Kind": "",
                    "NV": "",
                    "Surfaces": "",
                    "SIF sha": "",
                    "Verified at": "",
                }
            )
            continue
        rows.append(
            {
                "Version": _clean(record.image_version),
                "Device": _clean(record.device),
                "Kind": _clean(record.evidence_kind),
                "NV": "yes" if record.supports_nv else "no",
                "Surfaces": "yes" if record.surfaces_supported else "no",
                "SIF sha": short_hash(record.sif_sha256),
                "Verified at": _clean(record.verified_at),
            }
        )
    return rows


def t1_plan_rows(plans: Sequence[T1PrepPlan]) -> List[Dict[str, Any]]:
    """One row per built T1 preparation plan."""

    rows: List[Dict[str, Any]] = []
    for plan in tuple(plans or ()):
        rows.append(
            {
                "Session": _clean(getattr(plan, "session_id", "")),
                "Mode": _clean(getattr(plan, "mode", "")),
                "Runs": len(tuple(getattr(plan, "runs", ()) or ())),
                "Plan": short_hash(getattr(plan, "plan_hash", "")),
                "Prep root": _clean(getattr(plan, "prep_root", "")),
                "Output": _clean(getattr(plan, "output_path", "")),
            }
        )
    return rows


def upload_report_rows(report: Any) -> List[Dict[str, Any]]:
    """One row per planned or transferred T1 source run."""

    rows: List[Dict[str, Any]] = []
    for entry in tuple(getattr(report, "entries", ()) or ()):
        if not isinstance(entry, Mapping):
            continue
        rows.append(
            {
                "Session": _clean(entry.get("session_id")),
                "Relative path": _clean(entry.get("relative_path")),
                "Remote path": _clean(entry.get("remote_path")),
                "SHA-256": short_hash(entry.get("sha256")),
                "Bytes": entry.get("size_bytes", 0),
                "Status": _clean(entry.get("status")),
            }
        )
    return rows


# ---------------------------------------------------------------------------
# JSON-safe rendering helpers used by the pages
# ---------------------------------------------------------------------------


def json_preview(value: Any) -> str:
    """A deterministic, bounded JSON rendering for display only."""

    try:
        text = json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) > 4000:
        text = text[:3997] + "..."
    return text
