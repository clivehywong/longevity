"""A precise local ledger of the remote side effects made *before* ``sbatch``.

Why this exists
---------------
An XCP-D HPC submission performs several **remote** mutations before it submits
a job:

1. ``mkdir -p <remote_base>/logs``;
2. the upload of the sublist file;
3. the upload of the SLURM script;
4. the removal of a stale ``dataset_description.json`` from the XCP-D output
   directory (XCP-D embeds a configuration hash there and refuses to run when
   the hash from a previous submission no longer matches).

Those effects are not journalled by the FD-gate approval transaction: they
belong to the run-submission transaction.  Before this module a crash -- or a
gate refusal -- between those effects and ``sbatch`` left remote files that
nothing on disk described, and the next submission could not tell whether the
previous one had reached ``sbatch``.

What this is, and what it is not
--------------------------------
This is a **ledger**, not a transaction.

* It records, locally and precisely, which remote effects were attempted, which
  of them are known to have landed, whether each one created new remote content
  or replaced content that already existed, and what became of each one.
* It makes an interrupted or refused submission **detectable**: an unresolved
  ledger makes the next submission refuse instead of silently piling another
  submission on top of an unexplained remote state.
* It reverts only what this process **created** and can prove it created, and
  only when the undo command itself reports success.
* It makes **no** global atomicity claim, does **not** make several remote
  mutations atomic, does **not** close the check-to-launch race and does **not**
  revoke a job that SLURM has already accepted.

Per-effect outcomes
-------------------
Every recorded effect carries an explicit ``outcome``:

``created``
    the effect created remote content this submission owns and that content is
    still in place;
``reverted``
    the effect created remote content this submission owned and the undo
    command reported success;
``replaced``
    the effect replaced **pre-existing** remote content at a fixed name.  It is
    **not** restored -- the previous content is gone -- and that is the
    user-approved policy for the fixed-name script and sublist uploads, so it
    does **not** block the next submission on its own;
``removed``
    the stale ``dataset_description.json`` was removed.  It cannot be restored;
    this **does** block the next submission;
``no_op``
    the command was attempted and landed, but nothing existed to change (the
    stale ``dataset_description.json`` was already absent).  Nothing to
    reconcile;
``attempted_unknown``
    the effect was **in flight** when the process died or raised, before its
    landing could be confirmed.  Nothing is reverted and nothing is claimed;
    this **does** block the next submission.  Only the effect that was in
    flight at the failure carries this outcome: effects that landed earlier are
    `created` / `replaced` / `removed` / `no_op`.
``probe_unknown``
    whether the remote path already existed could not be determined, so no undo
    was authorised.  This **does** block the next submission;
``not_reverted``
    the undo command ran but reported a non-zero exit status or an error.  The
    remote path may still be in place; this **does** block the next submission;
``not_attempted``
    the effect was recorded but the failure happened before it was attempted.
    Nothing to reconcile.

Ledger outcomes
---------------
``submitted``
    ``sbatch`` accepted a job and the job id was parsed.
``clean``
    no job was submitted, every effect this process created was reverted, and
    no pre-existing remote content was replaced or removed.
``replaced``
    no job was submitted, every effect this process created was reverted, and
    the only unreverted effects are fixed-name replacements.  The remote tree is
    **not** as it was; the ledger says so and does not block.
``residual``
    at least one effect blocks the next submission.  The ledger stays
    unresolved until an operator reconciles it and deletes the file.

Nothing here talks to a cluster: the ledger is a local JSON document inside the
run's own artifact directory.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime
from os import scandir
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

__all__ = [
    "LEDGER_NAME",
    "LOCK_SUFFIX",
    "OUTCOME_SUBMITTED",
    "OUTCOME_CLEAN",
    "OUTCOME_REPLACED",
    "OUTCOME_RESIDUAL",
    "OUTCOME_UNREADABLE",
    "EFFECT_CREATED",
    "EFFECT_REVERTED",
    "EFFECT_REPLACED",
    "EFFECT_REMOVED",
    "EFFECT_NO_OP",
    "EFFECT_ATTEMPTED_UNKNOWN",
    "EFFECT_PROBE_UNKNOWN",
    "EFFECT_NOT_REVERTED",
    "EFFECT_NOT_ATTEMPTED",
    "BLOCKING_EFFECT_OUTCOMES",
    "RESOLVED_LEDGER_OUTCOMES",
    "PreSbatchLedgerError",
    "SubmissionLockError",
    "ledger_path",
    "read_ledger",
    "pending_ledger",
    "pending_ledgers",
    "refuse_pending_ledger",
    "refuse_pending_ledgers",
    "begin_ledger",
    "record_effect",
    "mark_effect",
    "mark_sbatch_attempted",
    "write_ledger",
    "resolve_ledger",
    "submission_lock",
]

#: Name of the ledger inside a run's artifact directory.
LEDGER_NAME = "pre_sbatch_remote.json"

#: Suffix of the per-pipeline non-blocking submission lock.
LOCK_SUFFIX = ".submission.lock"

#: The submission reached ``sbatch`` and the job id was parsed.
OUTCOME_SUBMITTED = "submitted"

#: No job was submitted, every created effect was reverted, and no pre-existing
#: remote content was replaced or removed.
OUTCOME_CLEAN = "clean"

#: No job was submitted, every created effect was reverted, and the only
#: unreverted effects are fixed-name replacements (user-approved).
OUTCOME_REPLACED = "replaced"

#: At least one blocking effect remains.  The ledger stays unresolved.
OUTCOME_RESIDUAL = "residual"

#: A ledger file exists but cannot be read as a JSON object.  Blocking.
OUTCOME_UNREADABLE = "unreadable"

EFFECT_CREATED = "created"
EFFECT_REVERTED = "reverted"
EFFECT_REPLACED = "replaced"
EFFECT_REMOVED = "removed"
EFFECT_NO_OP = "no_op"
EFFECT_ATTEMPTED_UNKNOWN = "attempted_unknown"
EFFECT_PROBE_UNKNOWN = "probe_unknown"
EFFECT_NOT_REVERTED = "not_reverted"
EFFECT_NOT_ATTEMPTED = "not_attempted"

#: Per-effect outcomes that keep the next submission blocked.
BLOCKING_EFFECT_OUTCOMES = frozenset(
    {
        EFFECT_REMOVED,
        EFFECT_ATTEMPTED_UNKNOWN,
        EFFECT_PROBE_UNKNOWN,
        EFFECT_NOT_REVERTED,
    }
)

#: Ledger outcomes that do **not** block the next submission.
RESOLVED_LEDGER_OUTCOMES = frozenset(
    {OUTCOME_SUBMITTED, OUTCOME_CLEAN, OUTCOME_REPLACED}
)


class PreSbatchLedgerError(RuntimeError):
    """The ledger could not be read, written or scanned."""


class SubmissionLockError(RuntimeError):
    """Another submission for the same pipeline holds the liveness lock."""


def ledger_path(run_dir: Any) -> Path:
    return Path(str(run_dir)).expanduser() / LEDGER_NAME


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8"
    )
    os.replace(tmp, path)


def read_ledger(run_dir: Any) -> Optional[Dict[str, Any]]:
    """The parsed ledger object, or ``None``.

    A missing file, an unreadable file, unparsable JSON and a non-object
    payload all return ``None``.  A non-object payload is never coerced: a
    ledger that cannot be read as an object describes nothing.  Callers that
    must **not** treat an unreadable ledger as clean use :func:`pending_ledgers`,
    which reports it explicitly.
    """
    path = ledger_path(run_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _is_pending(payload: Dict[str, Any]) -> bool:
    return payload.get("outcome") not in RESOLVED_LEDGER_OUTCOMES


def pending_ledger(run_dir: Any) -> Optional[Dict[str, Any]]:
    """The ledger when it is unresolved, else ``None``.

    A ledger that is missing, unreadable or already resolved (``submitted`` /
    ``clean`` / ``replaced``) is not pending.  A ledger whose outcome is
    ``residual`` -- or that has no outcome at all, which is what a crash between
    two remote effects leaves -- **is** pending.

    An **unreadable** ledger file is reported as pending with the synthetic
    outcome ``unreadable``: a file that cannot be parsed is never read as
    "clean".
    """
    path = ledger_path(run_dir)
    if not path.exists():
        return None
    payload = read_ledger(run_dir)
    if payload is None:
        return {
            "outcome": OUTCOME_UNREADABLE,
            "unreadable": True,
            "ledger_file": str(path),
            "effects": [],
            "pipeline": None,
        }
    if not _is_pending(payload):
        return None
    entry = dict(payload)
    entry["ledger_file"] = str(path)
    return entry


def _sbatch_warning(ledger: Dict[str, Any]) -> str:
    """The warning a pending refusal must carry when a job may exist."""
    if not ledger.get("sbatch_attempted"):
        return ""
    job_id = ledger.get("job_id")
    return (
        "\nWARNING: this submission reached `sbatch`. A job MAY exist on the "
        "cluster"
        + (f" (recorded job id {job_id})" if job_id else " (job id unknown)")
        + ", and whether SLURM accepted it is not established by this ledger. "
        "Check `squeue` / `sacct` for this pipeline before deleting this ledger "
        "file or re-submitting; deleting the ledger does NOT cancel a job."
    )


def _residual_notes(ledger: Dict[str, Any]) -> str:
    residual = ledger.get("residual") or []
    if not residual:
        return ""
    return "\nRecorded residual notes:\n" + "\n".join(f"  - {item}" for item in residual)


def _describe_unreverted(ledger: Dict[str, Any]) -> str:
    """Every effect that landed or was attempted and was **not** reverted.

    This is deliberately broader than the blocking set, and deliberately not
    limited to `attempted_unknown`: an effect that landed and was left in place
    is state the next submission must be told about, whether it is `created`,
    `replaced`, `removed`, `no_op`, `probe_unknown` or `not_reverted`.

    Only `reverted` (undone, exit status 0) and an effect that was never
    attempted are omitted.  `attempted` -- not the placeholder `outcome`
    written before the command ran -- decides whether an effect is listed.

    The wording distinguishes *when* an effect became unknown, not *whether* it
    is listed: effects that landed before the failure are `created` /
    `replaced`, and only the one that was in flight at the failure is
    `attempted_unknown`.  Both are listed here.
    """
    if ledger.get("unreadable"):
        return (
            "  - the ledger file itself could not be read as a JSON object; its "
            "recorded remote effects are unknown"
        )
    effects = ledger.get("effects") or []
    lines: List[str] = []
    for effect in effects:
        if not isinstance(effect, dict):
            continue
        if not effect.get("attempted"):
            # never attempted: nothing happened and nothing is claimed
            continue
        outcome = effect.get("outcome")
        if outcome == EFFECT_REVERTED:
            continue
        detail = effect.get("outcome_note") or effect.get("note") or effect.get("command")
        lines.append(f"  - {effect.get('name')} [{outcome}]: {detail}")
    if not lines:
        return "  - (every attempted effect was reverted or never attempted)"
    return "\n".join(lines)


def _blocking_effects(ledger: Dict[str, Any]) -> List[Dict[str, Any]]:
    effects = ledger.get("effects") or []
    return [
        effect
        for effect in effects
        if isinstance(effect, dict) and effect.get("outcome") in BLOCKING_EFFECT_OUTCOMES
    ]


def refuse_pending_ledger(run_dir: Any, *, what: str) -> None:
    """Refuse to start ``what`` while an unresolved ledger exists."""
    ledger = pending_ledger(run_dir)
    if ledger is None:
        return
    raise PreSbatchLedgerError(
        f"{what} was refused: a previous submission for this pipeline left "
        f"unresolved remote side effects (ledger {ledger.get('ledger_file')}, "
        f"outcome {ledger.get('outcome')!r}). No job was submitted by this "
        "call and nothing was changed.\n"
        f"Remote effects that still need reconciliation:\n"
        f"{_describe_unreverted(ledger)}"
        f"{_residual_notes(ledger)}"
        f"{_sbatch_warning(ledger)}\n"
        "Reconcile them on the cluster, then delete that ledger file to allow "
        "the next submission."
    )


def _scan_ledger_files(base: Path) -> List[Path]:
    """Every ledger file below ``base``, using explicit ``os.scandir``.

    ``os.scandir`` is imported at module level so a test can replace it
    deterministically; no ``chmod``-based permission test is relied upon,
    because a process running as root would not observe one.

    ``OSError`` is **not** caught here: a directory that cannot be opened, or
    an entry whose type cannot be determined, must propagate to the caller
    rather than make the tree look clean.
    """
    found: List[Path] = []
    stack: List[Path] = [base]
    while stack:
        current = stack.pop()
        with scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.name == LEDGER_NAME:
                    found.append(path)
    return sorted(found)


def pending_ledgers(root: Any) -> List[Dict[str, Any]]:
    """Every unresolved ledger below ``root`` -- **fail closed**.

    Each entry is the ledger payload with an extra ``ledger_file`` key.  The
    scan never returns "clean" on the strength of a failure:

    * a root that does not exist is a provably empty tree, so ``[]`` is correct
      and is returned;
    * a root that is not a directory, that cannot be opened (permission denied,
      I/O error, a vanished mount) or whose entries cannot be typed **raises**
      :class:`PreSbatchLedgerError` -- it is never reported as clean;
    * a ledger file that cannot be read as a JSON object, or that is a symlink,
      is returned as a **pending** entry with the synthetic outcome
      ``unreadable``;
    * a ledger whose outcome is not one of :data:`RESOLVED_LEDGER_OUTCOMES` is
      pending.

    A caller that ignores the exception would be ignoring a scan it could not
    perform; the exception is the point.
    """
    base = Path(str(root)).expanduser()
    try:
        candidates = _scan_ledger_files(base)
    except FileNotFoundError:
        # Only the root itself can be provably absent.  A directory that
        # vanished mid-walk is not a clean tree.
        if base.exists():
            raise PreSbatchLedgerError(
                f"a directory below {base} disappeared while scanning for "
                "pre-sbatch ledgers. The scan is refused rather than reported "
                "as clean."
            )
        return []
    except NotADirectoryError as exc:
        raise PreSbatchLedgerError(
            f"cannot scan for pre-sbatch ledgers: {base} is not a directory "
            f"({exc}). The scan is refused rather than reported as clean."
        ) from exc
    except OSError as exc:
        raise PreSbatchLedgerError(
            f"cannot list {base} for pre-sbatch ledgers: {exc}. The scan is "
            "refused rather than reported as clean."
        ) from exc

    found: List[Dict[str, Any]] = []
    for path in candidates:
        try:
            if path.is_symlink():
                raise OSError("the ledger path is a symlink")
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            found.append(
                {
                    "outcome": OUTCOME_UNREADABLE,
                    "unreadable": True,
                    "ledger_file": str(path),
                    "effects": [],
                    "pipeline": None,
                }
            )
            continue
        if not _is_pending(payload):
            continue
        entry = dict(payload)
        entry["ledger_file"] = str(path)
        found.append(entry)
    return found


def refuse_pending_ledgers(root: Any, *, what: str) -> None:
    """Refuse to start ``what`` while any unresolved ledger exists below ``root``.

    Raises :class:`PreSbatchLedgerError` both for an unresolved ledger and for a
    scan that could not be performed.
    """
    found = pending_ledgers(root)
    if not found:
        return
    blocks: List[str] = []
    warnings: List[str] = []
    for ledger in found:
        blocks.append(
            f"ledger {ledger['ledger_file']} (pipeline "
            f"{ledger.get('pipeline')!r}, outcome {ledger.get('outcome')!r}):\n"
            f"{_describe_unreverted(ledger)}"
            f"{_residual_notes(ledger)}"
        )
        warning = _sbatch_warning(ledger)
        if warning:
            warnings.append(f"{ledger['ledger_file']}:{warning}")
    raise PreSbatchLedgerError(
        f"{what} was refused: {len(found)} previous submission(s) for this "
        "pipeline left unresolved remote side effects. No job was submitted "
        "by this call and nothing was changed.\n"
        + "\n".join(blocks)
        + ("\n" + "\n".join(warnings) if warnings else "")
        + "\nReconcile them on the cluster, then delete those ledger files to "
        "allow the next submission."
    )


@contextmanager
def submission_lock(root: Any, *, pipeline: str) -> Iterator[Path]:
    """A per-pipeline **non-blocking** liveness lock for one submission.

    The lock is held across the pending-ledger scan **and** the whole
    pre-sbatch remote sequence, so two concurrent submissions for the same
    pipeline cannot both pass the scan and then clobber each other's remote
    files.  It is deliberately non-blocking: a second submission is refused
    immediately with an actionable message instead of queueing behind a run
    that may be waiting on a cluster.

    The lock is advisory (``flock`` on a file in the pipeline's run root) and
    says nothing about remote state.  Reconciliation and the recorded outcome
    are unaffected: the lock only serialises the local decision.
    """
    base = Path(str(root)).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    path = base / f".xcpd_{pipeline}{LOCK_SUFFIX}"
    handle = open(path, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise SubmissionLockError(
                f"another XCP-D submission for pipeline {pipeline!r} is already "
                f"in flight (lock {path}). Nothing was submitted and nothing was "
                "changed. Wait for that submission to finish, or reconcile it "
                "if it was interrupted."
            ) from exc
        try:
            yield path
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:  # pragma: no cover - defensive
                pass
    finally:
        handle.close()


def begin_ledger(
    run_dir: Any,
    *,
    pipeline_name: str,
    remote_base: str,
) -> Dict[str, Any]:
    """Write a fresh, unresolved ledger before the first remote effect."""
    ledger: Dict[str, Any] = {
        "ledger_version": "xcpd-pre-sbatch/2",
        "pipeline": str(pipeline_name),
        "remote_base": str(remote_base),
        "started_at": datetime.now().isoformat(),
        "outcome": None,
        "job_id": None,
        "sbatch_attempted": False,
        "effects": [],
        "residual": [],
    }
    write_ledger(run_dir, ledger)
    return ledger


def write_ledger(run_dir: Any, ledger: Dict[str, Any]) -> None:
    try:
        _atomic_write_json(ledger_path(run_dir), ledger)
    except OSError as exc:  # pragma: no cover - defensive
        raise PreSbatchLedgerError(
            f"cannot write the pre-sbatch ledger {ledger_path(run_dir)}: {exc}"
        ) from exc


def record_effect(
    run_dir: Any,
    ledger: Dict[str, Any],
    *,
    name: str,
    command: Optional[str],
    target: str,
    existed_before: Optional[bool],
    note: Optional[str] = None,
    undo: Optional[str] = None,
) -> Dict[str, Any]:
    """Append one remote effect and persist the ledger immediately.

    The entry starts as ``not_attempted`` / not applied.  :func:`mark_effect` is
    called immediately before the remote command (``attempted=True``) and again
    after it returns (``applied=True``), so a crash in between is recorded as
    *attempted, landing unknown* rather than as "nothing happened".

    The ledger is written **before** the next remote effect is attempted, so a
    crash always leaves a record that includes the effect in flight.
    """
    entry: Dict[str, Any] = {
        "name": str(name),
        "command": command,
        "target": str(target),
        "existed_before": existed_before,
        "attempted": False,
        "applied": False,
        "outcome": EFFECT_NOT_ATTEMPTED,
        "outcome_note": None,
        "note": note,
        "undo": undo,
    }
    effects: List[Dict[str, Any]] = ledger.setdefault("effects", [])
    effects.append(entry)
    write_ledger(run_dir, ledger)
    return entry


def mark_effect(
    run_dir: Any,
    ledger: Dict[str, Any],
    name: str,
    *,
    attempted: Optional[bool] = None,
    applied: Optional[bool] = None,
    outcome: Optional[str] = None,
    outcome_note: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Update the most recent effect called ``name`` and persist immediately."""
    entry: Optional[Dict[str, Any]] = None
    for candidate in reversed(ledger.get("effects") or []):
        if candidate.get("name") == name:
            entry = candidate
            break
    if entry is None:
        return None
    if attempted is not None:
        entry["attempted"] = bool(attempted)
    if applied is not None:
        entry["applied"] = bool(applied)
    if outcome is not None:
        entry["outcome"] = str(outcome)
    if outcome_note is not None:
        entry["outcome_note"] = str(outcome_note)
    write_ledger(run_dir, ledger)
    return entry


def mark_sbatch_attempted(run_dir: Any, ledger: Dict[str, Any]) -> None:
    """Persist that ``sbatch`` is about to be called.

    Written **immediately before** the ``conn.execute(sbatch ...)`` call, so a
    hard kill inside that call still leaves a record that says the submission
    reached ``sbatch`` and that a job may therefore exist.
    """
    ledger["sbatch_attempted"] = True
    write_ledger(run_dir, ledger)


def resolve_ledger(
    run_dir: Any,
    ledger: Dict[str, Any],
    *,
    outcome: str,
    job_id: Optional[str] = None,
    residual: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Record the terminal outcome of the pre-sbatch sequence."""
    if outcome not in (
        OUTCOME_SUBMITTED,
        OUTCOME_CLEAN,
        OUTCOME_REPLACED,
        OUTCOME_RESIDUAL,
    ):
        raise PreSbatchLedgerError(f"unknown ledger outcome {outcome!r}")
    ledger["outcome"] = outcome
    ledger["job_id"] = job_id
    ledger["residual"] = list(residual or [])
    ledger["finished_at"] = datetime.now().isoformat()
    write_ledger(run_dir, ledger)
    return ledger
