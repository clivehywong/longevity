"""
Persistent XCP-D pipeline state for the NeuConn app.

Every mutation goes through :func:`update_pipeline_state`: it takes one bounded
advisory lock, re-reads the latest document from disk *inside* that lock,
applies the caller's mutation to a deep copy, and replaces the file with one
atomic write. A second writer therefore cannot silently lose the first one's
change, and a failed mutation leaves the previous file completely intact.

The lock is per state file and is never held while another lock (configuration,
audit, users) is taken, so no lock ordering can deadlock. Nothing here claims
crash atomicity across *different* files: a caller that has to update several
files must order its own writes and roll back explicitly.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
import json
import stat

from .config import current_umask
from .paths import (
    atomic_write_bytes,
    atomic_write_json,
    file_lock,
    json_payload_bytes,
    sha256_bytes,
)


STEP_ORDER = [
    "fmriprep",
    "fd_inspection",
    "fd_gate",
    "xcpd_fc",
    "xcpd_fc_gsr",
    "xcpd_ec",
    "post_xcpd_qc",
    "qc_gate",
    "subject_level",
    "group_level",
]

#: Suffix of the advisory lock file that guards the state document.
STATE_LOCK_SUFFIX = ".lock"

#: Default bounded wait for the state lock, in seconds.
DEFAULT_STATE_LOCK_TIMEOUT = 10.0


class PipelineStateConflictError(RuntimeError):
    """The state document changed after this writer read it; nothing was written."""


def _default_state() -> Dict[str, Any]:
    return {
        "steps": {
            step: {
                "status": "not_started",
                "updated_at": None,
                "summary": "",
            }
            for step in STEP_ORDER
        },
        "approvals": {
            "fd_gate": {"approved": False, "approved_at": None},
            "qc_gate": {"approved": False, "approved_at": None},
        },
        "thresholds": {},
        "runs": {},
        "log": [],
    }


def get_pipeline_state_path(config: Dict[str, Any]) -> Path:
    """Location of the pipeline state JSON."""
    bids_dir = Path(config.get("paths", {}).get("bids_dir", "/tmp"))
    state_dir = bids_dir.parent / ".neuconn"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "xcpd_pipeline_state.json"


def pipeline_state_lock_path(state_path: Path) -> Path:
    """Return the advisory lock file that guards *state_path*."""
    path = Path(state_path)
    return path.with_name(f"{path.name}{STATE_LOCK_SUFFIX}")


#: Sections that must be JSON objects.
_OBJECT_SECTIONS = ("approvals", "steps", "runs", "thresholds")

#: Sections that must be JSON arrays.
_LIST_SECTIONS = ("log",)

#: Sections whose entries are read with ``.get`` and must therefore be objects.
#: ``approvals`` is deliberately excluded: its entries are validated by the
#: approval module, which can report an actionable reapproval error.
_OBJECT_ENTRY_SECTIONS = ("steps", "runs")

#: The approval entries this module knows how to read defensively.
APPROVAL_KEYS = ("fd_gate", "qc_gate")


def json_type_name(value: Any) -> str:
    """Return the JSON type name of *value* for a bounded, readable message."""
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


def approval_entry(state: Any, approval_key: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """Return ``(entry, problem)`` for one approval entry of *state*.

    ``entry`` is always a mapping — an empty one when the key is absent or the
    stored value is not an object — so a caller can read it without calling
    ``.get`` on something that is not a mapping. ``problem`` is a short, bounded
    description of what is wrong with the stored value, or ``None`` when the
    entry is usable. An explicitly stored ``null`` counts as wrong-shaped, not
    as absent.

    This is a **read** helper. It never repairs the document, never writes, and
    never turns a malformed entry into an approval: the FD gate re-reads the
    state from disk and refuses in every malformed case, so a page can render a
    truthful warning instead of raising ``AttributeError``.
    """

    if not isinstance(state, dict):
        return {}, "the pipeline state is not a JSON object"
    approvals = state.get("approvals")
    if approvals is None:
        return {}, None
    if not isinstance(approvals, dict):
        return {}, (
            "the approvals section is a JSON "
            f"{json_type_name(approvals)}, not an object"
        )
    if approval_key not in approvals:
        return {}, None
    entry = approvals[approval_key]
    if not isinstance(entry, dict):
        return {}, (
            f"the {approval_key} approval entry is a JSON "
            f"{json_type_name(entry)}, not an object"
        )
    return entry, None


def approval_is_approved(state: Any, approval_key: str) -> bool:
    """Return whether *state* records an approval for *approval_key*.

    Fails closed and is deliberately strict: only the JSON literal ``true``
    counts as approved, so a hand-edited ``"yes"``, ``1``, ``[]`` or ``{}``
    can never turn an indicator green. This is a display helper; the FD
    execution gate keeps its own checks and is unaffected.
    """

    entry, problem = approval_entry(state, approval_key)
    if problem is not None:
        return False
    return entry.get("approved") is True


def approval_entry_warning(approval_key: str, problem: str) -> str:
    """Return the bounded, truthful warning for a malformed approval entry."""

    return (
        f"The stored {approval_key} approval cannot be read: {problem}. "
        "This page therefore shows the gate as not approved, and execution "
        "refuses to start until the pipeline state file is repaired and the "
        "gate is approved again."
    )


def _validate_saved_shape(state_path: Path, saved: Dict[str, Any]) -> None:
    """Reject a parseable document whose sections have the wrong shape.

    A list where an object belongs, or a null where a list belongs, would
    otherwise surface much later as an ``AttributeError`` from an unrelated
    caller. Failing here turns that into one actionable message.
    """

    for key in _OBJECT_SECTIONS:
        if key in saved and not isinstance(saved[key], dict):
            raise ValueError(
                f"{state_path} has a wrong-shaped {key!r} section "
                f"({type(saved[key]).__name__}); it must be a JSON object. "
                "Repair or remove the file."
            )
    for key in _LIST_SECTIONS:
        if key in saved and not isinstance(saved[key], list):
            raise ValueError(
                f"{state_path} has a wrong-shaped {key!r} section "
                f"({type(saved[key]).__name__}); it must be a JSON array. "
                "Repair or remove the file."
            )
    for key in _OBJECT_ENTRY_SECTIONS:
        section = saved.get(key)
        if isinstance(section, dict):
            for name, entry in section.items():
                if not isinstance(entry, dict):
                    raise ValueError(
                        f"{state_path} has a wrong-shaped {key + '.' + str(name)!r} "
                        f"entry ({type(entry).__name__}); it must be a JSON "
                        "object. Repair or remove the file."
                    )


def _parse_saved_state(state_path: Path, data: Optional[bytes]) -> Optional[Dict[str, Any]]:
    """Return the stored document parsed from *data*, or ``None`` when absent."""
    if data is None:
        return None
    saved = json.loads(data.decode("utf-8"))
    if not isinstance(saved, dict):
        raise ValueError(f"{state_path} must contain a JSON object")
    _validate_saved_shape(state_path, saved)
    return saved


def _read_saved_state(state_path: Path) -> Optional[Dict[str, Any]]:
    """Return the stored document, or ``None`` when the file does not exist."""
    if not state_path.exists():
        return None
    return _parse_saved_state(state_path, state_path.read_bytes())


def _state_from_disk(state_path: Path) -> Dict[str, Any]:
    """Hydrate the latest stored document with the defaults."""
    state = _default_state()
    saved = _read_saved_state(state_path)
    if saved is not None:
        state = _merge_dicts(state, saved)
    return state


def _state_file_mode(state_path: Path) -> int:
    """Keep an existing file's permissions; never widen a new one."""
    if state_path.exists():
        try:
            return stat.S_IMODE(state_path.stat().st_mode)
        except OSError:
            pass
    return 0o666 & ~current_umask()


def load_pipeline_state(config: Dict[str, Any]) -> Dict[str, Any]:
    """Load state from disk, hydrating missing defaults."""
    return _state_from_disk(get_pipeline_state_path(config))


def save_pipeline_state(
    config: Dict[str, Any],
    state: Dict[str, Any],
    *,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> Dict[str, Any]:
    """Persist *state* verbatim, atomically and under the state lock.

    This replaces the whole document: it does not merge with whatever is on
    disk. Prefer :func:`update_pipeline_state`, which re-reads the latest
    document inside the lock before applying a change.
    """
    state_path = get_pipeline_state_path(config)
    with file_lock(pipeline_state_lock_path(state_path), timeout_seconds=timeout):
        atomic_write_json(state_path, state, mode=_state_file_mode(state_path))
    return state


def update_pipeline_state(
    config: Dict[str, Any],
    mutate: Callable[[Dict[str, Any]], None],
    *,
    state: Optional[Dict[str, Any]] = None,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
    skip_if_unchanged: bool = False,
    capture: Optional[Dict[str, Any]] = None,
    before_write: Optional[Callable[[Optional[bytes], Path, bytes], None]] = None,
    after_write: Optional[Callable[[Path], None]] = None,
) -> Dict[str, Any]:
    """Apply *mutate* to the latest on-disk state and write it once.

    The document is re-read inside the lock, copied, mutated and written with a
    single atomic replacement, so a concurrent writer's change is preserved and
    a failed mutation writes nothing.

    ``state`` is only a fallback for a session that has no state file yet: when
    the file exists, the latest on-disk document always wins, because a caller
    may be holding a stale copy.

    ``skip_if_unchanged`` leaves the file alone when the mutation changed
    nothing, so a routine refresh does not rewrite a document another writer may
    be about to update.

    ``capture`` is filled **while the lock is still held**, which is the only
    way a caller can obtain a rollback snapshot that provably belongs to the
    document this call replaces: ``previous_bytes`` is what was on disk before
    the write, ``written`` becomes ``True`` the moment the replacement lands —
    **before** the digest read and **before** the ``after_write`` hook — and
    ``written_sha256`` is the digest of what this call left behind (``None``
    when nothing was written, or when the digest read itself failed). A caller
    that must know whether the write landed — even when a later step or a hook
    fails — reads ``written``.

    ``before_write`` and ``after_write`` are optional journal hooks. They are
    called **inside the lock**, so a caller that journals this mutation records
    a pre-image that provably belongs to the document this call replaces.
    ``after_write`` runs *after* ``capture`` has been marked, so a hook that
    raises can never make the caller believe nothing was written. Both default
    to ``None``, so every existing caller is unchanged.
    """
    state_path = get_pipeline_state_path(config)
    with file_lock(pipeline_state_lock_path(state_path), timeout_seconds=timeout):
        previous_bytes = state_path.read_bytes() if state_path.exists() else None
        saved = _parse_saved_state(state_path, previous_bytes)
        if saved is None and state is not None:
            base = deepcopy(state)
        else:
            base = _default_state()
            if saved is not None:
                base = _merge_dicts(base, saved)
        candidate = deepcopy(base)
        mutate(candidate)
        if capture is not None:
            capture["previous_bytes"] = previous_bytes
            capture["written"] = False
            capture["written_sha256"] = None
        if skip_if_unchanged and candidate == base:
            return base
        if before_write is not None:
            before_write(previous_bytes, state_path, json_payload_bytes(candidate))
        atomic_write_json(state_path, candidate, mode=_state_file_mode(state_path))
        if capture is not None:
            # Recorded the moment the replacement lands and **before** any
            # later step of this call runs, so a failing ``after_write`` hook
            # can never hide that the write landed. ``written_sha256`` is read
            # immediately afterwards; if that read fails the marker is still
            # ``True`` and the caller treats the write as landed-but-unverified.
            capture["written"] = True
            capture["written_sha256"] = sha256_bytes(state_path.read_bytes())
        if after_write is not None:
            after_write(state_path)
        return candidate


def restore_pipeline_state_bytes(
    config: Dict[str, Any],
    previous_bytes: Optional[bytes],
    expected_sha256: Optional[str],
    *,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> None:
    """Put *previous_bytes* back under the state lock.

    The read, the digest comparison and the replacement all happen inside one
    bounded lock, so a third-party writer cannot slip between them. When the
    file no longer holds *expected_sha256* it belongs to a later writer and is
    left untouched.
    """
    state_path = get_pipeline_state_path(config)
    with file_lock(pipeline_state_lock_path(state_path), timeout_seconds=timeout):
        current = state_path.read_bytes() if state_path.exists() else None
        current_sha = sha256_bytes(current) if current is not None else None
        if current_sha != expected_sha256:
            raise PipelineStateConflictError(
                f"{state_path} changed again after this writer wrote it; it was "
                "left untouched."
            )
        if previous_bytes is None:
            if state_path.exists():
                state_path.unlink()
            return
        atomic_write_bytes(state_path, previous_bytes, mode=_state_file_mode(state_path))


def build_log_entry(message: str, level: str = "info", **extra: Any) -> Dict[str, Any]:
    """Return one structured log entry (timestamp, level, message, extras)."""
    entry: Dict[str, Any] = {
        "timestamp": datetime.now().isoformat(),
        "level": level,
        "message": message,
    }
    entry.update(extra)
    return entry


def _apply_log_entry(candidate: Dict[str, Any], entry: Dict[str, Any]) -> None:
    candidate.setdefault("log", []).append(deepcopy(entry))


def _apply_step_status(
    candidate: Dict[str, Any], step: str, status: str, summary: str = ""
) -> None:
    steps = candidate.setdefault("steps", {})
    entry = steps.setdefault(step, {})
    entry.update(
        {
            "status": status,
            "summary": summary,
            "updated_at": datetime.now().isoformat(),
        }
    )


def _apply_approval(
    candidate: Dict[str, Any],
    approval_key: str,
    approved: bool,
    payload: Optional[Dict[str, Any]] = None,
    record: Optional[Dict[str, Any]] = None,
) -> None:
    approvals = candidate.setdefault("approvals", {})
    entry = approvals.get(approval_key)
    if not isinstance(entry, dict):
        # A malformed (non-object) entry carries no approval semantics at all,
        # so an explicit re-approval replaces it instead of failing mid-mutation
        # with a TypeError. Nothing here can turn a malformed entry into an
        # approval: the entry is replaced by a fresh, unapproved one first.
        entry = {}
        approvals[approval_key] = entry
    entry["approved"] = bool(approved)
    entry["approved_at"] = datetime.now().isoformat() if approved else None
    if payload:
        entry["payload"] = deepcopy(payload)
    if record:
        # Additive fields only: the stored approval keeps its legacy keys and
        # gains the reviewed lineage (schema version, actor, payload, hashes).
        entry.update(deepcopy(record))


def append_pipeline_log(
    config: Dict[str, Any],
    message: str,
    level: str = "info",
    state: Optional[Dict[str, Any]] = None,
    *,
    extra: Optional[Dict[str, Any]] = None,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> Dict[str, Any]:
    """Append a timestamped log event."""
    entry = build_log_entry(message, level=level, **(extra or {}))
    return update_pipeline_state(
        config,
        lambda candidate: _apply_log_entry(candidate, entry),
        state=state,
        timeout=timeout,
    )


def set_step_status(
    config: Dict[str, Any],
    step: str,
    status: str,
    summary: str = "",
    state: Optional[Dict[str, Any]] = None,
    *,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> Dict[str, Any]:
    """Update a pipeline step status."""
    return update_pipeline_state(
        config,
        lambda candidate: _apply_step_status(candidate, step, status, summary),
        state=state,
        timeout=timeout,
    )


def set_approval(
    config: Dict[str, Any],
    approval_key: str,
    approved: bool,
    payload: Optional[Dict[str, Any]] = None,
    state: Optional[Dict[str, Any]] = None,
    *,
    record: Optional[Dict[str, Any]] = None,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> Dict[str, Any]:
    """Persist an approval gate decision."""
    return update_pipeline_state(
        config,
        lambda candidate: _apply_approval(
            candidate, approval_key, approved, payload=payload, record=record
        ),
        state=state,
        timeout=timeout,
    )


def set_run_info(
    config: Dict[str, Any],
    run_name: str,
    run_info: Dict[str, Any],
    state: Optional[Dict[str, Any]] = None,
    *,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
) -> Dict[str, Any]:
    """Store metadata for a named run."""
    return update_pipeline_state(
        config,
        lambda candidate: candidate.setdefault("runs", {}).__setitem__(
            run_name, deepcopy(run_info)
        ),
        state=state,
        timeout=timeout,
    )


def commit_gate_approval(
    config: Dict[str, Any],
    *,
    approval_key: str,
    record: Dict[str, Any],
    step: str,
    step_status: str,
    step_summary: str,
    log_entry: Dict[str, Any],
    state: Optional[Dict[str, Any]] = None,
    timeout: float = DEFAULT_STATE_LOCK_TIMEOUT,
    capture: Optional[Dict[str, Any]] = None,
    before_write: Optional[Callable[[Optional[bytes], Path, bytes], None]] = None,
    after_write: Optional[Callable[[Path], None]] = None,
) -> Dict[str, Any]:
    """Write one approval, its step status and its log entry in a single commit.

    The three parts are applied to one copy of the latest on-disk document and
    written with one atomic replacement, so an approval can never be recorded
    without its step status or its log entry.

    ``capture`` receives the pre-write bytes and the post-write digest while the
    state lock is still held, so a caller can roll this exact commit back later
    without racing a third-party writer. ``before_write`` / ``after_write`` are
    the optional journal hooks described on :func:`update_pipeline_state`.
    """

    def mutate(candidate: Dict[str, Any]) -> None:
        _apply_approval(candidate, approval_key, True, record=record)
        _apply_step_status(candidate, step, step_status, step_summary)
        _apply_log_entry(candidate, log_entry)

    return update_pipeline_state(
        config,
        mutate,
        state=state,
        timeout=timeout,
        capture=capture,
        before_write=before_write,
        after_write=after_write,
    )


def _merge_dicts(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = deepcopy(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged
