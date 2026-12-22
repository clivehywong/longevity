"""A minimal write-ahead journal for mutations that span several files.

Why this exists
---------------
Every single-file write in this application is already atomic: it is serialised,
written to a same-directory temporary file, fsynced and moved over the target
with ``os.replace``, and the conflict-safe writers re-read and hash-check inside
one bounded lock. What is *not* atomic is a **sequence** of such writes.

The FD-gate approval writes the configuration file, then the pipeline-state
file, then the success audit record. Uncommit renames a BIDS session, a manifest
and a DICOM archive, then rewrites a job record, an identity history, an identity
registry and the QC status. If the process dies between two of those steps, the
half-applied sequence is invisible: nothing on disk says the transaction was
interrupted, and a gate that only reads the configuration and the state cannot
tell an approved gate from an approval whose success was never audit-logged.

This module makes an interrupted sequence **detectable**, makes recovery
**deterministic**, and makes the residual **precisely reportable**. It is not a
distributed transaction, it does not make several files atomic, and it does not
close the check-to-launch race:

* It never forward-completes. Recovery always rolls back, because completing a
  transaction forward would fabricate an approval and a success audit that no
  operator ever saw.
* It never deletes or overwrites a file whose content is not provably the one
  this transaction produced. A file a third-party writer has changed since is
  left untouched and the transaction is reported as ``recovery_required``.
* It never rewrites an audit log. Audit records are append-only.
* It never acts outside the anchors the transaction declared.

Layout
------
``<anchor>/txn/<kind>/<txn_id>.json`` plus a liveness lock
``<txn_id>.json.lock``. One directory per *kind*, so a recoverer for one kind
never rolls back a transaction of another kind, and so a message about one kind
can never instruct an operator to redo a different kind of operation. Nothing
that existed before this module changes: the ``txn`` tree is new.

Liveness
--------
The writer holds an exclusive ``flock`` on ``<txn_id>.json.lock`` for the whole
transaction. A recoverer takes that same lock with ``LOCK_EX | LOCK_NB`` and
**holds it for the whole recovery**, so two recoverers can never both undo the
same transaction, never append the recovery audit twice and never recreate a
record one of them already retired.

* acquired — the owner is gone, the journal is **stale** and may be recovered;
* refused — a writer or another recoverer holds it; nothing is touched;
* the lock file cannot be opened — **fail closed**. An unopenable lock is never
  read as "inactive".

This avoids PID reuse and is deterministic.

Locking
-------
The journal liveness lock is never acquired while a configuration,
pipeline-state, job or audit lock is held, and the record writes take no lock at
all (the writer already holds its own).

Recovery restores a file **under a lock**, re-reading and re-comparing the
digest inside it, so a racing writer's bytes are never overwritten by a stale
pre-image. Be precise about what that lock is:

* For the **configuration file**, the **pipeline-state file** and the **job
  record**, the lock is the advisory lock their own conflict-safe writers
  already hold: ``<config name>.lock`` next to the configuration file,
  ``<state name>.lock`` next to the pipeline-state file, and the declared
  ``<job dir>/job.lock`` for the job record. A cooperating writer therefore
  cannot slip between the check and the restore.
* For every other journalled target — the **identity history**, the **identity
  registry** and the **QC status** — there is **no normal writer lock**. The
  derived ``<path>.lock`` serialises *recoverers* against each other and
  against any writer that happens to take it; it does **not** exclude a writer
  that does not. For those targets the check-then-restore window is therefore
  real, and a writer that lands inside it makes the step a conflict that is
  reported and left untouched. Widening that would mean adding locks to writers
  this module does not own, which is deliberately out of scope.

Containment
-----------
Every step path, every rename destination, every declared lock path and the
audit path must be absolute and inside the anchors the transaction declared.
Symlinked targets and paths that escape the anchors are refused at creation
**and** at recovery, and recovery validates every target against both the
record's anchors and the anchors the recoverer itself was given before anything
is undone. A record may declare an anchor a given recoverer was not given — the
audit log's directory is the usual case — and that is not itself a reason to
refuse; what is enforced is that this recoverer never acts outside its own
anchors.
"""

from __future__ import annotations

import base64
import binascii
import errno
import fcntl
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .paths import (
    PathSafetyError,
    atomic_write_bytes,
    atomic_write_json,
    ensure_within,
    file_lock,
    sha256_bytes,
)

__all__ = [
    "JOURNAL_SCHEMA_VERSION",
    "STATE_APPLIED",
    "STATE_COMMITTED",
    "STATE_INTENT",
    "STATE_RECOVERY_REQUIRED",
    "STATE_ROLLED_BACK",
    "STEP_RENAME",
    "STEP_WRITE",
    "JournalError",
    "JournalStep",
    "PendingJournal",
    "RecoveryOutcome",
    "TransactionJournal",
    "journal_directory",
    "journal_root",
    "pending_journals",
    "recover_journals",
    "refuse_pending_journals",
    "unresolved_outcomes",
]

#: Schema version of the journal record. A record without it is unreadable and
#: is never acted on.
JOURNAL_SCHEMA_VERSION = 1

#: Directory name holding the journals, relative to the caller's anchor.
JOURNAL_DIRNAME = "txn"

#: Suffix of the journal record.
JOURNAL_SUFFIX = ".json"

#: Suffix of the liveness lock that guards one journal record.
JOURNAL_LOCK_SUFFIX = ".json.lock"

#: Journal states. A record that exists at all means the transaction did not
#: reach a clean terminal state.
STATE_INTENT = "intent"
STATE_APPLIED = "applied"
STATE_COMMITTED = "committed"
STATE_ROLLED_BACK = "rolled_back"
STATE_RECOVERY_REQUIRED = "recovery_required"

_KNOWN_STATES = frozenset(
    {
        STATE_INTENT,
        STATE_APPLIED,
        STATE_COMMITTED,
        STATE_ROLLED_BACK,
        STATE_RECOVERY_REQUIRED,
    }
)

#: Terminal states whose record is deleted rather than kept.
_TERMINAL_STATES = frozenset({STATE_COMMITTED, STATE_ROLLED_BACK})

#: Step kinds.
STEP_WRITE = "write"
STEP_RENAME = "rename"

#: Per-step recovery results.
RESULT_ALREADY_CLEAN = "already_clean"
RESULT_RESTORED = "restored"
RESULT_CONFLICT = "conflict"
RESULT_ERROR = "error"

#: Recovery actions.
ACTION_ROLLED_BACK = "rolled_back"
ACTION_COMMITTED = "committed"
ACTION_RECOVERY_REQUIRED = "recovery_required"
ACTION_ACTIVE = "active"
ACTION_UNREADABLE = "unreadable"
ACTION_GONE = "gone"
ACTION_UNSAFE = "unsafe"

#: Liveness-lock states.
LOCK_FREE = "free"
LOCK_HELD = "held"
LOCK_UNOPENABLE = "unopenable"

#: Upper bound on the pre-image bytes a journal will carry. Only small
#: JSON/YAML documents are journalled; a larger file is refused rather than
#: silently journalled without a usable pre-image.
MAX_PREIMAGE_BYTES = 8 * 1024 * 1024

#: Default bounded wait for a target file's own lock during recovery.
DEFAULT_TARGET_LOCK_TIMEOUT = 10.0

#: What an operator should do next, per kind. A message about one kind must
#: never instruct an operator to redo an operation of another kind.
KIND_REMEDY: Dict[str, str] = {
    "fd_gate_approval": (
        "resolve it, then approve the FD gate again"
    ),
    "uncommit": (
        "resolve it, then preview the uncommit again"
    ),
}
DEFAULT_REMEDY = "resolve it, then retry the operation it belongs to"

_SAFE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


class JournalError(RuntimeError):
    """The journal could not be written, read or used."""


# ---------------------------------------------------------------------------
# Strict field validation
# ---------------------------------------------------------------------------


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _require_bool(value: Any, what: str) -> bool:
    """Return *value* only when it is a real JSON boolean.

    ``bool("false")`` is ``True``; a hand-edited record must never be able to
    turn a stored string into a flag.
    """

    if not isinstance(value, bool):
        raise JournalError(
            f"{what} must be a JSON boolean, not a JSON {_json_type_name(value)}"
        )
    return value


def _optional_bool(value: Any, what: str) -> Optional[bool]:
    if value is None:
        return None
    return _require_bool(value, what)


def _optional_digest(value: Any, what: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise JournalError(
            f"{what} must be null or a lowercase 64-character SHA-256 hex digest"
        )
    return value


def _optional_mode(value: Any, what: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0o7777:
        raise JournalError(f"{what} must be null or a permission bitmask")
    return value


def _safe_token(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _SAFE_TOKEN_RE.fullmatch(value):
        raise JournalError(
            f"{what} must be a short token of letters, digits, '_', '.' or '-'"
        )
    return value


def _require_str(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise JournalError(f"{what} must be a non-empty string")
    return value


# ---------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------


def _normalise_anchors(anchors: Any) -> Tuple[Path, ...]:
    if isinstance(anchors, (str, Path)):
        anchors = [anchors]
    if not isinstance(anchors, (list, tuple)) or not anchors:
        raise JournalError("a journal must declare at least one anchor")
    resolved: List[Path] = []
    for anchor in anchors:
        if not isinstance(anchor, (str, Path)):
            raise JournalError("a journal anchor must be a path")
        path = Path(anchor)
        if not path.is_absolute():
            raise JournalError(f"a journal anchor must be absolute: {anchor!r}")
        try:
            resolved.append(path.resolve())
        except OSError as exc:  # pragma: no cover - defensive
            raise JournalError(f"anchor {anchor!r} could not be resolved ({exc})")
    return tuple(resolved)


def _contained(value: Any, anchors: Sequence[Path], *, what: str) -> Path:
    """Return *value* as an absolute path inside one of *anchors*.

    A relative path, a symlinked target and a path that escapes every anchor
    are all refused. The check is what keeps a hand-edited or hostile record
    from making recovery read, write, rename or delete something outside the
    transaction's own scope.
    """

    if not isinstance(value, (str, Path)) or not str(value):
        raise JournalError(f"{what} must be a non-empty path")
    raw = Path(str(value))
    if not raw.is_absolute():
        raise JournalError(f"{what} must be an absolute path: {raw}")
    if raw.is_symlink():
        raise JournalError(f"{what} must not be a symbolic link: {raw}")
    for anchor in anchors:
        try:
            return ensure_within(anchor, raw)
        except PathSafetyError:
            continue
    raise JournalError(
        f"{what} escapes every declared anchor ({', '.join(str(a) for a in anchors)}): {raw}"
    )


def _anchors_from_record(document: Dict[str, Any]) -> Tuple[Path, ...]:
    raw = document.get("anchors")
    if not isinstance(raw, list) or not raw:
        raise JournalError("the record declares no anchors")
    return _normalise_anchors(raw)


def _contained_in_both(
    value: Any,
    record_anchors: Sequence[Path],
    recoverer_anchors: Sequence[Path],
    *,
    what: str,
) -> Path:
    """Return *value* only when it is inside **both** anchor sets.

    The record's anchors bound what that transaction declared; the recoverer's
    anchors bound what this process is willing to touch. A target outside
    either is refused, and the whole record is refused before anything is
    undone, so one bad step cannot leave the rest half-undone.
    """

    path = _contained(value, record_anchors, what=what)
    return _contained(path, recoverer_anchors, what=what)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def journal_root(anchor: Any) -> Path:
    """Return the shared journal root for *anchor*."""

    return Path(anchor) / JOURNAL_DIRNAME


def journal_directory(anchor: Any, kind: str) -> Path:
    """Return the journal directory for one *kind* under *anchor*."""

    return journal_root(anchor) / _safe_token(kind, "a journal kind")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _file_mode(path: Path) -> Optional[int]:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _lock_path(record_path: Path) -> Path:
    return record_path.with_name(record_path.name + ".lock")


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@dataclass
class JournalStep:
    """One journalled mutation and the pre-image needed to undo it."""

    name: str
    kind: str
    path: str
    dest: Optional[str] = None
    before_exists: bool = False
    before_sha256: Optional[str] = None
    before_b64: Optional[str] = None
    before_mode: Optional[int] = None
    after_sha256: Optional[str] = None
    after_exists: Optional[bool] = None
    applied: bool = False
    lock_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "path": self.path,
            "dest": self.dest,
            "before_exists": self.before_exists,
            "before_sha256": self.before_sha256,
            "before_b64": self.before_b64,
            "before_mode": self.before_mode,
            "after_sha256": self.after_sha256,
            "after_exists": self.after_exists,
            "applied": self.applied,
            "lock_path": self.lock_path,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "JournalStep":
        if not isinstance(raw, dict):
            raise JournalError("a journal step is not a JSON object")
        kind = raw.get("kind")
        if kind not in (STEP_WRITE, STEP_RENAME):
            raise JournalError(f"unknown journal step kind: {kind!r}")
        name = _safe_token(raw.get("name"), "a journal step name")
        path = _require_str(raw.get("path"), f"journal step {name!r} path")
        dest = raw.get("dest")
        if kind == STEP_RENAME:
            dest = _require_str(dest, f"rename journal step {name!r} destination")
        elif dest is not None:
            raise JournalError(
                f"write journal step {name!r} must not carry a destination"
            )
        before_b64 = raw.get("before_b64")
        if before_b64 is not None and not isinstance(before_b64, str):
            raise JournalError(f"journal step {name!r} has a non-string pre-image")
        lock_path = raw.get("lock_path")
        if lock_path is not None:
            lock_path = _require_str(lock_path, f"journal step {name!r} lock path")
        return cls(
            name=name,
            kind=kind,
            path=path,
            dest=dest,
            before_exists=_require_bool(
                raw.get("before_exists"), f"journal step {name!r} before_exists"
            ),
            before_sha256=_optional_digest(
                raw.get("before_sha256"), f"journal step {name!r} before_sha256"
            ),
            before_b64=before_b64,
            before_mode=_optional_mode(
                raw.get("before_mode"), f"journal step {name!r} before_mode"
            ),
            after_sha256=_optional_digest(
                raw.get("after_sha256"), f"journal step {name!r} after_sha256"
            ),
            after_exists=_optional_bool(
                raw.get("after_exists"), f"journal step {name!r} after_exists"
            ),
            applied=_require_bool(raw.get("applied"), f"journal step {name!r} applied"),
            lock_path=lock_path,
        )


# ---------------------------------------------------------------------------
# Descriptions
# ---------------------------------------------------------------------------


@dataclass
class PendingJournal:
    """A journal found on disk, described without changing anything."""

    path: Path
    txn_id: Optional[str]
    kind: Optional[str]
    state: Optional[str]
    actor: Optional[str]
    lock_state: str
    problem: Optional[str] = None

    @property
    def active(self) -> bool:
        """Whether this record must be left alone.

        A held lock and an unopenable lock both count: an unopenable lock is
        never read as "inactive".
        """

        return self.lock_state != LOCK_FREE

    def remedy(self) -> str:
        return KIND_REMEDY.get(self.kind or "", DEFAULT_REMEDY)

    def describe(self) -> str:
        """Return a bounded, truthful one-line description."""

        if self.problem is not None:
            return f"{self.path.name} ({self.problem})"
        holder = {
            LOCK_HELD: "a writer or another recoverer holds its lock",
            LOCK_UNOPENABLE: "its lock file could not be opened",
            LOCK_FREE: "stale",
        }[self.lock_state]
        return (
            f"{self.kind or 'unknown'} transaction {self.txn_id or 'unknown'} "
            f"in state {self.state or 'unknown'} ({holder})"
        )


@dataclass
class RecoveryOutcome:
    """What recovery did, or refused to do, for one journal."""

    path: Path
    txn_id: Optional[str]
    kind: Optional[str]
    state_before: Optional[str]
    action: str
    step_results: List[Dict[str, Any]] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return self.action in (ACTION_ROLLED_BACK, ACTION_COMMITTED, ACTION_GONE)

    def remedy(self) -> str:
        return KIND_REMEDY.get(self.kind or "", DEFAULT_REMEDY)

    def describe(self) -> str:
        parts = [f"{self.kind or 'unknown'} transaction {self.txn_id or 'unknown'}"]
        if self.action == ACTION_ROLLED_BACK:
            parts.append("was rolled back completely")
        elif self.action == ACTION_COMMITTED:
            parts.append("had already completed and was retired")
        elif self.action == ACTION_GONE:
            parts.append("had already been retired by another recoverer")
        elif self.action == ACTION_RECOVERY_REQUIRED:
            parts.append("could not be rolled back completely")
        elif self.action == ACTION_ACTIVE:
            parts.append("is still being written or recovered")
        elif self.action == ACTION_UNSAFE:
            parts.append("was refused because it points outside its anchors")
        else:
            parts.append("could not be read")
        if self.problems:
            parts.append("problems: " + "; ".join(self.problems))
        return " — ".join(parts)


# ---------------------------------------------------------------------------
# Liveness lock
# ---------------------------------------------------------------------------


class _LivenessLock:
    """An exclusive ``flock`` held for the lifetime of one transaction."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._handle = None

    @property
    def path(self) -> Path:
        return self._path

    def acquire(self, *, blocking: bool) -> bool:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self._path, "a+", encoding="utf-8")
        except OSError as exc:
            raise JournalError(
                f"the journal lock {self._path} could not be opened ({exc})"
            ) from exc
        try:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(handle.fileno(), flags)
        except OSError as exc:
            handle.close()
            if not blocking and exc.errno in (errno.EAGAIN, errno.EACCES):
                return False
            raise JournalError(
                f"the journal lock {self._path} could not be taken ({exc})"
            ) from exc
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _try_lock(record_path: Path, *, create: bool) -> Tuple[str, Optional[_LivenessLock]]:
    """Try to take the liveness lock of *record_path* without blocking.

    Returns ``(state, lock)``. An unopenable lock is reported as
    ``LOCK_UNOPENABLE`` and is **never** treated as free.

    With ``create=False`` nothing is written: a record with no lock file simply
    has no live owner. Recovery passes ``create=True`` so it can hold the lock
    even when the writer died before creating one.
    """

    lock_path = _lock_path(record_path)
    if not create:
        try:
            handle = open(lock_path, "r+", encoding="utf-8")
        except FileNotFoundError:
            return LOCK_FREE, None
        except OSError:
            return LOCK_UNOPENABLE, None
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                return LOCK_HELD, None
            return LOCK_UNOPENABLE, None
        handle.close()
        return LOCK_FREE, None

    lock = _LivenessLock(lock_path)
    try:
        acquired = lock.acquire(blocking=False)
    except JournalError:
        return LOCK_UNOPENABLE, None
    return (LOCK_FREE, lock) if acquired else (LOCK_HELD, None)


def _retire(record_path: Path) -> None:
    """Delete a resolved record, then drop its now-orphaned lock file.

    The record is removed first: if the lock file were removed first, a second
    recoverer could create a fresh lock and act on a record that still exists.
    """

    try:
        record_path.unlink()
    except FileNotFoundError:
        pass
    try:
        _lock_path(record_path).unlink()
    except OSError:
        # Leaving an empty lock file behind is harmless: it is never read as a
        # record, and a future record simply reuses it.
        pass


# ---------------------------------------------------------------------------
# The journal
# ---------------------------------------------------------------------------


class TransactionJournal:
    """One write-ahead journal for one multi-file mutation.

    The caller owns the ordering: :meth:`begin` writes the intent record,
    :meth:`record_write` / :meth:`record_rename` / :meth:`record_preimage`
    capture a pre-image *before* the mutation, :meth:`plan_after` records the
    digest a writer is about to install, :meth:`mark_applied` records that a
    step landed, :meth:`mark_committed` records that the transaction completed
    and was audit-logged, and :meth:`finish` retires or keeps the record.

    *anchors* are the absolute roots this transaction may touch. Every step
    path, every rename destination and the audit path must be inside one of
    them; anything else is refused here and again during recovery.
    """

    def __init__(
        self,
        directory: Any,
        *,
        kind: str,
        actor: str,
        anchors: Any,
        txn_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.directory = Path(directory)
        self.kind = _safe_token(kind, "a journal kind")
        self.actor = _require_str(actor, "a journal actor")
        self.anchors = _normalise_anchors(anchors)
        self.txn_id = _safe_token(txn_id or uuid.uuid4().hex, "a transaction id")
        self.detail: Dict[str, Any] = dict(detail or {})
        audit_path = self.detail.get("audit_path")
        if audit_path is not None:
            self.detail["audit_path"] = str(
                _contained(audit_path, self.anchors, what="the audit log path")
            )
        self.state = STATE_INTENT
        self.steps: List[JournalStep] = []
        self._lock = _LivenessLock(self.directory / f"{self.txn_id}{JOURNAL_LOCK_SUFFIX}")
        self._opened = False
        self._finished = False

    # -- lifecycle ---------------------------------------------------------

    @property
    def path(self) -> Path:
        return self.directory / f"{self.txn_id}{JOURNAL_SUFFIX}"

    @property
    def lock_path(self) -> Path:
        return self.directory / f"{self.txn_id}{JOURNAL_LOCK_SUFFIX}"

    def begin(self) -> "TransactionJournal":
        """Take the liveness lock and write the intent record.

        Nothing has been mutated yet, so a failure here leaves the transaction
        with no record and no side effect beyond the journal file itself.
        """

        if self._opened:
            raise JournalError("this journal was already begun")
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self._lock.acquire(blocking=True):
            raise JournalError(f"could not take the journal lock {self.lock_path}")
        self._opened = True
        try:
            self._persist()
        except BaseException:
            self._release()
            self._discard_record()
            raise
        return self

    def finish(self, state: str) -> None:
        """Move the record to *state* and release the liveness lock.

        ``committed`` and ``rolled_back`` retire the record;
        ``recovery_required`` keeps it so the transaction keeps blocking. The
        record is always removed before the lock file, and the lock is released
        last.
        """

        if state not in (
            STATE_COMMITTED,
            STATE_ROLLED_BACK,
            STATE_RECOVERY_REQUIRED,
        ):
            raise JournalError(f"not a terminal journal state: {state!r}")
        if not self._opened:
            raise JournalError("this journal was never begun")
        if self._finished:
            return
        self.state = state
        try:
            if state in _TERMINAL_STATES:
                self._discard_record()
                self._discard_lock_file()
            else:
                self._persist()
        finally:
            self._finished = True
            self._release()

    def close(self) -> None:
        """Release the liveness lock without changing the record."""

        self._release()

    # -- steps -------------------------------------------------------------

    def record_write(self, name: str, path: Any, *, lock_path: Any = None) -> JournalStep:
        """Capture the pre-image of *path* before it is rewritten."""

        target = _contained(path, self.anchors, what=f"journal step {name!r} path")
        data = _read_bytes(target)
        return self._append_write(name, target, data, lock_path=lock_path)

    def record_preimage(
        self,
        name: str,
        path: Any,
        data: Optional[bytes],
        *,
        planned_after_sha256: Optional[str] = None,
        lock_path: Any = None,
    ) -> JournalStep:
        """Capture an explicit pre-image for *path*.

        Used where the pre-image is read inside another lock and must be
        journalled from there rather than re-read here.

        ``planned_after_sha256`` is the digest of the bytes the mutation will
        install, recorded **before** it happens. That is what lets a crash
        immediately after the write be recovered deterministically.
        """

        target = _contained(path, self.anchors, what=f"journal step {name!r} path")
        step = self._append_write(name, target, data, lock_path=lock_path)
        if planned_after_sha256 is not None:
            step.after_sha256 = _optional_digest(
                planned_after_sha256, f"journal step {name!r} planned digest"
            )
            self._persist()
        return step

    def record_rename(self, name: str, src: Any, dest: Any) -> JournalStep:
        """Record the intent to move *src* to *dest*."""

        source = _contained(src, self.anchors, what=f"rename step {name!r} source")
        destination = _contained(
            dest, self.anchors, what=f"rename step {name!r} destination"
        )
        step = JournalStep(
            name=_safe_token(name, "a journal step name"),
            kind=STEP_RENAME,
            path=str(source),
            dest=str(destination),
        )
        self._append(step)
        return step

    def plan_after(
        self,
        name: str,
        after_sha256: Optional[str],
        *,
        after_exists: Optional[bool] = None,
    ) -> None:
        """Record the digest a step **will** produce, from inside its writer."""

        step = self._step(name)
        step.after_sha256 = _optional_digest(
            after_sha256, f"journal step {name!r} planned digest"
        )
        step.after_exists = _optional_bool(
            after_exists, f"journal step {name!r} planned existence"
        )
        self._persist()

    def mark_applied(
        self,
        name: str,
        after_sha256: Optional[str],
        *,
        after_exists: Optional[bool] = None,
    ) -> None:
        """Record that step *name* landed and what it left behind."""

        step = self._step(name)
        step.applied = True
        step.after_sha256 = _optional_digest(
            after_sha256, f"journal step {name!r} applied digest"
        )
        step.after_exists = _optional_bool(
            after_exists, f"journal step {name!r} applied existence"
        )
        self.state = STATE_APPLIED
        self._persist()

    def mark_committed(self) -> None:
        """Record that every step landed **and** the success audit was written.

        This is the point after which recovery must not roll the transaction
        back, and after which a failure to retire the record must never undo a
        completed transaction.
        """

        if not self._opened:
            raise JournalError("this journal was never begun")
        self.state = STATE_COMMITTED
        self._persist()

    def has_step(self, name: str) -> bool:
        return any(step.name == name for step in self.steps)

    def planned_after(self, name: str) -> Optional[str]:
        """Return the digest a step was about to install, or ``None``.

        A non-``None`` value means the step's writer reached the point of
        replacing the target, so the caller must treat that target as
        *possibly written* even if the writer's call later raised.
        """

        try:
            return self._step(name).after_sha256
        except JournalError:
            return None

    # -- internals ---------------------------------------------------------

    def _step(self, name: str) -> JournalStep:
        for step in self.steps:
            if step.name == name:
                return step
        raise JournalError(f"unknown journal step: {name!r}")

    def _append_write(
        self,
        name: str,
        target: Path,
        data: Optional[bytes],
        *,
        lock_path: Any = None,
    ) -> JournalStep:
        if data is not None and len(data) > MAX_PREIMAGE_BYTES:
            raise JournalError(
                f"{target} is larger than {MAX_PREIMAGE_BYTES} bytes, so it "
                "cannot be journalled with a usable pre-image. Nothing was "
                "changed."
            )
        resolved_lock: Optional[str] = None
        if lock_path is not None:
            resolved_lock = str(
                _contained(lock_path, self.anchors, what=f"journal step {name!r} lock")
            )
        step = JournalStep(
            name=_safe_token(name, "a journal step name"),
            kind=STEP_WRITE,
            path=str(target),
            before_exists=data is not None,
            before_sha256=sha256_bytes(data) if data is not None else None,
            before_b64=(
                base64.b64encode(data).decode("ascii") if data is not None else None
            ),
            before_mode=_file_mode(target) if data is not None else None,
            lock_path=resolved_lock,
        )
        self._append(step)
        return step

    def _append(self, step: JournalStep) -> None:
        if not self._opened:
            raise JournalError("this journal was never begun")
        if any(existing.name == step.name for existing in self.steps):
            raise JournalError(f"duplicate journal step: {step.name!r}")
        self.steps.append(step)
        self._persist()

    def _record(self) -> Dict[str, Any]:
        return {
            "schema_version": JOURNAL_SCHEMA_VERSION,
            "txn_id": self.txn_id,
            "kind": self.kind,
            "actor": self.actor,
            "created_at": _utc_now(),
            "state": self.state,
            "anchors": [str(anchor) for anchor in self.anchors],
            "detail": self.detail,
            "steps": [step.to_dict() for step in self.steps],
        }

    def _persist(self) -> None:
        atomic_write_json(self.path, self._record(), mode=0o600)

    def _discard_record(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def _discard_lock_file(self) -> None:
        try:
            self.lock_path.unlink()
        except OSError:
            pass

    def _release(self) -> None:
        self._lock.release()


# ---------------------------------------------------------------------------
# Reading journals without changing anything
# ---------------------------------------------------------------------------


def _record_paths(directory: Path) -> List[Path]:
    try:
        entries = sorted(directory.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [
        entry
        for entry in entries
        if entry.is_file() and entry.name.endswith(JOURNAL_SUFFIX)
    ]


def _record_paths_recursive(root: Path) -> List[Path]:
    """Every record under *root*, including the per-kind subdirectories."""

    found = list(_record_paths(root))
    try:
        subdirectories = sorted(entry for entry in root.iterdir() if entry.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return found
    for subdirectory in subdirectories:
        found.extend(_record_paths(subdirectory))
    return found


def _parse_record(path: Path) -> Dict[str, Any]:
    try:
        document = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise JournalError(f"{path} is not readable JSON ({exc})") from exc
    if not isinstance(document, dict):
        raise JournalError(f"{path} does not contain a JSON object")
    version = document.get("schema_version")
    if isinstance(version, bool) or version != JOURNAL_SCHEMA_VERSION:
        raise JournalError(
            f"{path} has schema_version {version!r}, expected {JOURNAL_SCHEMA_VERSION}"
        )
    _safe_token(document.get("txn_id"), "the record's transaction id")
    _safe_token(document.get("kind"), "the record's kind")
    _require_str(document.get("actor"), "the record's actor")
    state = document.get("state")
    if state not in _KNOWN_STATES:
        raise JournalError(f"{path} records an unknown state {state!r}")
    _anchors_from_record(document)
    detail = document.get("detail")
    if detail is not None and not isinstance(detail, dict):
        raise JournalError(f"{path} has a non-object detail section")
    steps = document.get("steps")
    if not isinstance(steps, list):
        raise JournalError(f"{path} has a non-array steps section")
    for raw in steps:
        JournalStep.from_dict(raw)
    return document


def pending_journals(directory: Any) -> List[PendingJournal]:
    """Describe every journal under *directory* without changing anything.

    *directory* may be a journal root (all kinds) or one kind directory. An
    unreadable record is reported with a problem and is never deleted, and an
    unopenable lock is reported as blocking rather than as inactive.
    """

    root = Path(directory)
    found: List[PendingJournal] = []
    for record_path in _record_paths_recursive(root):
        lock_state, _ = _try_lock(record_path, create=False)
        try:
            document = _parse_record(record_path)
        except JournalError as exc:
            found.append(
                PendingJournal(
                    path=record_path,
                    txn_id=None,
                    kind=None,
                    state=None,
                    actor=None,
                    lock_state=lock_state,
                    problem=str(exc),
                )
            )
            continue
        found.append(
            PendingJournal(
                path=record_path,
                txn_id=document.get("txn_id"),
                kind=document.get("kind"),
                state=document.get("state"),
                actor=document.get("actor"),
                lock_state=lock_state,
            )
        )
    return found


def refuse_pending_journals(directory: Any, *, what: str) -> None:
    """Raise :class:`JournalError` when *directory* holds any journal.

    The message names each journal's own kind and its own next step, so a
    journal of one kind never instructs an operator to redo another kind of
    operation.
    """

    pending = pending_journals(directory)
    if not pending:
        return
    described = "; ".join(
        f"{entry.describe()} — {entry.remedy()}" for entry in pending
    )
    raise JournalError(
        f"{what} is refused because an earlier multi-file mutation did not "
        f"finish: {described}. Nothing was started and nothing was written. "
        f"Journal directory: {Path(directory)}."
    )


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------


def _decode_preimage(step: JournalStep) -> Optional[bytes]:
    if step.before_b64 is None:
        return None
    try:
        return base64.b64decode(step.before_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise JournalError(
            f"journal step {step.name!r} has an undecodable pre-image ({exc})"
        ) from exc


def _target_lock(step: JournalStep, path: Path, anchors: Sequence[Path]) -> Path:
    if step.lock_path:
        return _contained(step.lock_path, anchors, what=f"step {step.name!r} lock")
    return path.with_name(path.name + ".lock")


def _undo_write(
    step: JournalStep,
    anchors: Sequence[Path],
    timeout: float,
    prior_states: Sequence[Tuple[Optional[str], bool]] = (),
) -> str:
    path = _contained(step.path, anchors, what=f"step {step.name!r} path")
    lock_path = _target_lock(step, path, anchors)

    # The digest is re-read and the restore is performed under a lock, so a
    # racing writer's bytes are never overwritten by a stale pre-image. What
    # that lock excludes depends on the step: when ``step.lock_path`` was
    # declared it is the normal writer's own lock and a cooperating writer
    # cannot slip between the check and the restore. When it was not, the
    # derived ``<path>.lock`` only serialises recoverers — identity history,
    # identity registry and QC status have no normal writer lock, so for those
    # targets a writer that does not take it can still land inside the window,
    # and the outcome is a reported conflict rather than an overwrite.
    with file_lock(lock_path, timeout_seconds=timeout):
        if path.is_symlink():
            raise JournalError(f"{path} became a symbolic link; it was left untouched")
        current = _read_bytes(path)
        current_exists = current is not None
        current_sha = sha256_bytes(current) if current is not None else None

        # A step has nothing to undo when the file is already at its own
        # pre-image **or** at the pre-image of an earlier step on the same
        # path: undoing in reverse order, an earlier state means this step's
        # effect is already gone. Without this, a full in-process rollback that
        # restored the earliest pre-image would make every later step on the
        # same path report a conflict that never happened.
        acceptable = {(step.before_sha256, step.before_exists)}
        acceptable.update(prior_states)
        if (current_sha, current_exists) in acceptable:
            return RESULT_ALREADY_CLEAN

        matches_after = (
            step.after_sha256 is not None and current_sha == step.after_sha256
        ) or (step.after_exists is False and not current_exists)
        if not matches_after:
            # Anything else belongs to another writer or was never observed:
            # the file is left exactly as it is.
            return RESULT_CONFLICT

        if not step.before_exists:
            # The mutation created the file; undoing it means removing it.
            if path.exists():
                if not path.is_file():
                    raise JournalError(
                        f"{path} is not a regular file; it was left untouched"
                    )
                path.unlink()
            return RESULT_RESTORED

        preimage = _decode_preimage(step)
        if preimage is None:
            raise JournalError(
                f"journal step {step.name!r} recorded no pre-image for {path}"
            )
        mode = step.before_mode if step.before_mode is not None else 0o600
        atomic_write_bytes(path, preimage, mode=mode)
        return RESULT_RESTORED


def _undo_rename(step: JournalStep, anchors: Sequence[Path]) -> str:
    src = _contained(step.path, anchors, what=f"step {step.name!r} source")
    dest = _contained(step.dest or "", anchors, what=f"step {step.name!r} destination")
    if src.is_symlink() or dest.is_symlink():
        raise JournalError(
            f"rename step {step.name!r} now involves a symbolic link; nothing "
            "was moved"
        )
    src_exists = src.exists()
    dest_exists = dest.exists()
    if src_exists and not dest_exists:
        return RESULT_ALREADY_CLEAN
    if dest_exists and not src_exists:
        # Re-checked immediately before the move; a rename cannot be made
        # conditional on a cooperating writer's lock because there is none.
        if src.exists():
            return RESULT_CONFLICT
        os.rename(dest, src)
        return RESULT_RESTORED
    # Both present or both absent: ambiguous, so nothing is moved.
    return RESULT_CONFLICT


def _audit_tail_problem(audit_path: Any) -> Optional[str]:
    """Report a truncated trailing audit line, read-only."""

    if not audit_path:
        return None
    path = Path(audit_path)
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        return f"audit log {path} could not be read ({exc})"
    if not data or data.endswith(b"\n"):
        return None
    return (
        f"audit log {path} ends with a partial line that is not newline "
        "terminated; it was left untouched"
    )


#: Fields carried from a journal record's ``detail`` into the recovery audit
#: record, so lineage survives the record's deletion.
PROVENANCE_FIELDS = ("project_id", "approval_id", "job_id", "subject", "session")


def _append_recovery_audit(
    detail: Dict[str, Any],
    record: Dict[str, Any],
    record_anchors: Sequence[Path],
    recoverer_anchors: Sequence[Path],
    recoverer_audit_path: Any,
    step_paths: Sequence[Path],
    timeout: float,
) -> Optional[str]:
    """Append one truthful recovery record to the transaction's audit log.

    The append happens under the audit log's own lock, and only while the
    journal liveness lock is still held, so two recoverers can never both
    append.

    The path must be the **recoverer's own** audit log, not merely a path inside
    the anchors: a hand-edited record must never be able to redirect the append
    at some other file — the configuration file, for instance. The path must
    also not be one of the record's own step targets. Otherwise nothing is
    appended and the omission is reported, never swallowed.

    Best effort: a failure is returned as a problem, never raised.
    """

    audit_path = detail.get("audit_path")
    event = detail.get("recovery_audit_event")
    if not audit_path or not event:
        return None
    try:
        path = _contained_in_both(
            audit_path, record_anchors, recoverer_anchors, what="the audit log path"
        )
    except JournalError as exc:
        return f"the recovery audit record was not written: {exc}"

    if recoverer_audit_path is None:
        return (
            "the recovery audit record was not written: this recoverer has no "
            "audit log of its own, so the record's audit path was not trusted"
        )
    try:
        expected = _contained(
            recoverer_audit_path, recoverer_anchors, what="the recoverer's audit log"
        )
    except JournalError as exc:
        return f"the recovery audit record was not written: {exc}"
    if path != expected:
        return (
            f"the recovery audit record was not written: the record names "
            f"{path}, which is not this recoverer's own audit log ({expected})"
        )
    if path in set(step_paths):
        return (
            f"the recovery audit record was not written: {path} is one of this "
            "transaction's own targets"
        )

    provenance = {
        field: detail[field] for field in PROVENANCE_FIELDS if detail.get(field) is not None
    }
    line = (
        json.dumps(
            {
                "event": event,
                "timestamp": _utc_now(),
                **provenance,
                **record,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path.with_suffix(".lock"), timeout_seconds=timeout):
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
    except (OSError, TimeoutError) as exc:
        return f"the recovery audit record could not be appended to {path} ({exc})"
    return None


def _dedupe_problems(problems: Sequence[str]) -> List[str]:
    """Return *problems* with repeats removed, preserving first-seen order.

    One recovery can legitimately reach the same conclusion twice — the audit
    path can be rejected both by the read-only tail check and by the append — and
    an operator must see one line per problem, not the same line twice.
    """

    seen: set = set()
    ordered: List[str] = []
    for problem in problems:
        if problem in seen:
            continue
        seen.add(problem)
        ordered.append(problem)
    return ordered


def _recover_one(
    record_path: Path,
    recoverer_anchors: Sequence[Path],
    recoverer_audit_path: Any,
    timeout: float,
) -> RecoveryOutcome:
    if not record_path.exists():
        # Another recoverer retired it between the listing and this lock.
        return RecoveryOutcome(
            path=record_path,
            txn_id=None,
            kind=None,
            state_before=None,
            action=ACTION_GONE,
        )
    try:
        document = _parse_record(record_path)
    except JournalError as exc:
        return RecoveryOutcome(
            path=record_path,
            txn_id=None,
            kind=None,
            state_before=None,
            action=ACTION_UNREADABLE,
            problems=[str(exc)],
        )

    txn_id = document.get("txn_id")
    kind = document.get("kind")
    state_before = document.get("state")
    outcome = RecoveryOutcome(
        path=record_path,
        txn_id=txn_id,
        kind=kind,
        state_before=state_before,
        action=ACTION_ROLLED_BACK,
    )

    try:
        record_anchors = _anchors_from_record(document)
    except JournalError as exc:
        outcome.action = ACTION_UNSAFE
        outcome.problems.append(str(exc))
        return outcome

    detail = document.get("detail") if isinstance(document.get("detail"), dict) else {}

    if state_before == STATE_COMMITTED:
        # The success audit was already written, so the transaction completed:
        # recovery retires the record and must not undo it.
        outcome.action = ACTION_COMMITTED
        _retire(record_path)
        return outcome

    try:
        steps = [JournalStep.from_dict(raw) for raw in document["steps"]]
    except JournalError as exc:
        outcome.action = ACTION_UNREADABLE
        outcome.problems.append(str(exc))
        return outcome

    # Every target is validated against **both** the record's anchors and this
    # recoverer's anchors, before anything is undone, so a hostile or
    # hand-edited record can never make recovery read, write, rename or delete
    # something outside either bound, and a single bad step cannot leave the
    # rest half-undone.
    try:
        for step in steps:
            _contained_in_both(
                step.path,
                record_anchors,
                recoverer_anchors,
                what=f"step {step.name!r} path",
            )
            if step.dest is not None:
                _contained_in_both(
                    step.dest,
                    record_anchors,
                    recoverer_anchors,
                    what=f"step {step.name!r} destination",
                )
            if step.lock_path is not None:
                _contained_in_both(
                    step.lock_path,
                    record_anchors,
                    recoverer_anchors,
                    what=f"step {step.name!r} lock",
                )
    except JournalError as exc:
        outcome.action = ACTION_UNSAFE
        outcome.problems.append(str(exc))
        return outcome

    # Undo in reverse recorded order. For each write step the pre-images of the
    # earlier steps on the same path are also acceptable end states, so a
    # complete in-process rollback never produces a false conflict here.
    prior_by_path: Dict[str, List[Tuple[Optional[str], bool]]] = {}
    prior_for_step: List[Sequence[Tuple[Optional[str], bool]]] = []
    for step in steps:
        prior_for_step.append(tuple(prior_by_path.get(step.path, ())))
        if step.kind == STEP_WRITE:
            prior_by_path.setdefault(step.path, []).append(
                (step.before_sha256, step.before_exists)
            )

    for index in range(len(steps) - 1, -1, -1):
        step = steps[index]
        try:
            if step.kind == STEP_WRITE:
                result = _undo_write(
                    step, record_anchors, timeout, prior_for_step[index]
                )
            else:
                result = _undo_rename(step, record_anchors)
        except BaseException as exc:  # noqa: BLE001 - reported, never hidden
            result = RESULT_ERROR
            outcome.problems.append(f"{step.name}: {exc!r}")
        outcome.step_results.append(
            {"name": step.name, "kind": step.kind, "result": result}
        )
        if result in (RESULT_CONFLICT, RESULT_ERROR):
            outcome.problems.append(
                f"{step.name} ({step.kind}) was left untouched: {result}"
            )

    try:
        audit_problem = _audit_tail_problem(
            _contained_in_both(
                detail.get("audit_path"),
                record_anchors,
                recoverer_anchors,
                what="the audit log",
            )
            if detail.get("audit_path")
            else None
        )
    except JournalError as exc:
        audit_problem = str(exc)
    if audit_problem is not None:
        outcome.problems.append(audit_problem)

    steps_resolved = all(
        entry["result"] in (RESULT_ALREADY_CLEAN, RESULT_RESTORED)
        for entry in outcome.step_results
    )

    if steps_resolved:
        outcome.action = ACTION_ROLLED_BACK
        append_problem = _append_recovery_audit(
            detail,
            {
                "txn_id": txn_id,
                "kind": kind,
                "actor": document.get("actor"),
                "action": "rolled_back",
                "recovered_at": _utc_now(),
                "steps": outcome.step_results,
            },
            record_anchors,
            recoverer_anchors,
            recoverer_audit_path,
            [Path(step.path) for step in steps],
            timeout,
        )
        if append_problem is not None:
            outcome.problems.append(append_problem)
        outcome.problems = _dedupe_problems(outcome.problems)
        _retire(record_path)
        return outcome

    outcome.action = ACTION_RECOVERY_REQUIRED
    try:
        document["state"] = STATE_RECOVERY_REQUIRED
        atomic_write_json(record_path, document, mode=0o600)
    except BaseException as exc:  # noqa: BLE001 - the record must stay on disk
        outcome.problems.append(f"the journal could not be updated: {exc!r}")
    outcome.problems = _dedupe_problems(outcome.problems)
    return outcome


def recover_journals(
    directory: Any,
    *,
    anchors: Any,
    audit_path: Any = None,
    timeout: float = DEFAULT_TARGET_LOCK_TIMEOUT,
) -> List[RecoveryOutcome]:
    """Recover every stale journal in *directory* (one kind directory).

    The liveness lock is taken with ``LOCK_EX | LOCK_NB`` and **held for the
    whole recovery of that record**, so a concurrent recoverer is refused, does
    not append a second recovery audit record and does not recreate a record
    the first one already retired. A lock that cannot be opened fails closed.

    *anchors* are the roots the caller is willing to act inside; a step whose
    target lies outside them is refused without touching anything.

    *audit_path* is this recoverer's **own** audit log. A record that names any
    other path — the configuration file, for instance — never gets a recovery
    audit record appended to it, and the omission is reported on the outcome.
    """

    root = Path(directory)
    recoverer_anchors = _normalise_anchors(anchors)
    outcomes: List[RecoveryOutcome] = []
    for record_path in _record_paths(root):
        lock_state, lock = _try_lock(record_path, create=True)
        if lock_state == LOCK_UNOPENABLE:
            outcomes.append(
                RecoveryOutcome(
                    path=record_path,
                    txn_id=None,
                    kind=None,
                    state_before=None,
                    action=ACTION_UNREADABLE,
                    problems=[
                        "its liveness lock could not be opened, so it was "
                        "treated as active and left untouched"
                    ],
                )
            )
            continue
        if lock_state == LOCK_HELD or lock is None:
            outcomes.append(
                RecoveryOutcome(
                    path=record_path,
                    txn_id=None,
                    kind=None,
                    state_before=None,
                    action=ACTION_ACTIVE,
                )
            )
            continue
        try:
            # Re-check the record **after** taking the liveness lock: another
            # recoverer may have retired it between the listing and the lock.
            # Taking the lock can itself have created a fresh lock file, so a
            # record that is gone must not leave that orphan behind.
            if not record_path.exists():
                outcomes.append(
                    RecoveryOutcome(
                        path=record_path,
                        txn_id=None,
                        kind=None,
                        state_before=None,
                        action=ACTION_GONE,
                    )
                )
                _discard_lock_file_safely(lock.path)
                continue
            outcome = _recover_one(
                record_path, recoverer_anchors, audit_path, timeout
            )
            if outcome.action == ACTION_GONE:
                _discard_lock_file_safely(lock.path)
            outcomes.append(outcome)
        finally:
            lock.release()
    return outcomes


def _discard_lock_file_safely(lock_path: Path) -> None:
    """Remove an orphaned liveness lock while this process still holds it.

    Called only when the record it guarded no longer exists, so there is
    nothing left to protect and leaving the file behind would accumulate
    orphans. Holding the lock is what makes the removal safe.
    """

    try:
        lock_path.unlink()
    except OSError:
        # Leaving an empty lock file behind is harmless: it is never read as a
        # record, and a future record simply reuses it.
        pass


def unresolved_outcomes(outcomes: Sequence[RecoveryOutcome]) -> List[RecoveryOutcome]:
    """Return the outcomes that still block."""

    return [outcome for outcome in outcomes if not outcome.resolved]
