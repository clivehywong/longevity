"""FD-gate approval for the XCP-D pipeline page.

The FD gate decides which motion thresholds XCP-D will actually run with, so an
approval has to record *exactly* the values that execution will read. This
module owns that contract:

* :func:`current_fd_gate_payload` reads the eight values execution uses
  (``xcpd.fc`` / ``xcpd.fc_gsr`` / ``xcpd.ec`` ``fd_thresh`` and ``min_time``,
  plus ``subject_exclusion.mean_fd_threshold`` and ``min_scan_time``) and
  canonicalises them, so ``0.3`` and ``0.30`` and ``0.30000000000000004`` are
  the same approved value and no comparison depends on float representation.
* :func:`approve_fd_gate` authorises a freshly resolved account, audits its
  intent, writes the eight values to the active project configuration with one
  conflict-safe :func:`utils.config.patch_config` call, verifies the payload
  against the document that writer returned, records the approval in one
  pipeline-state commit and audits the success. The caller must pass the
  ``expected_sha256`` of the document whose values were actually displayed: an
  approval may never re-apply stale session values over a file that changed
  after it was shown.
* :func:`require_current_fd_gate` re-reads the active configuration and the
  latest state on demand and fails closed unless a current approval covers
  every one of those eight values.

**This is not crash-atomic across files.** The configuration file and the
pipeline-state file are two separate files. Each individual write is atomic and
conflict-safe, but a process that dies between them leaves the configuration
updated and the approval unrecorded. That is why the approval is verified again
from the document the writer returned before the state is written, and why every
failure path attempts an explicit rollback of the bytes this module wrote; when
a rollback cannot be completed the caller gets
:class:`FDGateApprovalLockedError` with the recovery steps instead of a false
"approved".

Locks are never nested: the audit write, the configuration write and the state
write each take and release their own bounded lock, in that order. A rollback
takes the lock of the file it restores, and refuses to touch a file that a
third-party writer has changed since.

**Residual TOCTOU.** The gate is a verified precondition, not a transaction: a
configuration edit or an approval revocation that lands after the check and
before the process or job actually starts is not detected. What is recorded
instead is lineage — every run records the approval id and the canonical
payload digest — so an operator can tell which approval authorised a run.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple
import stat
import uuid

from . import auth as auth_module
from .config import (
    ConfigConflictError,
    ConfigDocument,
    config_lock_path,
    current_umask,
    load_config_document,
    patch_config,
)
from .paths import atomic_write_bytes, file_lock, sha256_bytes
from .pipeline_state import (
    build_log_entry,
    commit_gate_approval,
    get_pipeline_state_path,
    load_pipeline_state,
    restore_pipeline_state_bytes,
)
from .projects import auth_settings

__all__ = [
    "APPROVAL_KEY",
    "APPROVAL_SCHEMA_VERSION",
    "APPROVING_ROLES",
    "FD_GATE_FIELDS",
    "FDGateApprovalError",
    "FDGateAuthorizationError",
    "FDGateApprovalLockedError",
    "approve_fd_gate",
    "build_approval_record",
    "canonical_fd_gate_payload",
    "canonical_number",
    "current_fd_gate_payload",
    "fd_gate_config_updates",
    "require_current_fd_gate",
    "resolve_approver",
]

#: Pipeline-state approval key this module owns.
APPROVAL_KEY = "fd_gate"

#: Schema version of the approval record. A record without it is a legacy
#: approval and fails closed.
APPROVAL_SCHEMA_VERSION = 1

#: Roles that may approve the FD gate. This tuple is the source of truth for
#: the delegated analyst responsibility; an ``ra`` account may review but never
#: approve.
APPROVING_ROLES: Tuple[str, ...] = ("admin", "analyst")

#: Every value execution reads from the configuration for this gate.
FD_GATE_FIELDS: Tuple[str, ...] = (
    "xcpd.fc.fd_thresh",
    "xcpd.fc.min_time",
    "xcpd.fc_gsr.fd_thresh",
    "xcpd.fc_gsr.min_time",
    "xcpd.ec.fd_thresh",
    "xcpd.ec.min_time",
    "subject_exclusion.mean_fd_threshold",
    "subject_exclusion.min_scan_time",
)

#: Fields that are whole seconds in the configuration.
_INTEGER_FIELDS = frozenset(
    {
        "xcpd.fc.min_time",
        "xcpd.fc_gsr.min_time",
        "xcpd.ec.min_time",
        "subject_exclusion.min_scan_time",
    }
)

#: Canonical quantisation: one millionth of the unit the values are expressed
#: in, which is far below any threshold precision that matters and far above
#: binary float noise.
_QUANTUM = Decimal("0.000001")

#: Default bounded wait for the configuration lock, in seconds.
DEFAULT_CONFIG_TIMEOUT = 10.0

_AUDIT_INTENT = "xcpd_fd_gate_approval_intent"
_AUDIT_SUCCESS = "xcpd_fd_gate_approval_succeeded"
_AUDIT_FAILED = "xcpd_fd_gate_approval_failed"


class FDGateApprovalError(RuntimeError):
    """The gate is not approved, or the approval no longer covers the values."""


class FDGateAuthorizationError(PermissionError):
    """The account may not approve the FD gate. Nothing was written."""


class FDGateApprovalLockedError(RuntimeError):
    """A mutation failed and could not be rolled back; recovery is manual."""


# ---------------------------------------------------------------------------
# Canonical payload
# ---------------------------------------------------------------------------


def canonical_number(value: Any) -> float:
    """Return *value* as a canonical float, or raise.

    ``Decimal(str(value))`` keeps the value the user actually typed or the file
    actually stores (``0.3`` stays ``0.3``) instead of the binary float
    artefact, and quantising to :data:`_QUANTUM` makes two equal values compare
    equal regardless of how they were produced.
    """

    if value is None or isinstance(value, bool):
        raise FDGateApprovalError(f"Threshold value is not a number: {value!r}")
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise FDGateApprovalError(f"Threshold value is not a number: {value!r}") from exc
    if not decimal_value.is_finite():
        raise FDGateApprovalError(f"Threshold value is not finite: {value!r}")
    return float(decimal_value.quantize(_QUANTUM, rounding=ROUND_HALF_UP))


def canonical_fd_gate_payload(values: Mapping[str, Any]) -> Dict[str, float]:
    """Return the canonical payload for *values*.

    The key set must be exactly :data:`FD_GATE_FIELDS`: a missing field means
    the approval would not cover a value execution reads, and an extra field
    means the record describes something the gate does not use. Both fail.
    """

    if not isinstance(values, Mapping):
        raise FDGateApprovalError("The FD gate payload must be a mapping")
    missing = [field for field in FD_GATE_FIELDS if field not in values]
    if missing:
        raise FDGateApprovalError(
            "The FD gate payload is missing execution values: " + ", ".join(missing)
        )
    extra = [str(key) for key in values if key not in FD_GATE_FIELDS]
    if extra:
        raise FDGateApprovalError(
            "The FD gate payload carries unknown fields: " + ", ".join(sorted(extra))
        )
    return {field: canonical_number(values[field]) for field in FD_GATE_FIELDS}


def current_fd_gate_payload(config: Mapping[str, Any]) -> Dict[str, float]:
    """Return the canonical payload of the values *config* would execute with.

    A field the configuration does not define is an error rather than a silent
    default: an approval must never cover a value that execution would have to
    invent.
    """

    values: Dict[str, Any] = {}
    for field in FD_GATE_FIELDS:
        node: Any = config
        for part in field.split("."):
            if not isinstance(node, Mapping) or part not in node:
                raise FDGateApprovalError(
                    f"The configuration does not define {field}, so the FD gate "
                    "cannot be approved or verified against it."
                )
            node = node[part]
        values[field] = node
    return canonical_fd_gate_payload(values)


def fd_gate_config_updates(values: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the explicit ``patch_config`` updates for *values*.

    All eight fields are always present, so one call writes the whole gate.
    Second-valued fields are written as integers when they are integral, which
    is how the configuration and the form express them.
    """

    payload = canonical_fd_gate_payload(values)
    updates: Dict[str, Any] = {}
    for field, canonical in payload.items():
        if field in _INTEGER_FIELDS and float(canonical).is_integer():
            updates[field] = int(canonical)
        else:
            updates[field] = canonical
    return updates


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


def resolve_approver(auth: Mapping[str, Any], username: str, project_id: str) -> Dict[str, Any]:
    """Resolve a fresh account and check it may approve this project's gate.

    The account is re-read from the users file, never taken from a cached
    session: a deleted, disabled, malformed or role-invalid account is denied
    before anything is written. Only ``admin`` and ``analyst`` may approve, and
    both must be allowed to act inside *project_id*.
    """

    account = auth_module.current_account(dict(auth), username)
    if account is None:
        raise FDGateAuthorizationError(
            "This account is not currently valid, so the FD gate cannot be "
            "approved. Sign in again with a valid account."
        )
    role = auth_module.user_role(account)
    if role not in APPROVING_ROLES:
        raise FDGateAuthorizationError(
            f"Role {role or 'unknown'!r} may not approve the FD gate. Approval "
            "is limited to an administrator or an analyst assigned to this "
            "project."
        )
    if not auth_module.can_access_project(account, project_id):
        raise FDGateAuthorizationError(
            f"This account is not assigned to project {project_id!r}, so it may "
            "not approve that project's FD gate."
        )
    return {
        "username": str(account.get("username") or username),
        "role": role,
        "display_name": str(account.get("display_name") or username),
    }


# ---------------------------------------------------------------------------
# Approval record
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def build_approval_record(
    *,
    approved_by: str,
    approved_role: str,
    project_id: str,
    payload: Mapping[str, Any],
    config_path: Any,
    config_sha256_before: Optional[str],
    config_sha256_after: Optional[str],
    approval_id: Optional[str] = None,
    approved_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the approval record stored in the pipeline state."""

    return {
        "schema_version": APPROVAL_SCHEMA_VERSION,
        "approval_id": approval_id or uuid.uuid4().hex,
        "approved": True,
        "approved_at": approved_at or _utc_now(),
        "approved_by": approved_by,
        "approved_role": approved_role,
        "project_id": project_id,
        "payload": canonical_fd_gate_payload(payload),
        "config_path": str(config_path),
        "config_sha256_before": config_sha256_before,
        "config_sha256_after": config_sha256_after,
    }


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def _stored_payload(approval: Mapping[str, Any]) -> Dict[str, float]:
    payload = approval.get("payload")
    if not isinstance(payload, Mapping):
        raise FDGateApprovalError(
            "The stored FD gate approval has no payload, so it cannot be shown "
            "to cover the values XCP-D would run with. Re-approve the gate."
        )
    return canonical_fd_gate_payload(payload)


def require_current_fd_gate(
    config: Mapping[str, Any],
    config_path: Any = None,
    state: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Return the current approval, or raise an actionable reapproval error.

    ``config_path`` makes the check re-read the exact active configuration file
    instead of trusting the session copy. The approval is always read from the
    latest state on disk: ``state`` is accepted for call-site symmetry and is
    never trusted, because a stale in-memory copy is exactly what this gate has
    to catch.

    A state file that cannot be parsed, or that does not hold a JSON object, is
    reported as an actionable :class:`FDGateApprovalError` rather than surfacing
    as a traceback: the gate fails closed and tells the operator what to repair.
    """

    if config_path is not None:
        try:
            document = load_config_document(config_path)
        except ConfigConflictError as exc:  # pragma: no cover - defensive
            raise FDGateApprovalError(str(exc)) from exc
        effective_config: Mapping[str, Any] = document.hydrated
    else:
        effective_config = config

    try:
        current = current_fd_gate_payload(effective_config)
    except (ValueError, TypeError, AttributeError) as exc:
        raise FDGateApprovalError(
            "The configuration values the FD gate covers could not be read "
            f"({exc}). Nothing was started; repair the configuration and "
            "approve the gate again."
        ) from exc

    try:
        latest_state = load_pipeline_state(dict(effective_config))
    except (ValueError, TypeError, AttributeError, OSError) as exc:
        raise FDGateApprovalError(
            "The pipeline state could not be read "
            f"({exc}). Nothing was started; repair or remove the pipeline state "
            "file and approve the gate again."
        ) from exc

    approvals = latest_state.get("approvals")
    if not isinstance(approvals, Mapping):
        raise FDGateApprovalError(
            "The pipeline state has no usable approvals section, so the FD gate "
            "cannot be shown to be approved. Re-approve the gate."
        )
    approval = approvals.get(APPROVAL_KEY)
    if not isinstance(approval, Mapping):
        raise FDGateApprovalError(
            "The pipeline state holds no FD gate approval record. Re-approve "
            "the gate."
        )

    if not approval.get("approved"):
        raise FDGateApprovalError(
            "The FD gate is not approved. Review the FD summary and approve the "
            "thresholds on the FD Inspection tab."
        )
    if approval.get("schema_version") != APPROVAL_SCHEMA_VERSION:
        raise FDGateApprovalError(
            "The stored FD gate approval predates the reviewed approval record "
            "and does not record the values it approved. Re-approve the gate."
        )
    if not approval.get("approval_id") or not approval.get("approved_by"):
        raise FDGateApprovalError(
            "The stored FD gate approval does not record who approved it. "
            "Re-approve the gate."
        )
    if approval.get("approved_role") not in APPROVING_ROLES:
        raise FDGateApprovalError(
            "The stored FD gate approval was not made by an approver role. "
            "Re-approve the gate."
        )
    try:
        stored = _stored_payload(approval)
    except FDGateApprovalError as exc:
        raise FDGateApprovalError(
            "The stored FD gate approval does not cover every value XCP-D runs "
            "with (it is missing or was recorded in the legacy shape). "
            "Re-approve the gate. Details: " + str(exc)
        ) from exc

    if stored != current:
        changed = sorted(
            field for field in FD_GATE_FIELDS if stored.get(field) != current.get(field)
        )
        raise FDGateApprovalError(
            "The approved FD thresholds no longer match the configured values "
            "for: " + ", ".join(changed) + ". Re-approve the FD gate before "
            "starting XCP-D."
        )
    return deepcopy(dict(approval))


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


def _file_mode(path: Path) -> int:
    """Keep an existing file's permissions; never widen a new one.

    The umask comes from the shared cached accessor, so restoring bytes never
    mutates process-wide state.
    """
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return 0o666 & ~current_umask()


def _snapshot_document(path: Path) -> Tuple[ConfigDocument, Optional[bytes]]:
    """Return a document and the exact bytes it was parsed from.

    The bytes and the document must describe the same content, otherwise a
    rollback built from them could restore something this writer never saw. A
    file that keeps changing under us is refused rather than guessed at.
    """

    last_error: Optional[str] = None
    for _ in range(3):
        data = path.read_bytes() if path.exists() else None
        document = load_config_document(path)
        if data is None:
            if document.sha256 is None:
                return document, None
        elif sha256_bytes(data) == document.sha256:
            return document, data
        last_error = "the file changed while it was being read"
    raise FDGateApprovalError(
        f"{path} could not be read as a stable snapshot ({last_error}). "
        "Nothing was written; try again."
    )


def _restore_config_file(
    path: Path,
    previous_bytes: Optional[bytes],
    expected_sha: Optional[str],
    *,
    timeout: float = DEFAULT_CONFIG_TIMEOUT,
) -> None:
    """Put *previous_bytes* back under the configuration lock.

    The read, the digest comparison and the replacement all happen inside one
    bounded lock, so a third-party writer cannot slip between them. A file that
    no longer holds *expected_sha* belongs to a later writer and is left
    untouched.
    """

    path = Path(path)
    with file_lock(config_lock_path(path), timeout_seconds=timeout):
        current_bytes = path.read_bytes() if path.exists() else None
        current_sha = sha256_bytes(current_bytes) if current_bytes is not None else None
        if current_sha != expected_sha:
            raise FDGateApprovalError(
                f"{path} changed again after this approval wrote it; it was left "
                "untouched."
            )
        if previous_bytes is None:
            if path.exists():
                path.unlink()
            return
        atomic_write_bytes(path, previous_bytes, mode=_file_mode(path))


def approve_fd_gate(
    *,
    config_path: Any,
    project_id: str,
    username: str,
    values: Mapping[str, Any],
    expected_sha256: Optional[str] = None,
    auth: Optional[Mapping[str, Any]] = None,
    audit: Optional[Callable[..., None]] = None,
    timeout: float = DEFAULT_CONFIG_TIMEOUT,
) -> Dict[str, Any]:
    """Approve the FD gate for *project_id* with *values*.

    ``expected_sha256`` is the digest of the configuration document whose
    values were actually displayed to the approver. It is required: without it
    this function would have to read the file itself and then write the caller's
    possibly stale values over whatever changed in the meantime, silently
    reverting another person's edit. When the file changed after it was shown,
    the conflict-safe writer refuses and nothing is written.

    Order of operations: authorize, audit the intent, write the configuration
    against the displayed hash, verify the document that writer returned,
    commit the approval to the pipeline state, audit the success. Nothing is
    written before the account is authorised and the intent is recorded.
    """

    path = Path(config_path)
    auth_settings_used: Mapping[str, Any] = (
        dict(auth) if auth is not None else auth_settings()
    )
    audit_fn = audit if audit is not None else auth_module.audit_event

    approver = resolve_approver(auth_settings_used, username, project_id)

    if not expected_sha256:
        raise FDGateApprovalError(
            "Approving the FD gate requires the digest of the configuration "
            "document whose values were displayed. Nothing was written; reload "
            "the page and approve the values you can actually see."
        )

    document, config_bytes_before = _snapshot_document(path)
    before_payload = current_fd_gate_payload(document.hydrated)
    requested_payload = canonical_fd_gate_payload(values)
    updates = fd_gate_config_updates(values)
    approval_id = uuid.uuid4().hex

    # Intent is written before any mutation and is not swallowed: if the audit
    # write fails, nothing has been changed and the caller sees the error.
    audit_fn(
        auth_settings_used,
        _AUDIT_INTENT,
        username=approver["username"],
        role=approver["role"],
        project=project_id,
        approval_id=approval_id,
        config_path=str(path),
        config_sha256=expected_sha256,
        config_sha256_on_disk=document.sha256,
        payload_before=before_payload,
        payload_requested=requested_payload,
        timeout=timeout,
    )

    state_path: Optional[Path] = None
    state_capture: Dict[str, Any] = {}
    config_mutated = False
    state_mutated = False

    try:
        try:
            written = patch_config(path, updates, expected_sha256, timeout=timeout)
        except ConfigConflictError as exc:
            raise FDGateApprovalError(
                f"{path} changed on disk after the values you approved were "
                "displayed, so nothing was written. Reload the page, review the "
                "current values and approve again. Details: " + str(exc)
            ) from exc
        config_mutated = True

        # Verify against the document the conflict-safe writer returned: it was
        # read inside that writer's own lock, so it cannot be a later writer's
        # version and does not need an unlocked re-read.
        actual_payload = current_fd_gate_payload(written.hydrated)
        if actual_payload != requested_payload:
            raise FDGateApprovalError(
                "The configuration on disk does not match the approved values "
                "after the write; the gate was not approved."
            )

        record = build_approval_record(
            approved_by=approver["username"],
            approved_role=approver["role"],
            project_id=project_id,
            payload=actual_payload,
            config_path=path,
            config_sha256_before=expected_sha256,
            config_sha256_after=written.sha256,
            approval_id=approval_id,
        )

        state_path = get_pipeline_state_path(written.hydrated)

        summary = ", ".join(
            f"{field}={record['payload'][field]}" for field in FD_GATE_FIELDS
        )
        try:
            commit_gate_approval(
                written.hydrated,
                approval_key=APPROVAL_KEY,
                record=record,
                step=APPROVAL_KEY,
                step_status="completed",
                step_summary=summary,
                log_entry=build_log_entry(
                    "Approved FD thresholds",
                    level="info",
                    event="fd_gate_approved",
                    approval_id=approval_id,
                    approved_by=approver["username"],
                    approved_role=approver["role"],
                    project_id=project_id,
                ),
                timeout=timeout,
                capture=state_capture,
            )
        finally:
            # The state write may have landed even when a later step of the
            # commit failed (for example the post-write digest read). Decide
            # from the marker the writer sets the moment the replacement lands,
            # never from whether the whole call returned.
            state_mutated = bool(state_capture.get("written"))

        audit_fn(
            auth_settings_used,
            _AUDIT_SUCCESS,
            username=approver["username"],
            role=approver["role"],
            project=project_id,
            approval_id=approval_id,
            config_path=str(path),
            config_sha256_before=expected_sha256,
            config_sha256_after=written.sha256,
            payload=record["payload"],
            timeout=timeout,
        )
        return record
    except BaseException as exc:
        rollback_problems = []
        state_left_approved = False
        if state_mutated and state_path is not None:
            try:
                restore_pipeline_state_bytes(
                    written.hydrated,
                    state_capture.get("previous_bytes"),
                    state_capture.get("written_sha256"),
                    timeout=timeout,
                )
            except Exception as rollback_exc:
                # The approval record is still on disk. Reverting the
                # configuration now would leave an approved state that covers
                # values the configuration no longer has, so the configuration
                # is deliberately left as written and the caller is told.
                state_left_approved = True
                rollback_problems.append(f"pipeline state: {rollback_exc}")
        if config_mutated and not state_left_approved:
            try:
                _restore_config_file(
                    path, config_bytes_before, written.sha256, timeout=timeout
                )
            except Exception as rollback_exc:
                rollback_problems.append(f"configuration: {rollback_exc}")

        try:
            audit_fn(
                auth_settings_used,
                _AUDIT_FAILED,
                username=approver["username"],
                role=approver["role"],
                project=project_id,
                approval_id=approval_id,
                config_path=str(path),
                error=str(exc),
                rolled_back=not rollback_problems,
                state_left_approved=state_left_approved,
                timeout=timeout,
            )
        except Exception:
            # Best effort: the original failure is what the caller must see.
            pass

        if rollback_problems:
            detail = (
                "The approval record is still in the pipeline state and the "
                "configuration was left as written, so the two agree with each "
                "other; verify the gate and approve again if the values are not "
                "the ones you wanted."
                if state_left_approved
                else "The configuration file "
                f"{path} and the pipeline state may disagree. Restore the "
                "configuration from the timestamped .bak sibling next to it, "
                "remove the FD gate approval from the pipeline state file, and "
                "approve the gate again."
            )
            raise FDGateApprovalLockedError(
                "The FD gate approval failed and the change could not be rolled "
                "back (" + "; ".join(rollback_problems) + "). " + detail
                + " Original error: " + str(exc)
            ) from exc
        raise
