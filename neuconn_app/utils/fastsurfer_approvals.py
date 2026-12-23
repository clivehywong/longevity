"""Append-only, hash-chained FastSurfer input-approval ledger (service layer).

Stage 2b-i of the HPC-WORKFLOW lane.  Pure Python: standard library plus the
existing internal modules only.  This module never imports ``streamlit``,
``paramiko`` or ``utils.hpc``; an :class:`~utils.projects.Project` and an auth
settings mapping are supplied by the caller.

What this module owns
---------------------
* one append-only, hash-chained ledger at
  ``<project.audit_dir>/fastsurfer_approvals.jsonl``;
* four approval kinds -- ``geometry_input``, ``identity_input``,
  ``single_run_exception`` and ``pilot_include`` -- plus a ``revocation`` event
  kind that points at the approval it revokes;
* **currency** verification: an approval only counts while the evidence it was
  recorded against is still the current evidence.

Fail-closed rules
-----------------
* A ledger that cannot be verified is never repaired, never truncated and never
  silently skipped: :func:`read_events` raises and :func:`verify_ledger` returns
  ``False``.
* The actor of every recorded approval is resolved **fresh** from the users
  file; a session-supplied role string is never trusted.
* ``rejected`` and ``unknown`` identity statuses are never approvable and are
  never overridable by a ``pilot_include``.
* A ``pilot_include`` whose recorded ``identity_evidence_sha256`` no longer
  matches the current identity evidence stops applying automatically.

Geometry method binding
-----------------------
A ``geometry_input`` approval records the **averaging tool method** that the T1
preparation plan runs, i.e. :data:`utils.fastsurfer_t1.T1_PREP_METHOD`
(``"fsl_flirt_fslmerge_mean"``).  That is deliberately *not* the stage-1
:data:`utils.fastsurfer_spec.APPROVED_AVERAGING_METHOD` value, which is the
``T1Input.averaging_method`` field owned by stage 1 / stage 2a.  Exactly one
value is accepted, so an approval can never be replayed against a different
averaging tool.

Hashing
-------
Every hash in this module -- and in the three sibling service modules that
import it -- is the SHA-256 of
``json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)``,
the ``identity_ledger.py`` pattern.  Values that are not JSON-safe are refused
rather than coerced.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import auth as auth_module
from .fastsurfer_spec import (
    SingleRunException,
    normalize_session_label,
    normalize_subject_label,
)
from .fastsurfer_t1 import T1_PREP_METHOD, T1RunFile
from .fastsurfer_workflow import normalize_identity_status
from .paths import file_lock

__all__ = [
    "APPROVAL_LEDGER_NAME",
    "APPROVAL_SCHEMA_VERSION",
    "APPROVAL_KINDS",
    "REVOCATION_KIND",
    "MIN_REASON_LENGTH",
    "APPROVER_ROLES",
    "GEOMETRY_APPROVAL_METHOD",
    "PILOT_OVERRIDE_REASON_CODES",
    "ServiceRefusal",
    "refuse",
    "utc_now_iso",
    "canonical_json",
    "hash_payload",
    "ApprovalLedgerView",
    "CurrentInputApprovals",
    "ledger_path",
    "read_events",
    "verify_ledger",
    "resolve_approval_actor",
    "resolve_admin_actor",
    "current_state",
    "current_approval",
    "record_approval",
    "revoke_approval",
    "approve_geometry_input",
    "approve_identity_input",
    "approve_pilot_include",
    "approve_single_run_exception",
    "single_run_exception_from_event",
    "pilot_includes_for_inventory",
    "require_current_input_approvals",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: File name of the append-only approval ledger inside ``project.audit_dir``.
APPROVAL_LEDGER_NAME = "fastsurfer_approvals.jsonl"

#: Bumped on any structural change to an approval event.
APPROVAL_SCHEMA_VERSION = 1

#: The approval kinds this ledger records.
APPROVAL_KINDS: Tuple[str, ...] = (
    "geometry_input",
    "identity_input",
    "single_run_exception",
    "pilot_include",
)

#: The event kind that revokes a previously recorded approval.
REVOCATION_KIND = "revocation"

#: Minimum length of a stripped decision reason.
MIN_REASON_LENGTH = 10

#: Roles that may record an approval.
APPROVER_ROLES: Tuple[str, ...] = ("admin", "analyst")

#: The single averaging tool method a ``geometry_input`` approval may record.
GEOMETRY_APPROVAL_METHOD = T1_PREP_METHOD

#: The only override reason codes a ``pilot_include`` may carry.
PILOT_OVERRIDE_REASON_CODES: Tuple[str, ...] = (
    "review_required",
    "single_session",
    "excluded",
)

_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EVENT_FIELDS: Tuple[str, ...] = (
    "schema_version",
    "event_id",
    "approval_id",
    "kind",
    "timestamp",
    "actor",
    "role",
    "project_id",
    "subject",
    "session",
    "reason",
    "payload",
    "prev_hash",
    "event_hash",
)
_EMPTY_HEAD_HASH = "0" * 64


# ---------------------------------------------------------------------------
# The one structured service refusal
# ---------------------------------------------------------------------------


class ServiceRefusal(RuntimeError):
    """A structured, machine-readable refusal raised by a service entry point.

    ``code`` is a stable machine token, ``details`` is a JSON-safe mapping and
    ``refusals`` optionally carries nested structured refusals (for example the
    :class:`utils.fastsurfer_spec.Refusal` items of an upstream stage).
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Optional[Mapping[str, Any]] = None,
        refusals: Sequence[Any] = (),
    ) -> None:
        self.code = str(code)
        self.message = str(message)
        self.details: Dict[str, Any] = dict(details or {})
        self.refusals: Tuple[Any, ...] = tuple(refusals)
        super().__init__(f"[{self.code}] {self.message}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
            "refusals": [
                item.to_dict() if hasattr(item, "to_dict") else item
                for item in self.refusals
            ],
        }


def refuse(code: str, message: str, **details: Any) -> ServiceRefusal:
    """Build a one-refusal :class:`ServiceRefusal` (the shared helper)."""

    return ServiceRefusal(code, message, details=details)


# ---------------------------------------------------------------------------
# Canonical JSON and hashing (the ``identity_ledger.py`` pattern)
# ---------------------------------------------------------------------------


def canonical_json(value: Any) -> str:
    """Deterministic canonical JSON used by every hash in the service layer."""

    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
    except (TypeError, ValueError) as exc:
        raise refuse(
            "service_payload_not_json_safe",
            f"a value cannot be canonically encoded: {type(exc).__name__}: {exc}.",
        ) from exc


def hash_payload(value: Any) -> str:
    """SHA-256 hex digest of :func:`canonical_json` of *value*."""

    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def utc_now_iso() -> str:
    """UTC ISO-8601 timestamp with seconds resolution and an explicit offset."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def _require_label(value: Any, *, label: str, prefix: str) -> str:
    """Normalise and validate one BIDS label, refusing path-like values."""

    normaliser = normalize_subject_label if prefix == "sub-" else normalize_session_label
    text = normaliser(value)
    if not text:
        raise refuse(
            "service_input_invalid",
            f"{label} is required and must not be empty.",
            label=label,
        )
    if not _LABEL_RE.match(text) or ".." in text:
        raise refuse(
            "service_input_invalid",
            f"{label} {text!r} must match {_LABEL_RE.pattern} and must not contain a "
            "'..' traversal segment.",
            label=label,
            value=text,
        )
    return text


def _require_sha256(value: Any, *, label: str, code: str = "service_input_invalid") -> str:
    text = _text(value).lower()
    if not _SHA256_RE.match(text):
        raise refuse(
            code,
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


def _assert_json_safe(value: Any, *, path: str = "$") -> Any:
    """Return *value* as plain JSON data, refusing control characters."""

    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise refuse(
                "service_payload_not_json_safe",
                f"a non-finite float at {path} cannot be recorded.",
                path=path,
            )
        return value
    if isinstance(value, str):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise refuse(
                "service_payload_not_json_safe",
                f"the string at {path} contains a raw control character.",
                path=path,
            )
        return value
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise refuse(
                    "service_payload_not_json_safe",
                    f"the mapping key {key!r} at {path} is not a string.",
                    path=path,
                )
            result[key] = _assert_json_safe(item, path=f"{path}.{key}")
        return result
    if isinstance(value, (list, tuple)):
        return [_assert_json_safe(item, path=f"{path}[{i}]") for i, item in enumerate(value)]
    raise refuse(
        "service_payload_not_json_safe",
        f"a value of type {type(value).__name__} at {path} is not JSON data.",
        path=path,
    )


def _run_entry(run: Any, *, subject: str, session: str, label: str) -> Dict[str, Any]:
    """Return the canonical ``{run_id, relative_path, sha256}`` of one run."""

    if isinstance(run, T1RunFile):
        run_id, relative_path, sha256 = run.run_id, run.relative_path, run.sha256
    elif isinstance(run, Mapping):
        run_id = run.get("run_id")
        relative_path = run.get("relative_path")
        sha256 = run.get("sha256")
    else:
        raise refuse(
            "service_input_invalid",
            f"{label} must be a T1RunFile or a mapping, not {type(run).__name__}.",
            label=label,
        )
    run_id_text = _text(run_id)
    if not run_id_text or not _LABEL_RE.match(run_id_text) or ".." in run_id_text:
        raise refuse(
            "service_input_invalid",
            f"{label}.run_id {run_id_text!r} must match {_LABEL_RE.pattern}.",
            label=label,
        )
    path_text = _text(relative_path)
    prefix = f"{subject}/{session}/anat/"
    if (
        not path_text
        or path_text.startswith("/")
        or "\\" in path_text
        or ".." in path_text.split("/")
        or not path_text.startswith(prefix)
    ):
        raise refuse(
            "service_input_invalid",
            f"{label}.relative_path must be a relative POSIX path under {prefix!r} "
            "with no '..' segment.",
            label=label,
            value=path_text,
            required_prefix=prefix,
        )
    digest = _require_sha256(sha256, label=f"{label}.sha256", code="t1_hash_invalid")
    return {"run_id": run_id_text, "relative_path": path_text, "sha256": digest}


def _canonical_run_list(runs: Any, *, subject: str, session: str, label: str) -> List[Dict[str, Any]]:
    entries = [
        _run_entry(run, subject=subject, session=session, label=f"{label}[{index}]")
        for index, run in enumerate(_require_sequence(runs, label=label))
    ]
    return sorted(entries, key=lambda item: item["relative_path"])


# ---------------------------------------------------------------------------
# Ledger path, reading and verification
# ---------------------------------------------------------------------------


def ledger_path(project: Any) -> Path:
    """The approval ledger path of *project* (never created here)."""

    audit_dir = getattr(project, "audit_dir", None)
    if not audit_dir:
        raise refuse(
            "service_input_invalid",
            "the project exposes no audit_dir, so no approval ledger can be located.",
        )
    return Path(audit_dir) / APPROVAL_LEDGER_NAME


def _event_hash(event: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_hash"}
    return hash_payload(payload)


def _validate_event(event: Any, *, line_number: int, previous: str) -> Dict[str, Any]:
    if not isinstance(event, dict):
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} of the approval ledger is not a JSON object.",
            line=line_number,
        )
    missing = [name for name in _EVENT_FIELDS if name not in event]
    if missing:
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} of the approval ledger is missing {missing}.",
            line=line_number,
            missing=missing,
        )
    if event.get("schema_version") != APPROVAL_SCHEMA_VERSION:
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} declares schema version "
            f"{event.get('schema_version')!r}, expected {APPROVAL_SCHEMA_VERSION}.",
            line=line_number,
            schema_version=str(event.get("schema_version")),
        )
    if event.get("kind") not in APPROVAL_KINDS + (REVOCATION_KIND,):
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} declares the unknown kind {event.get('kind')!r}.",
            line=line_number,
            kind=str(event.get("kind")),
        )
    if not isinstance(event.get("payload"), dict):
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} carries a non-object payload.",
            line=line_number,
        )
    if str(event.get("prev_hash", "")) != previous:
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} does not chain onto the previous event.",
            line=line_number,
            recorded_prev_hash=str(event.get("prev_hash", "")),
            expected_prev_hash=previous,
        )
    if str(event.get("event_hash", "")) != _event_hash(event):
        raise refuse(
            "approval_ledger_corrupt",
            f"line {line_number} carries an event hash that does not match its "
            "content; the ledger was modified.",
            line=line_number,
        )
    return dict(event)


def read_events(project: Any) -> Tuple[Dict[str, Any], ...]:
    """Return every ledger event, failing closed on any unusable line.

    A missing file is an empty ledger.  A blank line, a non-JSON line (including
    a torn final line), a non-object line, a broken ``prev_hash`` link and an
    ``event_hash`` mismatch are all refused; nothing is repaired and nothing is
    skipped.
    """

    path = ledger_path(project)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise refuse(
            "approval_ledger_corrupt",
            f"the approval ledger at {path} could not be read: {exc}.",
            path=str(path),
        ) from exc
    except UnicodeDecodeError as exc:
        raise refuse(
            "approval_ledger_corrupt",
            f"the approval ledger at {path} is not valid UTF-8: {exc}.",
            path=str(path),
        ) from exc

    events: List[Dict[str, Any]] = []
    previous = ""
    for line_number, line in enumerate(raw.splitlines(keepends=True), start=1):
        if not line.strip():
            raise refuse(
                "approval_ledger_corrupt",
                f"line {line_number} of the approval ledger is blank; a blank line is "
                "never skipped.",
                line=line_number,
            )
        try:
            parsed = json.loads(line)
        except (ValueError, TypeError) as exc:
            raise refuse(
                "approval_ledger_corrupt",
                f"line {line_number} of the approval ledger is not valid JSON: {exc}.",
                line=line_number,
            ) from exc
        event = _validate_event(parsed, line_number=line_number, previous=previous)
        previous = str(event["event_hash"])
        events.append(event)
    return tuple(events)


def verify_ledger(project: Any) -> bool:
    """``True`` when the ledger is absent or fully verifiable, else ``False``.

    This never raises: a caller that must fail closed on corruption calls
    :func:`read_events` (or checks this return value) and refuses.
    """

    try:
        read_events(project)
    except ServiceRefusal:
        return False
    except Exception:  # noqa: BLE001 - a verifier never raises
        return False
    return True


def _prepare_ledger_dir(path: Path) -> None:
    """Create the ledger directory privately; the caller holds the ledger lock."""

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:  # pragma: no cover - best effort on exotic file systems
        pass


def _append_event_locked(
    path: Path, event: Mapping[str, Any], events: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    """Append one event; the caller must already hold the exclusive ledger lock.

    ``events`` is the verified chain re-read inside that lock, so the append can
    never interleave with another writer.
    """

    previous = str(events[-1]["event_hash"]) if events else ""
    document = dict(event)
    document["prev_hash"] = previous
    document["event_hash"] = _event_hash(document)
    line = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - best effort on exotic file systems
        pass
    return document


def _append_event(project: Any, event: Mapping[str, Any]) -> Dict[str, Any]:
    """Append one event under the exclusive ledger lock (fail closed)."""

    path = ledger_path(project)
    lock = path.with_name(path.name + ".lock")
    with file_lock(lock):
        _prepare_ledger_dir(path)
        events = read_events(project)  # re-read inside the lock; fails closed
        return _append_event_locked(path, event, events)


def _append_or_reuse(
    project: Any,
    *,
    kind: str,
    subject_label: str,
    session_label: str,
    payload: Dict[str, Any],
    event: Mapping[str, Any],
) -> Dict[str, Any]:
    """Append one approval, or return the identical current active approval.

    The active-payload comparison and the append happen inside **one** exclusive
    ledger lock acquisition, so concurrent identical calls produce exactly one
    ledger event.  A revoked approval never counts as active, and a different
    payload always appends (and therefore supersedes) the previous one.
    """

    path = ledger_path(project)
    lock = path.with_name(path.name + ".lock")
    with file_lock(lock):
        _prepare_ledger_dir(path)
        events = read_events(project)  # re-read inside the lock; fails closed
        view = _view_from_events(events)
        active = view.active.get((kind, subject_label, session_label), ())
        if active:
            latest = active[-1]
            recorded = latest.get("payload")
            if isinstance(recorded, Mapping) and dict(recorded) == payload:
                return dict(latest)
        return _append_event_locked(path, event, events)


# ---------------------------------------------------------------------------
# Fresh actor resolution
# ---------------------------------------------------------------------------


def _fresh_account(auth: Any, username: Any) -> Dict[str, Any]:
    settings = _require_mapping(auth, label="auth")
    name = _text(username)
    if not name:
        raise refuse(
            "approval_actor_forbidden",
            "a username is required; an approval is never recorded for an empty actor.",
        )
    try:
        account = auth_module.current_account(dict(settings), name)
    except Exception as exc:  # noqa: BLE001 - an unreadable users file denies
        raise refuse(
            "approval_actor_forbidden",
            f"the account of {name!r} could not be resolved: {exc}.",
            username=name,
        ) from exc
    if account is None:
        raise refuse(
            "approval_actor_forbidden",
            f"no currently valid account exists for {name!r}; a missing, disabled or "
            "malformed account is never allowed to approve.",
            username=name,
        )
    return dict(account)


def resolve_approval_actor(
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    *,
    allowed_roles: Sequence[str] = APPROVER_ROLES,
) -> Dict[str, Any]:
    """Resolve the **fresh** account of an approver, refusing anything else."""

    account = _fresh_account(auth, username)
    project = _text(project_id)
    if not project:
        raise refuse(
            "service_input_invalid", "a project id is required to resolve an approver."
        )
    role = auth_module.user_role(account)
    if role not in tuple(allowed_roles):
        raise refuse(
            "approval_actor_forbidden",
            f"account {account.get('username')!r} carries role {role!r}, which is not "
            f"one of {list(allowed_roles)}.",
            username=str(account.get("username", "")),
            role=role,
            allowed_roles=list(allowed_roles),
        )
    if not auth_module.can_access_project(account, project):
        raise refuse(
            "approval_actor_forbidden",
            f"account {account.get('username')!r} may not act inside project {project!r}.",
            username=str(account.get("username", "")),
            project_id=project,
        )
    return {
        "username": str(account.get("username", "")),
        "role": role,
        "display_name": str(account.get("display_name", account.get("username", ""))),
    }


def resolve_admin_actor(
    auth: Mapping[str, Any], username: str, project_id: str
) -> Dict[str, Any]:
    """Resolve a **fresh administrator** account for an admin-only decision."""

    actor = resolve_approval_actor(
        auth, username, project_id, allowed_roles=("admin",)
    )
    account = _fresh_account(auth, username)
    if not auth_module.is_admin(account):
        raise refuse(
            "approval_actor_forbidden",
            f"account {actor['username']!r} is not an administrator.",
            username=actor["username"],
        )
    return actor


# ---------------------------------------------------------------------------
# Ledger state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ApprovalLedgerView:
    """The verified ledger plus its current, non-revoked approvals."""

    events: Tuple[Dict[str, Any], ...] = ()
    head_hash: str = _EMPTY_HEAD_HASH
    active: Mapping[Tuple[str, str, str], Tuple[Dict[str, Any], ...]] = field(
        default_factory=dict
    )
    all_by_approval_id: Mapping[str, Dict[str, Any]] = field(default_factory=dict)
    revoked_approval_ids: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_count": len(self.events),
            "head_hash": self.head_hash,
            "active": {
                f"{kind}|{subject}|{session}": [dict(item) for item in items]
                for (kind, subject, session), items in sorted(self.active.items())
            },
            "revoked_approval_ids": list(self.revoked_approval_ids),
        }


def _view_from_events(
    events: Sequence[Mapping[str, Any]]
) -> ApprovalLedgerView:
    """Build the ledger view from an already verified event chain."""

    by_id: Dict[str, Dict[str, Any]] = {}
    for event in events:
        approval_id = _text(event.get("approval_id"))
        if approval_id:
            by_id[approval_id] = event

    revoked: List[str] = []
    for event in events:
        if event.get("kind") != REVOCATION_KIND:
            continue
        payload = event.get("payload") or {}
        target = _text(payload.get("target_approval_id")) if isinstance(payload, Mapping) else ""
        # A revocation whose target is not in the chain marks nothing; only the
        # hash chain is verified here, never the semantics of a payload.
        if target and target in by_id and target not in revoked:
            revoked.append(target)

    active: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for event in events:
        if event.get("kind") == REVOCATION_KIND:
            continue
        approval_id = _text(event.get("approval_id"))
        if not approval_id or approval_id in revoked:
            continue
        key = (
            str(event.get("kind", "")),
            str(event.get("subject", "")),
            str(event.get("session", "")),
        )
        active.setdefault(key, []).append(event)

    head = str(events[-1]["event_hash"]) if events else _EMPTY_HEAD_HASH
    return ApprovalLedgerView(
        events=tuple(dict(item) for item in events),
        head_hash=head,
        active={key: tuple(items) for key, items in active.items()},
        all_by_approval_id=dict(by_id),
        revoked_approval_ids=tuple(revoked),
    )


def current_state(project: Any) -> ApprovalLedgerView:
    """Return the verified ledger view with revocations applied."""

    return _view_from_events(read_events(project))


def current_approval(
    project: Any,
    *,
    kind: str,
    subject: str,
    session: str,
    approval_id: str = "",
    include_pilot: bool = False,
) -> Optional[Dict[str, Any]]:
    """Return the current (latest, non-revoked) approval event, or ``None``.

    ``kind="identity_input"`` matches only ``identity_input`` unless
    ``include_pilot=True``, in which case a current ``pilot_include`` event for
    the same session also qualifies.  The pilot fallback is always explicit.
    """

    if kind not in APPROVAL_KINDS:
        raise refuse(
            "service_input_invalid",
            f"unknown approval kind {kind!r}; expected one of {list(APPROVAL_KINDS)}.",
            kind=str(kind),
        )
    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    state = current_state(project)

    wanted = _text(approval_id)
    if wanted:
        event = state.all_by_approval_id.get(wanted)
        if event is None or wanted in state.revoked_approval_ids:
            return None
        if event.get("kind") != kind:
            return None
        if event.get("subject") != subject_label or event.get("session") != session_label:
            return None
        return dict(event)

    matches = state.active.get((kind, subject_label, session_label), ())
    if matches:
        return dict(matches[-1])
    if include_pilot and kind == "identity_input":
        pilot = state.active.get(("pilot_include", subject_label, session_label), ())
        if pilot:
            return dict(pilot[-1])
    return None


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def _project_id_for(project: Any, supplied: Any) -> str:
    project_id = _text(supplied)
    if not project_id:
        raise refuse("service_input_invalid", "a project id is required.")
    recorded = _text(getattr(project, "id", ""))
    if recorded and recorded != project_id:
        raise refuse(
            "approval_project_mismatch",
            f"the supplied project id {project_id!r} does not match the project "
            f"{recorded!r} the ledger belongs to.",
            supplied=project_id,
            project=recorded,
        )
    return project_id


def record_approval(
    project: Any,
    *,
    kind: str,
    subject: str = "",
    session: str = "",
    payload: Mapping[str, Any],
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    config_project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Append one approval event after a fresh actor and payload check.

    ``kind`` must be one of :data:`APPROVAL_KINDS`; a revocation is recorded
    through :func:`revoke_approval` only.
    """

    if kind not in APPROVAL_KINDS:
        raise refuse(
            "service_input_invalid",
            f"unknown approval kind {kind!r}; expected one of {list(APPROVAL_KINDS)}.",
            kind=str(kind),
        )
    subject_label = (
        _require_label(subject, label="subject", prefix="sub-") if _text(subject) else ""
    )
    session_label = (
        _require_label(session, label="session", prefix="ses-") if _text(session) else ""
    )
    event, body = _build_approval_event(
        project,
        kind=kind,
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        config_project_id=config_project_id,
        now=now,
    )
    return _append_event(project, event)


def _build_approval_event(
    project: Any,
    *,
    kind: str,
    subject_label: str,
    session_label: str,
    payload: Mapping[str, Any],
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    config_project_id: str,
    now: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Validate and build one approval event (no hash fields, nothing appended).

    The fresh actor resolution, the reason check and the payload JSON-safety
    check all happen here, so an unauthorised caller or a too-short reason is
    refused even when the resulting approval would be an idempotent duplicate.
    """

    project_id = _project_id_for(project, config_project_id)
    actor = resolve_approval_actor(auth, username, project_id)
    reason_text = _require_reason(reason)
    body = _assert_json_safe(_require_mapping(payload, label="payload"))
    event = {
        "schema_version": APPROVAL_SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex,
        "approval_id": uuid.uuid4().hex,
        "kind": kind,
        "timestamp": _text(now) or utc_now_iso(),
        "actor": actor["username"],
        "role": actor["role"],
        "project_id": project_id,
        "subject": subject_label,
        "session": session_label,
        "reason": reason_text,
        "payload": body,
    }
    return event, body


def _record_typed_approval(
    project: Any,
    *,
    kind: str,
    subject_label: str,
    session_label: str,
    payload: Dict[str, Any],
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Record one typed approval idempotently (see :func:`_append_or_reuse`)."""

    event, body = _build_approval_event(
        project,
        kind=kind,
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        config_project_id=project_id,
        now=now,
    )
    return _append_or_reuse(
        project,
        kind=kind,
        subject_label=subject_label,
        session_label=session_label,
        payload=body,
        event=event,
    )


def revoke_approval(
    project: Any,
    *,
    target_approval_id: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Append a ``revocation`` event for an existing, still-active approval.

    The revoked approval id is recorded **only** in ``payload["target_approval_id"]``.
    """

    resolved_project = _project_id_for(project, project_id)
    actor = resolve_approval_actor(auth, username, resolved_project)
    reason_text = _require_reason(reason)
    target = _text(target_approval_id)
    if not target:
        raise refuse("service_input_invalid", "a target approval id is required.")

    state = current_state(project)
    event = state.all_by_approval_id.get(target)
    if event is None:
        raise refuse(
            "approval_not_active",
            f"no approval with id {target!r} exists in this ledger.",
            target_approval_id=target,
        )
    if event.get("kind") == REVOCATION_KIND or target in state.revoked_approval_ids:
        raise refuse(
            "approval_not_active",
            f"approval {target!r} is already revoked; a revocation is never repeated.",
            target_approval_id=target,
        )
    payload = _assert_json_safe({"target_approval_id": target})
    document = {
        "schema_version": APPROVAL_SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex,
        "approval_id": "",
        "kind": REVOCATION_KIND,
        "timestamp": _text(now) or utc_now_iso(),
        "actor": actor["username"],
        "role": actor["role"],
        "project_id": resolved_project,
        "subject": str(event.get("subject", "")),
        "session": str(event.get("session", "")),
        "reason": reason_text,
        "payload": payload,
    }
    return _append_event(project, document)


# ---------------------------------------------------------------------------
# Typed approval helpers
# ---------------------------------------------------------------------------


def approve_geometry_input(
    project: Any,
    *,
    subject: str,
    session: str,
    runs: Sequence[Any],
    method: str,
    identity_evidence_sha256: str = "",
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Record a geometry approval bound to the exact current runs and method.

    ``identity_evidence_sha256`` is accepted for call-site symmetry and is
    deliberately **not** stored: geometry currency binds the runs and the
    averaging method only, so an unrelated identity change never invalidates a
    geometry approval.
    """

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    if _text(method) != GEOMETRY_APPROVAL_METHOD:
        raise refuse(
            "geometry_method_not_approved",
            f"the geometry approval method must be {GEOMETRY_APPROVAL_METHOD!r} "
            f"(got {_text(method)!r}).",
            method=_text(method),
            expected=GEOMETRY_APPROVAL_METHOD,
        )
    entries = _canonical_run_list(runs, subject=subject_label, session=session_label, label="runs")
    if not entries:
        raise refuse("service_input_invalid", "a geometry approval needs at least one run.")
    if _text(identity_evidence_sha256):
        _require_sha256(
            identity_evidence_sha256, label="identity_evidence_sha256"
        )  # validated, never stored
    payload = {
        "runs": entries,
        "method": GEOMETRY_APPROVAL_METHOD,
        "run_count": len(entries),
    }
    return _record_typed_approval(
        project,
        kind="geometry_input",
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        project_id=project_id,
        now=now,
    )


def approve_identity_input(
    project: Any,
    *,
    subject: str,
    session: str,
    identity_status: Any,
    identity_evidence_sha256: str,
    strong_conflict: bool = False,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Record an identity approval for a session whose status is ``approved``."""

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    status = normalize_identity_status(identity_status)
    if status == "review_required":
        raise refuse(
            "identity_pilot_required",
            "a review_required identity is not approvable through approve_identity_input; "
            "record an explicit pilot include with approve_pilot_include instead.",
            subject=subject_label,
            session=session_label,
        )
    if status != "approved":
        raise refuse(
            "identity_not_approvable",
            f"an identity status of {status!r} is never approvable and is never "
            "overridable by any approval kind.",
            subject=subject_label,
            session=session_label,
            identity_status=status,
        )
    evidence = _require_sha256(
        identity_evidence_sha256, label="identity_evidence_sha256"
    )
    if strong_conflict:
        account = _fresh_account(auth, username)
        if not auth_module.can_confirm_identity(account):
            raise refuse(
                "identity_strong_conflict_forbidden",
                "resolving a strong identity conflict requires an administrator or an "
                "account holding the identity_confirm capability.",
                username=str(account.get("username", "")),
            )
    payload = {
        "identity_status": "approved",
        "identity_evidence_sha256": evidence,
        "strong_conflict": bool(strong_conflict),
    }
    return _record_typed_approval(
        project,
        kind="identity_input",
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        project_id=project_id,
        now=now,
    )


def approve_pilot_include(
    project: Any,
    *,
    subject: str,
    session: str,
    identity_status: Any,
    override_reason_code: str,
    identity_evidence_sha256: str,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Record an explicit pilot include for one overridable session."""

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    code = _text(override_reason_code)
    if code not in PILOT_OVERRIDE_REASON_CODES:
        raise refuse(
            "pilot_reason_code_invalid",
            f"override_reason_code must be one of {list(PILOT_OVERRIDE_REASON_CODES)} "
            f"(got {code!r}).",
            override_reason_code=code,
        )
    status = normalize_identity_status(identity_status)
    if status in ("rejected", "unknown"):
        raise refuse(
            "identity_not_approvable",
            f"an identity status of {status!r} is never approvable and is never "
            "overridable by a pilot include.",
            subject=subject_label,
            session=session_label,
            identity_status=status,
        )
    if code == "review_required" and status != "review_required":
        raise refuse(
            "pilot_reason_code_mismatch",
            "the 'review_required' override only overrides a review_required identity; "
            f"the supplied status normalises to {status!r}.",
            subject=subject_label,
            session=session_label,
            identity_status=status,
        )
    evidence = _require_sha256(
        identity_evidence_sha256, label="identity_evidence_sha256"
    )
    payload = {
        "identity_status": status,
        "override_reason_code": code,
        "identity_evidence_sha256": evidence,
    }
    return _record_typed_approval(
        project,
        kind="pilot_include",
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        project_id=project_id,
        now=now,
    )


def approve_single_run_exception(
    project: Any,
    *,
    subject: str,
    session: str,
    run: Any,
    reason: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    now: str = "",
) -> Dict[str, Any]:
    """Record an explicit single-run exception for one run of one session."""

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    entry = _run_entry(run, subject=subject_label, session=session_label, label="run")
    payload = {"run": entry, "mode": "single_run_copy"}
    return _record_typed_approval(
        project,
        kind="single_run_exception",
        subject_label=subject_label,
        session_label=session_label,
        payload=payload,
        reason=reason,
        auth=auth,
        username=username,
        project_id=project_id,
        now=now,
    )


def single_run_exception_from_event(event: Mapping[str, Any]) -> SingleRunException:
    """Build the stage-1 :class:`SingleRunException` of one approval event."""

    mapping = _require_mapping(event, label="event")
    if _text(mapping.get("kind")) != "single_run_exception":
        raise refuse(
            "service_input_invalid",
            "the supplied event is not a single_run_exception approval.",
            kind=str(mapping.get("kind", "")),
        )
    approval_id = _text(mapping.get("approval_id"))
    reason = _text(mapping.get("reason"))
    if not approval_id or not reason:
        raise refuse(
            "service_input_invalid",
            "a single_run_exception event needs both an approval id and a reason.",
        )
    return SingleRunException(approval_id=approval_id, reason=reason)


def pilot_includes_for_inventory(
    project: Any,
    *,
    identity_evidence_lookup: Optional[Callable[[str, str], str]] = None,
    active_only_for: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """Build stage-2a-compatible ``pilot_includes`` dicts from current events.

    When *identity_evidence_lookup* is supplied, a pilot event applies only while
    its recorded ``identity_evidence_sha256`` still equals the current evidence
    for that session, so a stale pilot include stops applying automatically.
    The latest event per ``(subject, session)`` wins.
    """

    state = current_state(project)
    latest: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for (kind, subject, session), items in sorted(state.active.items()):
        if kind != "pilot_include" or not items:
            continue
        latest[(subject, session)] = dict(items[-1])

    wanted: Optional[set] = None
    if active_only_for is not None:
        if not isinstance(active_only_for, (set, frozenset, list, tuple)):
            raise refuse(
                "service_input_invalid",
                "active_only_for must be a set of (subject, session) pairs.",
            )
        wanted = set()
        for item in active_only_for:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise refuse(
                    "service_input_invalid",
                    "every active_only_for entry must be a (subject, session) pair.",
                )
            wanted.add(
                (
                    _require_label(item[0], label="subject", prefix="sub-"),
                    _require_label(item[1], label="session", prefix="ses-"),
                )
            )

    includes: List[Dict[str, Any]] = []
    for (subject, session), event in sorted(latest.items()):
        if wanted is not None and (subject, session) not in wanted:
            continue
        payload = event.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        if _text(payload.get("override_reason_code")) not in PILOT_OVERRIDE_REASON_CODES:
            continue
        if normalize_identity_status(payload.get("identity_status")) in ("rejected", "unknown"):
            continue
        if identity_evidence_lookup is not None:
            try:
                current = _text(identity_evidence_lookup(subject, session))
            except ServiceRefusal:
                raise
            except Exception as exc:  # noqa: BLE001 - a lookup failure fails closed
                raise refuse(
                    "pilot_evidence_lookup_failed",
                    f"the identity evidence lookup failed for {subject}/{session}: {exc}.",
                    subject=subject,
                    session=session,
                ) from exc
            if current != _text(payload.get("identity_evidence_sha256")).lower():
                continue
        includes.append(
            {
                "subject": subject,
                "session": session,
                "approval_id": _text(event.get("approval_id")),
                "reason": _text(event.get("reason")),
            }
        )
    return includes


# ---------------------------------------------------------------------------
# Currency verification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CurrentInputApprovals:
    """The current, non-stale approvals that authorise one session's input."""

    geometry_event: Optional[Dict[str, Any]] = None
    identity_event: Optional[Dict[str, Any]] = None
    single_run_event: Optional[Dict[str, Any]] = None
    pilot_event: Optional[Dict[str, Any]] = None
    geometry_approval_id: str = ""
    identity_approval_id: str = ""
    single_run_exception: Optional[SingleRunException] = None
    pilot_include: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "geometry_approval_id": self.geometry_approval_id,
            "identity_approval_id": self.identity_approval_id,
            "single_run_approval_id": (
                self.single_run_exception.approval_id
                if self.single_run_exception is not None
                else ""
            ),
            "pilot_approval_id": (
                _text(self.pilot_include.get("approval_id"))
                if isinstance(self.pilot_include, Mapping)
                else ""
            ),
            "has_pilot_include": self.pilot_event is not None,
        }


def _assert_actor_still_valid(
    event: Mapping[str, Any],
    *,
    auth: Optional[Mapping[str, Any]],
    project_id: str,
    label: str,
) -> None:
    """Refuse an approval whose recorded approver is no longer authorised."""

    if auth is None:
        return
    actor = _text(event.get("actor"))
    account = _fresh_account(auth, actor)
    if auth_module.user_role(account) not in APPROVER_ROLES:
        raise refuse(
            "approval_actor_invalidated",
            f"the {label} approval was recorded by {actor!r}, whose role is no longer "
            "an approver role; the approval no longer applies.",
            label=label,
            actor=actor,
            role=auth_module.user_role(account),
        )
    if not auth_module.can_access_project(account, project_id):
        raise refuse(
            "approval_actor_invalidated",
            f"the {label} approval was recorded by {actor!r}, who may no longer act "
            f"inside project {project_id!r}; the approval no longer applies.",
            label=label,
            actor=actor,
            project_id=project_id,
        )
    payload = event.get("payload") or {}
    if isinstance(payload, Mapping) and bool(payload.get("strong_conflict")):
        if not auth_module.can_confirm_identity(account):
            raise refuse(
                "approval_actor_invalidated",
                f"the {label} approval resolved a strong identity conflict, but "
                f"{actor!r} may no longer confirm identity; the approval no longer "
                "applies.",
                label=label,
                actor=actor,
            )


def require_current_input_approvals(
    project: Any,
    *,
    subject: str,
    session: str,
    current_runs: Sequence[Any],
    identity_evidence_sha256: str,
    require_identity: bool = True,
    allow_pilot_identity: bool = False,
    single_run_required: Optional[bool] = None,
    auth: Optional[Mapping[str, Any]] = None,
    project_id: str = "",
) -> CurrentInputApprovals:
    """Verify that the current input of one session is still approved.

    The ledger is verified first; a corrupt ledger refuses everything.  Geometry
    currency binds the exact current runs (path, run id and hash) and the
    averaging method.  Identity currency binds the current
    ``identity_evidence_sha256``; an approval recorded against different evidence
    is stale and refuses.
    """

    subject_label = _require_label(subject, label="subject", prefix="sub-")
    session_label = _require_label(session, label="session", prefix="ses-")
    if not verify_ledger(project):
        raise refuse(
            "approval_ledger_corrupt",
            "the FastSurfer approval ledger could not be verified; no approval is "
            "honoured and nothing is repaired automatically.",
            subject=subject_label,
            session=session_label,
        )
    evidence = _require_sha256(
        identity_evidence_sha256, label="identity_evidence_sha256"
    )
    runs = _canonical_run_list(
        current_runs, subject=subject_label, session=session_label, label="current_runs"
    )
    if not runs:
        raise refuse(
            "service_input_invalid",
            "current_runs must name at least one T1w run.",
            subject=subject_label,
            session=session_label,
        )
    resolved_project = _text(project_id) or _text(getattr(project, "id", ""))
    state = current_state(project)

    # -- geometry --------------------------------------------------------
    geometry_matches = state.active.get(
        ("geometry_input", subject_label, session_label), ()
    )
    geometry_event: Optional[Dict[str, Any]] = None
    for candidate in reversed(geometry_matches):
        payload = candidate.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        recorded = payload.get("runs")
        if not isinstance(recorded, Sequence) or isinstance(recorded, (str, bytes)):
            continue
        normalised = sorted(
            (
                {
                    "run_id": _text(item.get("run_id")),
                    "relative_path": _text(item.get("relative_path")),
                    "sha256": _text(item.get("sha256")).lower(),
                }
                for item in recorded
                if isinstance(item, Mapping)
            ),
            key=lambda item: item["relative_path"],
        )
        if normalised != runs:
            continue
        if _text(payload.get("method")) != GEOMETRY_APPROVAL_METHOD:
            continue
        geometry_event = dict(candidate)
        break
    if geometry_event is None:
        raise refuse(
            "approval_stale_or_missing",
            "no current geometry_input approval matches the current T1w runs and the "
            "approved averaging method; record a fresh geometry approval.",
            kind="geometry_input",
            subject=subject_label,
            session=session_label,
            run_count=len(runs),
        )
    _assert_actor_still_valid(
        geometry_event, auth=auth, project_id=resolved_project, label="geometry_input"
    )

    # -- identity --------------------------------------------------------
    identity_event: Optional[Dict[str, Any]] = None
    pilot_event: Optional[Dict[str, Any]] = None
    pilot_include: Optional[Dict[str, Any]] = None
    if require_identity:
        for candidate in reversed(
            state.active.get(("identity_input", subject_label, session_label), ())
        ):
            payload = candidate.get("payload") or {}
            if not isinstance(payload, Mapping):
                continue
            if _text(payload.get("identity_evidence_sha256")).lower() != evidence:
                continue
            if normalize_identity_status(payload.get("identity_status")) != "approved":
                continue
            identity_event = dict(candidate)
            break
        if identity_event is None and allow_pilot_identity:
            for candidate in reversed(
                state.active.get(("pilot_include", subject_label, session_label), ())
            ):
                payload = candidate.get("payload") or {}
                if not isinstance(payload, Mapping):
                    continue
                if _text(payload.get("identity_evidence_sha256")).lower() != evidence:
                    continue
                if _text(payload.get("override_reason_code")) not in PILOT_OVERRIDE_REASON_CODES:
                    continue
                if normalize_identity_status(payload.get("identity_status")) in (
                    "rejected",
                    "unknown",
                ):
                    continue
                pilot_event = dict(candidate)
                identity_event = pilot_event
                pilot_include = {
                    "subject": subject_label,
                    "session": session_label,
                    "approval_id": _text(candidate.get("approval_id")),
                    "reason": _text(candidate.get("reason")),
                }
                break
        if identity_event is None:
            raise refuse(
                "approval_stale_or_missing",
                "no current identity_input approval matches the current identity "
                "evidence for this session.",
                kind="identity_input",
                subject=subject_label,
                session=session_label,
            )
        _assert_actor_still_valid(
            identity_event,
            auth=auth,
            project_id=resolved_project,
            label="pilot_include" if pilot_event is not None else "identity_input",
        )

    # -- single-run exception -------------------------------------------
    needs_single = (
        bool(single_run_required) if single_run_required is not None else len(runs) == 1
    )
    single_run_event: Optional[Dict[str, Any]] = None
    single_run_exception: Optional[SingleRunException] = None
    if needs_single:
        if len(runs) != 1:
            raise refuse(
                "single_run_exception_invalid",
                "a single-run exception was required, but the session currently has "
                f"{len(runs)} runs.",
                subject=subject_label,
                session=session_label,
                run_count=len(runs),
            )
        sole = runs[0]
        for candidate in reversed(
            state.active.get(("single_run_exception", subject_label, session_label), ())
        ):
            payload = candidate.get("payload") or {}
            if not isinstance(payload, Mapping):
                continue
            recorded_run = payload.get("run")
            if not isinstance(recorded_run, Mapping):
                continue
            if _text(recorded_run.get("sha256")).lower() != sole["sha256"]:
                continue
            single_run_event = dict(candidate)
            single_run_exception = single_run_exception_from_event(candidate)
            break
        if single_run_event is None or single_run_exception is None:
            raise refuse(
                "approval_stale_or_missing",
                "the session has a single T1w run and no current single_run_exception "
                "approval matches it.",
                kind="single_run_exception",
                subject=subject_label,
                session=session_label,
            )
        _assert_actor_still_valid(
            single_run_event,
            auth=auth,
            project_id=resolved_project,
            label="single_run_exception",
        )

    return CurrentInputApprovals(
        geometry_event=geometry_event,
        identity_event=identity_event,
        single_run_event=single_run_event,
        pilot_event=pilot_event,
        geometry_approval_id=_text(geometry_event.get("approval_id")),
        identity_approval_id=(
            _text(identity_event.get("approval_id")) if identity_event else ""
        ),
        single_run_exception=single_run_exception,
        pilot_include=pilot_include,
    )
