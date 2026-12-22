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

**This is not crash-atomic across files, and it does not claim to be.** The
configuration file and the pipeline-state file are two separate files. Each
individual write is atomic and conflict-safe, but a process that dies between
them used to leave the configuration updated and the approval unrecorded — and
a process that died between the state commit and the success audit left an
approval that authorised runs without ever being audit-logged.

That is why this module keeps a write-ahead journal next to the pipeline-state
file (:mod:`utils.txn_journal`). The journal records each step's pre-image and
the digest the step will produce, so:

* :func:`require_current_fd_gate` refuses while **any** journal exists — an
  interrupted approval can never authorise a run;
* :func:`recover_approval_journals` rolls an interrupted approval back
  deterministically and refuses when it cannot;
* recovery never forward-completes, and never overwrites or deletes a file
  whose content it cannot prove this transaction produced.

The in-process rollback of the bytes this module wrote is unchanged; the journal
is the crash-surviving layer behind it. When a rollback cannot be completed the
caller still gets :class:`FDGateApprovalLockedError` with the recovery steps
instead of a false "approved", and the journal is kept so the gate keeps
refusing.

Locks are never nested: the audit write, the configuration write and the state
write each take and release their own bounded lock, in that order. A rollback
takes the lock of the file it restores, and refuses to touch a file that a
third-party writer has changed since. The journal's liveness lock is held for
the whole transaction and is never acquired while one of those locks is held.

**Residual TOCTOU.** The gate is a verified precondition, not a transaction.
:func:`utils.xcpd.reverify_execution_fd_gate` re-checks it immediately before
the local process is started and immediately before ``sbatch`` is executed, and
requires the same approval id and the same canonical payload digest, so a
revocation or a configuration edit landing during preflight is refused before
the launch. It does **not** close the gap: a few syscalls remain before
``Popen`` returns, and ``sbatch`` only submits — SLURM may start the job long
after a revocation, which this process cannot re-check. What is recorded
instead is lineage — every run records the approval id and the canonical
payload digest — so an operator can tell which approval authorised a run.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
import json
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
    approval_entry,
    build_log_entry,
    commit_gate_approval,
    get_pipeline_state_path,
    json_type_name,
    load_pipeline_state,
    restore_pipeline_state_bytes,
)
from .projects import auth_settings
from .txn_journal import (
    STATE_COMMITTED,
    STATE_RECOVERY_REQUIRED,
    STATE_ROLLED_BACK,
    TransactionJournal,
    journal_directory,
    journal_root,
    pending_journals,
    recover_journals,
)

__all__ = [
    "APPROVAL_KEY",
    "APPROVAL_SCHEMA_VERSION",
    "APPROVING_ROLES",
    "FD_GATE_FIELDS",
    "FDGateApprovalError",
    "FDGateAuthorizationError",
    "FDGateApprovalLockedError",
    "approval_anchors",
    "approval_journal_directory",
    "approval_journal_root",
    "approval_recovery_anchors",
    "approve_fd_gate",
    "build_approval_record",
    "canonical_fd_gate_payload",
    "canonical_number",
    "current_fd_gate_payload",
    "fd_gate_config_updates",
    "recover_approval_journals",
    "require_current_fd_gate",
    "resolve_approver",
]

#: Pipeline-state approval key this module owns.
APPROVAL_KEY = "fd_gate"

#: Schema version of the approval record. A record without it is a legacy
#: approval and fails closed.
APPROVAL_SCHEMA_VERSION = 1

#: Roles that may approve the FD gate. This is the documented delegated
#: analyst responsibility (see docs/user/workflows/functional-preprocessing-
#: workflows.md); an ``ra`` account may review but never approve.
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
_AUDIT_RECOVERED = "xcpd_fd_gate_approval_recovered"
_AUDIT_RECOVERY_WARNING = "xcpd_fd_gate_approval_recovery_warning"
_AUDIT_RETIREMENT_WARNING = "xcpd_fd_gate_approval_retirement_warning"


class FDGateApprovalError(RuntimeError):
    """The gate is not approved, or the approval no longer covers the values."""


class FDGateAuthorizationError(PermissionError):
    """The account may not approve the FD gate. Nothing was written."""


class FDGateApprovalLockedError(RuntimeError):
    """A mutation failed and could not be rolled back; recovery is manual.

    ``headline`` is the short, truthful outcome sentence that leads the
    message. ``approval_record_on_disk`` and ``config_state`` describe what was
    observed on disk *after* the failed rollback, so a caller never has to
    infer the post-failure state from the wording alone.
    """

    def __init__(
        self,
        message: str,
        *,
        headline: str = "",
        approval_record_on_disk: Optional[bool] = None,
        config_state: str = "unknown",
    ) -> None:
        super().__init__(message)
        self.headline = headline or message
        self.approval_record_on_disk = approval_record_on_disk
        self.config_state = config_state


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


# ---------------------------------------------------------------------------
# Transaction journal
# ---------------------------------------------------------------------------


#: Kind recorded in the approval journal.
JOURNAL_KIND = "fd_gate_approval"


def approval_journal_directory(config: Mapping[str, Any]) -> Path:
    """Return the journal directory that guards approvals for *config*.

    It sits next to the pipeline-state file, in its own per-kind subdirectory,
    so an interrupted approval is discoverable from the very paths the gate
    already reads and an approval recoverer never touches another kind's
    records. It is a new sibling directory: no existing path or schema changes.
    """

    return journal_directory(get_pipeline_state_path(dict(config)).parent, JOURNAL_KIND)


def approval_journal_root(config: Mapping[str, Any]) -> Path:
    """Return the shared journal root that holds every kind for *config*."""

    return journal_root(get_pipeline_state_path(dict(config)).parent)


def approval_anchors(
    config: Mapping[str, Any], config_path: Any, auth: Optional[Mapping[str, Any]] = None
) -> List[Path]:
    """Return the absolute roots an approval transaction may touch.

    Declared explicitly rather than derived from a single assumed root, because
    the configuration file, the pipeline state and the audit log do not
    necessarily share one. Anything outside these roots is refused by the
    journal at creation and again during recovery.
    """

    anchors: List[Path] = [Path(config_path).parent]
    bids_dir = dict(config).get("paths", {}).get("bids_dir")
    if bids_dir:
        anchors.append(Path(str(bids_dir)).parent)
    if auth is not None:
        audit_path = _audit_path_for(auth)
        if audit_path:
            anchors.append(Path(audit_path).parent)
    return anchors


def approval_recovery_anchors(
    config: Mapping[str, Any],
    config_path: Any,
    auth: Optional[Mapping[str, Any]] = None,
) -> List[Path]:
    """The single anchor set shared by approval and execution recovery.

    Both the approval that writes the journal and the execution gate that may
    later recover it must use the *same* anchors, or the audit log's directory
    would be inside the record's anchors and outside the recoverer's. When
    *auth* is not given the application's own :func:`utils.projects.auth_settings`
    is used, so a run start recovers with exactly the anchors the approval
    recorded — including an audit directory that lives outside the project root
    and outside the BIDS parent.

    Defined here rather than in :mod:`utils.xcpd` so the execution gate does not
    have to import the account layer itself.
    """

    effective = dict(auth) if auth is not None else auth_settings()
    return approval_anchors(config, config_path, effective)


def recover_approval_journals(
    config: Mapping[str, Any],
    anchors: Any,
    auth: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    """Recover stale approval journals and refuse while any stay unresolved.

    Recovery is deterministic and always rolls back: it never forward-completes
    an approval, and it never overwrites a file a third-party writer has
    changed. A journal that cannot be rolled back completely is kept, and this
    function raises so no run and no new approval proceeds.

    Only this kind's directory is recovered; another kind's records are left to
    their own recoverer and are reported, never undone here.

    Returns the **warnings** raised by journals that were resolved anyway — for
    example a recovery audit record that could not be appended. They are
    returned rather than swallowed so the caller can make them visible; an
    empty list means the recovery was completely clean.
    """

    directory = approval_journal_directory(config)
    outcomes = recover_journals(
        directory,
        anchors=anchors,
        audit_path=_audit_path_for(
            dict(auth) if auth is not None else auth_settings()
        ),
    )
    unresolved = [outcome for outcome in outcomes if not outcome.resolved]
    if unresolved:
        described = "; ".join(
            f"{outcome.describe()} — {outcome.remedy()}" for outcome in unresolved
        )
        raise FDGateApprovalError(
            "An earlier FD gate approval did not finish and could not be rolled "
            f"back automatically: {described}. Nothing was started and nothing was "
            f"written. Journal directory: {directory}. Repair the named files, "
            "confirm the stored approval still covers the configuration, remove "
            "the journal record, and approve the gate again."
        )
    warnings: List[str] = []
    for outcome in outcomes:
        for problem in outcome.problems:
            # The outcome's own description already lists its problems, so the
            # warning repeats just the transaction identity and the one problem.
            warnings.append(
                f"{outcome.kind or 'unknown'} transaction "
                f"{outcome.txn_id or 'unknown'}: {problem}"
            )
    return warnings


def _refuse_pending_journals(config: Mapping[str, Any]) -> None:
    """Refuse while any journal exists under the shared root.

    A journal exists only when a transaction did not reach a clean terminal
    state. Refusing here is what stops a run from starting on an approval whose
    success was never audit-logged.

    The **shared** root is scanned, so an interrupted transaction of another
    kind also blocks — but each entry is described with its own kind and its own
    next step, so a message about an uncommit never instructs an operator to
    re-approve the FD gate.
    """

    root = approval_journal_root(config)
    pending = pending_journals(root)
    if not pending:
        return
    described = "; ".join(f"{entry.describe()} — {entry.remedy()}" for entry in pending)
    raise FDGateApprovalError(
        "A multi-file mutation did not finish: "
        f"{described}. Nothing was started and nothing was written. Journal "
        f"directory: {root}."
    )


def _audit_path_for(auth: Mapping[str, Any]) -> Optional[str]:
    """Return the audit log path for *auth*, or ``None`` when unknown.

    Read-only and defensive: the journal records it so recovery can report a
    truncated trailing audit line. It never writes and never raises.
    """

    resolver = getattr(auth_module, "_audit_path", None)
    if resolver is None:
        return None
    try:
        return str(resolver(dict(auth)))
    except Exception:  # noqa: BLE001 - a missing audit path is not fatal
        return None


def _finish_journal(journal: Optional[TransactionJournal], state: str) -> None:
    """Finish *journal* without ever masking the caller's own outcome."""

    if journal is None:
        return
    try:
        journal.finish(state)
    except Exception:  # noqa: BLE001 - the original outcome is what matters
        pass


def _retire_committed_journal(journal: Optional[TransactionJournal]) -> Optional[str]:
    """Retire a committed record without ever undoing a completed transaction.

    Once :meth:`TransactionJournal.mark_committed` has persisted, the approval
    is complete and audit-logged. Failing to delete the record must therefore
    never roll the configuration or the pipeline state back, and must never
    append a failed-approval audit record: the record is simply left for
    recovery, which recognises the ``committed`` state and retires it.

    Returns a non-fatal warning, or ``None`` when the record was retired.
    """

    if journal is None:
        return None
    try:
        journal.finish(STATE_COMMITTED)
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        return (
            f"the approval completed and was audit-logged, but its journal "
            f"record could not be retired ({exc!r}); recovery retires it"
        )
    return None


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

    # An interrupted approval must never authorise a run, and a read path must
    # never mutate: this only detects and refuses.
    _refuse_pending_journals(effective_config)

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
    # A malformed (non-object) entry is reported as such instead of crashing on
    # ``.get``; the gate fails closed in every malformed case.
    approval, entry_problem = approval_entry(latest_state, APPROVAL_KEY)
    if entry_problem is not None:
        raise FDGateApprovalError(
            "The stored FD gate approval entry is malformed (" + entry_problem
            + "), so the gate cannot be shown to be approved. Repair or remove "
            "the pipeline state file. Re-approve the gate."
        )
    if not approval:
        raise FDGateApprovalError(
            "The pipeline state holds no FD gate approval record. Re-approve "
            "the gate."
        )

    approved_flag = approval.get("approved")
    if approved_flag is not True:
        if approved_flag is None or approved_flag is False:
            raise FDGateApprovalError(
                "The FD gate is not approved. Review the FD summary and approve "
                "the thresholds on the FD Inspection tab."
            )
        # A truthy non-boolean flag is malformed approval state, not an
        # approval: the gate fails closed exactly as the display paths do.
        raise FDGateApprovalError(
            "The stored FD gate approval flag is not the JSON boolean true (it "
            f"is a JSON {json_type_name(approved_flag)}), so the gate cannot be "
            "shown to be approved. Repair or remove the pipeline state file. "
            "Re-approve the gate."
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


# ---------------------------------------------------------------------------
# Post-failure observation (wording only — never a decision)
# ---------------------------------------------------------------------------


def _observed_file_state(path: Path, expected_sha: Optional[str]) -> str:
    """Classify what *path* holds now relative to the digest this call wrote.

    Returns ``"as_written"``, ``"replaced"``, ``"missing"`` or ``"unknown"``.
    This is a read-only observation used only to describe a failed rollback
    truthfully; it never writes and never decides what the rollback does.
    """

    if expected_sha is None:
        return "unknown"
    try:
        if not path.exists():
            return "missing"
        current = path.read_bytes()
    except OSError:
        return "unknown"
    return "as_written" if sha256_bytes(current) == expected_sha else "replaced"


def _approval_record_on_disk(state_path: Optional[Path], approval_id: str) -> Optional[bool]:
    """Return whether *this* attempt's approval record is still in the state file.

    ``None`` means "could not be determined" (the file could not be read or
    does not hold a JSON object); the caller must then word the outcome as
    unknown rather than guess. The answer is read from disk, never inferred
    from whether a rollback call returned.
    """

    if state_path is None:
        return None
    try:
        if not state_path.exists():
            return False
        document = json.loads(state_path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    approvals = document.get("approvals")
    if approvals is None:
        return False
    if not isinstance(approvals, dict):
        return None
    entry = approvals.get(APPROVAL_KEY)
    if not isinstance(entry, dict):
        return False
    return entry.get("approval_id") == approval_id


def _locked_outcome(
    *,
    path: Path,
    state_restore_failed: bool,
    record_on_disk: Optional[bool],
    config_state: str,
) -> Tuple[str, str]:
    """Return the truthful ``(headline, recovery)`` for a failed rollback.

    The wording describes what is actually on disk after the failed rollback,
    including the case where a third-party writer replaced the file the rollback
    refused to touch. It distinguishes *this attempt* from any earlier approval
    that may still be stored — the absence of this attempt's record never means
    the gate is unapproved — and it never claims an approval succeeded.
    """

    if state_restore_failed:
        if record_on_disk is True:
            return (
                "The FD gate approval did not complete and could not be rolled "
                "back: the approval record this attempt wrote is still in the "
                "pipeline state and the configuration was left as written.",
                "That record remains present and may still authorize the "
                "unchanged configuration, but this attempt's success was never "
                "audit-logged. Verify the stored approval against the "
                "configuration and approve the gate again if the values are "
                "not the ones you wanted.",
            )
        if record_on_disk is False:
            return (
                "The FD gate approval did not complete and the pipeline state "
                "could not be rolled back because another writer changed it.",
                "This attempt's approval record is not in the pipeline state "
                "and the configuration was left as written, so this attempt "
                "approved nothing; an earlier approval may still be stored. "
                "Check the pipeline state file and the configuration "
                f"{path}, and approve the gate again unless the stored "
                "approval is verified to cover the current values.",
            )
        return (
            "The FD gate approval did not complete and the pipeline state "
            "could not be rolled back.",
            "The pipeline state file could not be re-read to confirm whether "
            "this attempt's approval record is still in it, and the "
            "configuration was left as written; an earlier approval may still "
            "be stored. Repair the pipeline state file, check the "
            f"configuration {path}, and approve the gate again unless the "
            "stored approval is verified to cover the current values.",
        )

    if config_state == "as_written":
        return (
            "The FD gate approval failed and the configuration could not be "
            "rolled back.",
            f"The configuration file {path} still holds the values this attempt "
            "wrote, and this attempt approved nothing; an earlier approval may "
            "still be stored, so the gate must be checked rather than assumed. "
            "Check whether the stored approval still covers these values, "
            "restore the configuration from the timestamped .bak sibling next "
            "to it if it does not, and approve the gate again.",
        )
    if config_state == "replaced":
        return (
            "The FD gate approval failed and the configuration could not be "
            "rolled back because another writer changed it.",
            f"The configuration file {path} was changed by another writer after "
            "this attempt wrote it and was left untouched, so it no longer "
            "holds the values this attempt wrote; do not restore it from the "
            ".bak sibling over that newer file. This attempt approved nothing, "
            "and an earlier approval may still be stored, so the gate must be "
            "checked rather than assumed. Review the current configuration, "
            "check whether the stored approval still covers it, and approve "
            "the gate again.",
        )
    if config_state == "missing":
        return (
            "The FD gate approval failed and the configuration could not be "
            "rolled back because the file no longer exists.",
            f"The configuration file {path} no longer exists, so the values "
            "this attempt wrote are gone. This attempt approved nothing, and "
            "an earlier approval may still be stored, so the gate must be "
            "checked rather than assumed. Restore or recreate the "
            "configuration, check whether the stored approval still covers it, "
            "and approve the gate again.",
        )
    return (
        "The FD gate approval failed and the configuration could not be rolled "
        "back.",
        f"The configuration file {path} could not be re-read to confirm what it "
        "holds. This attempt approved nothing, and an earlier approval may "
        "still be stored, so the gate must be checked rather than assumed. "
        "Check the configuration file, check whether the stored approval "
        "still covers it, and approve the gate again.",
    )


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

    Order of operations: authorize, recover any interrupted approval, audit the
    intent, write the configuration against the displayed hash, verify the
    document that writer returned, commit the approval to the pipeline state,
    audit the success. Nothing is written before the account is authorised and
    the intent is recorded.

    **Journal.** The configuration write, the pipeline-state commit and the
    success audit span three files, so this call keeps a write-ahead journal
    next to the pipeline-state file. The journal is what makes an interrupted
    approval *detectable*: the gate refuses while a journal exists, and
    :func:`recover_approval_journals` rolls an interrupted approval back
    deterministically instead of leaving an approval whose success was never
    audit-logged. It is not a distributed transaction and it does not make the
    three files atomic.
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

    # The approval and any later execution-gate recovery must agree on the
    # anchors, including the audit log's directory, which may live outside the
    # project root and outside the BIDS parent.
    anchors = approval_recovery_anchors(document.hydrated, path, auth_settings_used)

    # An interrupted earlier approval is resolved (or refused) before anything
    # new is written: a new approval must never build on a half-applied one.
    # Warnings from a journal that still resolved — a recovery audit record that
    # could not be appended, for instance — are audited rather than swallowed.
    for warning in recover_approval_journals(
        document.hydrated, anchors, auth_settings_used
    ):
        try:
            audit_fn(
                auth_settings_used,
                _AUDIT_RECOVERY_WARNING,
                username=approver["username"],
                role=approver["role"],
                project=project_id,
                warning=warning,
                timeout=timeout,
            )
        except Exception:
            # Best effort: a warning that cannot be recorded must not stop an
            # approval that is otherwise clean.
            pass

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
    written: Optional[ConfigDocument] = None
    journal: Optional[TransactionJournal] = None
    journal_state = STATE_ROLLED_BACK

    journal_dir = approval_journal_directory(document.hydrated)
    journal = TransactionJournal(
        journal_dir,
        kind=JOURNAL_KIND,
        actor=approver["username"],
        anchors=anchors,
        detail={
            "project_id": project_id,
            "approval_id": approval_id,
            "config_path": str(path),
            "audit_path": _audit_path_for(auth_settings_used),
            "recovery_audit_event": _AUDIT_RECOVERED,
        },
    )

    try:
        journal.begin()

        # The step is journalled **before** the writer runs, so a no-op write —
        # approving values that are already on disk — still has a record to mark
        # and still stays auditable. The in-lock hook then refines the digest
        # the replacement will actually install.
        journal.record_preimage("config", path, config_bytes_before)
        planned = {"fired": False}

        def _before_config_write(target: Path, payload_bytes: bytes) -> None:
            # Journalled from inside the configuration lock, with the exact
            # bytes the replacement will install.
            planned["fired"] = True
            journal.plan_after("config", sha256_bytes(payload_bytes))

        try:
            written = patch_config(
                path,
                updates,
                expected_sha256,
                timeout=timeout,
                before_write=_before_config_write,
            )
        except ConfigConflictError as exc:
            raise FDGateApprovalError(
                f"{path} changed on disk after the values you approved were "
                "displayed, so nothing was written. Reload the page, review the "
                "current values and approve again. Details: " + str(exc)
            ) from exc
        if not planned["fired"]:
            # The writer found nothing to change, so no replacement happened and
            # the post-state is exactly the pre-image.
            journal.plan_after("config", written.sha256)
        config_mutated = written.sha256 != document.sha256
        journal.mark_applied("config", written.sha256)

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

        def _before_state_write(previous_bytes, state_file, payload_bytes) -> None:
            # Journalled from inside the state lock, so the pre-image provably
            # belongs to the document this commit replaces, and the digest the
            # replacement will produce is known before it happens. Recording a
            # planned digest is also what makes the step "possibly written"
            # even if a later step or the after-hook raises.
            if Path(state_file) != Path(state_path):
                raise FDGateApprovalError(
                    "The pipeline-state path changed while the approval was "
                    "being written; the gate was not approved."
                )
            journal.record_preimage(
                "pipeline_state",
                state_file,
                previous_bytes,
                planned_after_sha256=sha256_bytes(payload_bytes),
            )

        def _after_state_write(state_file) -> None:
            # Recorded the moment the replacement lands. ``update_pipeline_state``
            # has already marked its capture as written, so a failure here can
            # never hide that the state file changed.
            journal.mark_applied(
                "pipeline_state", sha256_bytes(Path(state_file).read_bytes())
            )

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
                before_write=_before_state_write,
                after_write=_after_state_write,
            )
        finally:
            # ``capture["written"]`` is the **only** evidence that the pipeline
            # state was replaced. ``update_pipeline_state`` sets it immediately
            # after the atomic replacement and before the digest read and the
            # ``after_write`` hook, so a hook that raises still reports a landed
            # write — and a writer that raised *before* the replacement reports
            # none. A recorded planned digest is deliberately **not** treated as
            # evidence here: it is written before the replacement, so using it
            # would claim a third-party conflict for a write that never landed.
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
        journal_state = STATE_COMMITTED
        # Persisting the committed marker is the last thing that can fail: once
        # it has landed the approval is complete and must never be rolled back.
        journal.mark_committed()
    except BaseException as exc:
        rollback_problems = []
        state_restore_failed = False
        config_restore_attempted = False
        config_restore_failed = False
        # A recorded planned digest means the configuration writer reached the
        # replacement. When the call then raised before returning a document,
        # this process cannot prove what is on disk, so the journal must be
        # kept for recovery rather than retired on an assumption.
        config_unverified = written is None and journal.planned_after("config") is not None
        if state_mutated and state_path is not None:
            try:
                # Prefer the digest the writer actually left behind. When the
                # post-write digest read failed, fall back to the digest the
                # writer recorded it was about to install — that is exactly what
                # landed, so the restore is verified rather than refused.
                restore_pipeline_state_bytes(
                    written.hydrated,
                    state_capture.get("previous_bytes"),
                    state_capture.get("written_sha256")
                    or journal.planned_after("pipeline_state"),
                    timeout=timeout,
                )
            except Exception as rollback_exc:
                # The state could not be put back. Reverting the configuration
                # now could leave an approved state that covers values the
                # configuration no longer has, so the configuration is
                # deliberately left as written — the same decision as before.
                # What changed is only that the outcome is now described from
                # what is actually on disk instead of assumed.
                state_restore_failed = True
                rollback_problems.append(f"pipeline state: {rollback_exc}")
        if config_unverified and not state_restore_failed:
            config_restore_attempted = True
            config_restore_failed = True
            rollback_problems.append(
                "configuration: the write may have landed and could not be "
                "verified in this process, so the journal was kept for recovery"
            )
        elif config_mutated and not state_restore_failed:
            config_restore_attempted = True
            try:
                _restore_config_file(
                    path, config_bytes_before, written.sha256, timeout=timeout
                )
            except Exception as rollback_exc:
                config_restore_failed = True
                rollback_problems.append(f"configuration: {rollback_exc}")

        # Observe the post-failure state instead of inferring it: a rollback can
        # fail because a third-party writer replaced the file it refused to
        # touch, in which case nothing this attempt wrote is there any more.
        record_on_disk = (
            _approval_record_on_disk(state_path, approval_id)
            if state_restore_failed
            else False
        )
        if config_unverified:
            # The write may have landed and this process cannot prove it either
            # way, so the observed state is reported as unknown rather than as
            # "rolled back".
            config_state = "unknown"
        elif config_mutated and written is not None and (
            state_restore_failed or config_restore_failed
        ):
            # Only meaningful while this attempt's write may still be on disk.
            config_state = _observed_file_state(path, written.sha256)
        elif config_restore_attempted:
            config_state = "rolled_back"
        else:
            config_state = "untouched"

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
                # Truthful observation, not the rollback's intent: this is True
                # only when this attempt's approval record was found on disk.
                state_left_approved=bool(record_on_disk),
                state_rollback_failed=state_restore_failed,
                approval_record_on_disk=record_on_disk,
                config_state=config_state,
                timeout=timeout,
            )
        except Exception:
            # Best effort: the original failure is what the caller must see.
            pass

        if rollback_problems:
            # The in-process rollback could not finish, so the journal is kept:
            # the next gate check refuses instead of letting an approval whose
            # success was never audit-logged authorise a run.
            journal_state = STATE_RECOVERY_REQUIRED
            _finish_journal(journal, journal_state)
            headline, recovery = _locked_outcome(
                path=path,
                state_restore_failed=state_restore_failed,
                record_on_disk=record_on_disk,
                config_state=config_state,
            )
            raise FDGateApprovalLockedError(
                headline
                + " ("
                + "; ".join(rollback_problems)
                + "). "
                + recovery
                + " An interrupted-approval journal was kept at "
                + str(journal_dir)
                + ", so the gate refuses to authorise anything until it is "
                "resolved. Original error: "
                + str(exc),
                headline=headline,
                approval_record_on_disk=record_on_disk,
                config_state=config_state,
            ) from exc
        _finish_journal(journal, journal_state)
        raise

    # The approval is committed and audit-logged. Retiring the journal record is
    # a cleanup step: a failure here must never roll the configuration or the
    # pipeline state back, and must never append a failed-approval audit record.
    # The record is left for recovery, which recognises the committed state and
    # retires it without undoing anything.
    retirement_problem = _retire_committed_journal(journal)
    if retirement_problem is not None:
        try:
            audit_fn(
                auth_settings_used,
                _AUDIT_RETIREMENT_WARNING,
                username=approver["username"],
                role=approver["role"],
                project=project_id,
                approval_id=approval_id,
                config_path=str(path),
                warning=retirement_problem,
                timeout=timeout,
            )
        except Exception:
            # Best effort: the approval succeeded and must not be reported as a
            # failure because a warning could not be recorded.
            pass
    return record
