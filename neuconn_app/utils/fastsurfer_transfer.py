"""FastSurfer download verification and staging cleanup.

Stage 2a of the HPC-WORKFLOW lane.  **No transport of its own**: the module
imports no ``paramiko``, no ``subprocess`` and no ``socket`` at import time.
The real :class:`neuconn_app.utils.hpc.HPCConnection` has **no rsync method**,
so a download requires an injected ``download_runner(local_dest, remote_root,
relative_names)``; :func:`make_rsync_download_runner` builds one that shells
out to ``rsync`` with a **list argv** (never ``shell=True``) and imports
``subprocess`` inside the factory only.

Public surface
--------------
Both entry points take at most three arguments -- the connection, an optional
runner and a request object:

* :func:`download_and_verify` ``(connection, request, runner=None)``
* :func:`cleanup_staging` ``(connection, request)``

Trust model
-----------
* declared file names are relative POSIX names only -- absolute paths, ``..``,
  backslashes and symlinked **local** components are refused (distinct from an
  approved internal remote link);
* before anything is hashed, **every** declared file must canonicalise
  (``realpath``) to a **regular file strictly inside the canonical remote root**:
  a valid internal symlink -- FastSurfer 2.6.1 writes ``stats/aseg+DKT.stats``
  as a relative symlink to ``aseg+DKT.VINN.stats`` inside the subject root -- is
  accepted and its canonical target is what gets hashed, while a symlink or a
  symlinked directory component that escapes the canonical root, a broken link,
  a missing file and any other non-regular file are refused outright;
* the adapter computes the **remote** SHA-256 of every file inside the remote
  stage output root and parses ``64hex  filename`` lines; caller-supplied
  hashes are never trusted;
* every downloaded file is hashed locally and compared with the **remote** map;
  the rsync runner materialises an approved internal symlink with
  ``--copy-links``, so a downloaded alias is a regular file and a local symlink
  is never accepted;
* ``remote-sha256.json`` is written next to the downloads (never inside the
  document being hashed) and ``DOWNLOAD_VERIFIED.json`` records the SHA-256 of
  that remote manifest, the remote map, the local map and a timestamp;
* cleanup refuses if the remote map is missing or corrupt, if it no longer
  matches the marker, if any local file changed after the marker was written,
  or if the session still has an active / non-terminal state record.

What cleanup may remove
-----------------------
:func:`cleanup_staging` removes **only** one of two exact shapes:

* ``<work_root>/fastsurfer/staging/<spec.spec_hash>`` -- the run staging
  directory of *this* spec, which holds the staged action scripts and the run
  lock of **every** session of the spec, so it is refused while any session of
  the spec still has an active submission phase or a non-terminal task status;
* ``<work_root>/fastsurfer/t1prep/<64-hex inventory_hash>/bids/<session_id>/
  anat/.fastsurfer_t1_prep`` for the **requesting** session.

It never removes the output root, a shared ``subjects`` root, another spec's
staging directory, another session's preparation directory or any attempt result
directory that holds verified production outputs.  ``request.session_id`` must be
the canonical ``sub-<label>/ses-<label>`` id of exactly one session of the spec;
an empty, partial or foreign value is refused rather than normalised, because a
prefix that matches nothing would make the idle check vacuously pass.  The
remote target and its prefix are both resolved with ``realpath``, so a symlinked
base (for example ``/home``) is accepted while a symlinked component that
escapes the prefix is refused.

Remote locks and the atomic lock-probe + removal
-----------------------------------------------
Before the execute path builds or runs ``rm -rf`` -- after the ``realpath``
check -- it probes the active-lock sentinel with the fixed diagnostic command
``test ! -e <quoted path>``.  For the run staging target
``<work_root>/fastsurfer/staging/<spec_hash>`` the sentinel is
``<target>/lock``; for a T1 preparation target ``.fastsurfer_t1_prep`` it is
``<target>/.prep.lock``.  A T1 prep runner holds that directory/marker while
its prep job is active (stage 2b must create it before prep starts and remove
it only after the job is finished).  If the diagnostic probe is non-zero for
any reason -- the lock path exists, or ``test`` could not verify absence
because of a transport or permission failure -- cleanup is refused with
``adapter_cleanup_lock_present`` and nothing is removed.  A dry run makes zero
remote calls and does not probe remote locks; every real execution always
probes after the dry-run gates.

The diagnostic probe above is **not** the safety gate for the removal itself:
the destructive command is the single compound remote command

``test ! -e <quoted sentinel> && rm -rf -- <quoted normalised target>``

so the sentinel test and the removal are evaluated by **one** remote shell
invocation.  A lock acquired between the separate diagnostic probe and the
removal therefore cannot be removed: the compound command fails as a whole and
cleanup refuses with ``adapter_cleanup_command_failed`` (exit code plus a
stdout/stderr tail), the local ``CLEANED`` marker is never written and no
separate ``rm -rf`` is ever run.  ``CleanupResult.command`` is the **full
executed command string**, and a dry run builds exactly the same string without
running anything and without making a single remote call.

The residual contract that closes the remaining window is the lock itself:
``submit_action`` creates ``<spec_hash>/lock`` with ``mkdir``, and the UI must
offer cleanup only for an idle run and disable new submissions while cleanup is
offered (UI gate in stage 2b).

Idle-state resolution of a ``submitted`` submission
---------------------------------------------------
Stage 1 keeps ``SubmissionRecord.phase == "submitted"`` **forever**:
:func:`fastsurfer_state.apply_decision` merges scheduler observations into
``state.tasks`` without ever changing a submission phase.  A ``submitted``
record is therefore resolved through the matching ``(task_key, attempt_id)``
task observation in :func:`_active_records` -- never through
:data:`ACTIVE_SUBMISSION_PHASES` alone:

* no matching task observation -> **active** (an unobserved submission is never
  treated as idle);
* a matching observation whose status is in :data:`ACTIVE_TASK_STATUSES`
  (``pending`` / ``running`` / ``unknown``) -> **active**;
* a matching terminal observation (``completed`` / ``failed`` / ``cancelled``)
  -> inactive, so a finished run can finally be cleaned up.

``planned`` and ``uncertain`` stay active unconditionally and ``voided`` is
inactive.  :data:`ACTIVE_SUBMISSION_PHASES` is still exported unchanged for
compatibility; ``submitted`` in that tuple means "a submitted record that has
not been observed terminal yet".

Stage log download
------------------
When ``DownloadRequest.include_stage_logs`` is true (the default), the regular
files directly inside ``task.log_dir`` -- which also holds the stage manifest --
are listed with a fixed ``find ... -maxdepth 1``, hashed remotely, fetched into
the **sibling** local directory ``<local_root>/stage_logs`` and verified against
the remote digests.  They are recorded in their own ``stage_logs`` map of
``DOWNLOAD_VERIFIED.json`` and ``remote_stage_logs`` of ``remote-sha256.json``,
so the ``local`` / ``remote`` maps stay strictly subject files and the
declared-file validator is never weakened.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_hpc_adapter import ConnectionOps, normalize_result
from .fastsurfer_qc import HSVS_FINAL_FILES, SEG_INTERMEDIATE_FILES, QcReport
from .fastsurfer_refusals import (
    AdapterRefusal,
    AdapterRefused,
    TransportError,
    adapter_refuse as _refuse,
)
from .fastsurfer_slurm import (
    StageDag,
    StageTask,
    build_stage_manifest,
    manifest_expected_fields,
    verify_manifest_document,
)
from .fastsurfer_spec import FastSurferSpec, hash_payload, sha256_text
from .fastsurfer_state import SchedulerState
from .fastsurfer_t1 import PREP_DIR_NAME, sha256_path
from .paths import atomic_write_json

__all__ = [
    "STAGING_PREFIXES",
    "REMOTE_SHA_FILENAME",
    "DOWNLOAD_VERIFIED_FILENAME",
    "STAGE_LOGS_DIRNAME",
    "ACTIVE_SUBMISSION_PHASES",
    "UNCONDITIONAL_ACTIVE_PHASES",
    "TASK_RESOLVED_PHASE",
    "ACTIVE_TASK_STATUSES",
    "DownloadRequest",
    "DownloadResult",
    "CleanupRequest",
    "CleanupResult",
    "find_dag_task",
    "build_download_request",
    "download_and_verify",
    "make_rsync_download_runner",
    "cleanup_staging",
    "cleanup_work",
]

#: The only two remote prefixes a cleanup target may live under.
STAGING_PREFIXES: Tuple[str, ...] = ("fastsurfer/staging", "fastsurfer/t1prep")

REMOTE_SHA_FILENAME = "remote-sha256.json"
DOWNLOAD_VERIFIED_FILENAME = "DOWNLOAD_VERIFIED.json"

#: The local sibling directory the stage log / manifest files land in.  It is
#: deliberately **not** mixed into the subject-file relative paths, so the
#: ``local`` / ``remote`` maps of the marker stay strictly subject files.
STAGE_LOGS_DIRNAME = "stage_logs"

#: Submission phases that mean the session is still active.
#:
#: ``planned`` and ``uncertain`` are unconditionally active.  ``submitted`` is
#: listed for backwards compatibility, but it is **not** resolved through this
#: tuple: stage 1 never moves a submission out of the ``submitted`` phase, so a
#: ``submitted`` record is resolved through the matching ``(task_key,
#: attempt_id)`` observation in ``state.tasks`` -- see :func:`_active_records`.
ACTIVE_SUBMISSION_PHASES: Tuple[str, ...] = ("planned", "submitted", "uncertain")

#: Submission phases that are unconditionally active.
UNCONDITIONAL_ACTIVE_PHASES: Tuple[str, ...] = ("planned", "uncertain")

#: The phase that is resolved through ``state.tasks``.
TASK_RESOLVED_PHASE = "submitted"

#: Task statuses that mean the session is still active or unknown.
ACTIVE_TASK_STATUSES: Tuple[str, ...] = ("pending", "running", "unknown")

#: Schema markers of the two documents this module writes.
REMOTE_SHA_SCHEMA = "fastsurfer-remote-sha256/2"
DOWNLOAD_VERIFIED_SCHEMA = "fastsurfer-download-verified/3"

#: The exact key set of a ``DOWNLOAD_VERIFIED.json`` document.  A marker that
#: carries a different key set is refused, so no field can be added or dropped
#: to slip past the recomputed ``verification_hash``.
_MARKER_KEYS = frozenset(
    {
        "schema",
        "spec_hash",
        "attempt_id",
        "task_key",
        "session_hash",
        "remote_manifest_sha256",
        "remote",
        "local",
        "stage_logs",
        "timestamp",
        "verification_hash",
    }
)

#: The exact key set of a ``remote-sha256.json`` document.
_REMOTE_DOC_KEYS = frozenset(
    {"schema", "root", "files", "stage_logs_root", "remote_stage_logs"}
)

_SHA256_LINE_RE = re.compile(r"^(?P<sha>[0-9a-f]{64})[ \t]+(?P<name>.+)$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
#: A stage log file name is a single component: no separator, no leading dot or
#: dash, no whitespace and no shell metacharacter.
_LOG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def _refusal(code: str, message: str, details: Mapping[str, Any]) -> AdapterRefusal:
    return AdapterRefusal(code=code, message=message, details=dict(details))


def _read_json_file(path: Path, *, code: str, label: str) -> Any:
    """Read a JSON document, turning any parse error into a structured refusal."""

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _refuse(
            code, f"{label} at {path} could not be read: {exc}.", path=str(path)
        ) from exc
    except ValueError as exc:
        raise _refuse(
            code,
            f"{label} at {path} is not valid JSON: {exc}; a corrupt document is "
            "never silently ignored.",
            path=str(path),
        ) from exc


# ---------------------------------------------------------------------------
# Declared file names
# ---------------------------------------------------------------------------


def _validate_declared_name(name: Any) -> str:
    """Return a safe relative POSIX file name, or refuse."""

    text = str(name if name is not None else "").strip()
    if not text:
        raise _refuse(
            "adapter_declared_file_invalid", "a declared file name must not be empty."
        )
    if "\\" in text or text.startswith("/"):
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {text!r} must be a relative POSIX name.",
            file=text,
        )
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {text!r} must not contain empty, '.' or '..' segments.",
            file=text,
        )
    if not all(_SAFE_NAME_RE.match(part) for part in parts):
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {text!r} contains a component that is not a safe name.",
            file=text,
        )
    if text in (DOWNLOAD_VERIFIED_FILENAME, REMOTE_SHA_FILENAME):
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {text!r} is one of this module's own marker file names "
            f"({DOWNLOAD_VERIFIED_FILENAME!r} / {REMOTE_SHA_FILENAME!r}); a subject "
            "file may never shadow or overwrite a verification marker.",
            file=text,
            reserved=sorted((DOWNLOAD_VERIFIED_FILENAME, REMOTE_SHA_FILENAME)),
        )
    return text


def _stage_required_files(stage: str) -> Tuple[str, ...]:
    return HSVS_FINAL_FILES if stage in ("surf", "final") else SEG_INTERMEDIATE_FILES


def _assert_no_symlink_components(root: Path, name: str) -> None:
    current = root
    for part in name.split("/"):
        current = current / part
        if current.is_symlink():
            raise _refuse(
                "adapter_declared_file_invalid",
                f"declared file {name!r} resolves through the symlink {current}.",
                file=name,
                path=str(current),
            )


def _resolve_declared_files(
    declared_files: Mapping[str, Any], *, stage: str, local_root: Path
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Validate the caller's names and always add the stage-required files.

    A name that is already one of this module's own stage-required files is
    accepted as-is: those names are added unconditionally below, so accepting
    them here widens nothing -- it only lets
    :func:`build_download_request` declare the complete default set explicitly
    instead of relying on the implicit addition.  Every other caller-supplied
    name goes through the full :func:`_validate_declared_name` gate.
    """

    required = _stage_required_files(stage)
    validated: List[str] = []
    for name in sorted(declared_files):
        text = str(name)
        validated.append(text if text in required else _validate_declared_name(name))
    for name in validated:
        if name.split("/")[0] == STAGE_LOGS_DIRNAME:
            raise _refuse(
                "adapter_declared_file_invalid",
                f"declared file {name!r} uses the reserved top-level directory "
                f"{STAGE_LOGS_DIRNAME!r}, which this module owns for the stage log "
                "download; a subject file may never shadow it.",
                file=name,
            )
    added = [name for name in required if name not in validated]
    names = tuple(sorted(set(validated) | set(added)))
    for name in names:
        _assert_no_symlink_components(local_root, name)
    return names, tuple(added)


def _list_remote_stage_log_names(ops: ConnectionOps, *, log_dir: str) -> Tuple[str, ...]:
    """List the regular files directly inside the remote stage log directory.

    The command is a fixed ``find`` with ``-maxdepth 1``; only the quoted
    directory is interpolated.  Every returned name must be a single safe
    component, so a name carrying a separator, a leading dot or dash, whitespace
    or a shell metacharacter refuses the whole download instead of being
    silently skipped.
    """

    root = posixpath.normpath(str(log_dir))
    command = f"find {shlex.quote(root)} -maxdepth 1 -type f -printf '%f\\n'"
    result = ops.execute(command)
    ops.require_ok(result, what=f"listing the remote stage log directory {root!r}")
    names: List[str] = []
    for line in result.stdout.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        if "/" in candidate or not _LOG_NAME_RE.match(candidate):
            raise _refuse(
                "adapter_declared_file_invalid",
                f"the remote stage log directory {root!r} contains the file name "
                f"{candidate!r}, which is not a single safe path component; the "
                "stage log download is refused rather than skipping it.",
                root=root,
                file=candidate,
            )
        names.append(candidate)
    return tuple(sorted(set(names)))


# ---------------------------------------------------------------------------
# Remote hashing
# ---------------------------------------------------------------------------


def _first_output_line(text: str) -> str:
    """The first non-empty, stripped line of a command's stdout."""

    for line in str(text).splitlines():
        candidate = line.strip()
        if candidate:
            return candidate
    return ""


def _canonical_remote_root(ops: ConnectionOps, root: str) -> str:
    """The canonical (fully resolved) remote path of *root*.

    The root itself may live under a symlinked **base** (for example ``/home``),
    which is accepted; resolving it here is what makes the containment check of
    :func:`_assert_declared_file_resolves_inside` exact.
    """

    result = ops.execute(f"realpath -- {shlex.quote(root)}")
    ops.require_ok(result, what=f"resolving the remote root {root!r}")
    canonical = _first_output_line(result.stdout)
    if not canonical:
        raise _refuse(
            "adapter_output_malformed",
            f"realpath of the remote root {root!r} produced no path.",
            root=root,
        )
    return canonical


def _assert_declared_file_resolves_inside(
    ops: ConnectionOps,
    *,
    name: str,
    lexical: str,
    root: str,
    canonical_root: str,
) -> str:
    """Return the canonical path of one declared file, or refuse.

    Every declared file must canonicalise to a **regular file strictly inside
    the canonical remote root** before anything is hashed:

    * a valid internal symlink (FastSurfer 2.6.1 writes
      ``stats/aseg+DKT.stats`` as a relative symlink to ``aseg+DKT.VINN.stats``
      inside the subject root) is accepted and its **canonical** target is the
      path that gets hashed;
    * a symlink -- or a symlinked directory component -- whose canonical target
      escapes the canonical root is refused, so external content is never
      hashed and never downloaded;
    * a broken link, a missing file, a directory or any other non-regular file
      is refused here, before ``sha256sum`` runs at all.

    ``realpath`` alone is **not** enough: GNU ``realpath`` happily prints a path
    for a dangling symlink and for a missing last component, so the regular-file
    test below is what actually rejects a broken link.
    """

    resolved_result = ops.execute(f"realpath -- {shlex.quote(lexical)}")
    if not resolved_result.ok:
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {name!r} could not be resolved inside the remote root "
            f"{root!r}; an unresolvable path (for example a symlink loop) is refused "
            "before anything is hashed.",
            file=name,
            path=lexical,
            root=root,
            exit_code=resolved_result.exit_code,
        )
    resolved = _first_output_line(resolved_result.stdout)
    if not resolved:
        raise _refuse(
            "adapter_output_malformed",
            f"realpath of the declared file {name!r} produced no path.",
            file=name,
            path=lexical,
            root=root,
        )
    if not resolved.startswith(canonical_root.rstrip("/") + "/"):
        raise _refuse(
            "adapter_realpath_mismatch",
            f"declared file {name!r} canonicalises to {resolved!r}, which is outside "
            f"the canonical remote root {canonical_root!r}; a symlink that escapes "
            "the remote root is never hashed and never downloaded.",
            file=name,
            path=lexical,
            resolved=resolved,
            root=canonical_root,
        )
    regular = ops.execute(f"test -f {shlex.quote(resolved)}")
    if not regular.ok:
        raise _refuse(
            "adapter_declared_file_invalid",
            f"declared file {name!r} canonicalises to {resolved!r}, which is not a "
            "regular file inside the canonical remote root; a missing file, a broken "
            "symlink, a directory or any other non-regular file is refused before "
            "anything is hashed.",
            file=name,
            path=lexical,
            resolved=resolved,
            root=canonical_root,
            exit_code=regular.exit_code,
        )
    return resolved


def _remote_file_hashes(
    ops: ConnectionOps, *, remote_root: str, names: Sequence[str]
) -> Dict[str, str]:
    """Validate every declared file remotely, then hash it and parse the digests.

    The returned map is keyed by the **declared** relative name, so the
    declared-name map and the stage-log behaviour are unchanged; only the path
    that is actually hashed is the validated canonical path.
    """

    root = posixpath.normpath(str(remote_root))
    lexical_paths: List[str] = []
    for name in names:
        candidate = posixpath.normpath(posixpath.join(root, name))
        if not candidate.startswith(root.rstrip("/") + "/"):
            raise _refuse(
                "adapter_declared_file_invalid",
                f"declared file {name!r} resolves outside the remote stage output "
                f"root {root!r}.",
                file=name,
            )
        lexical_paths.append(candidate)

    canonical_root = _canonical_remote_root(ops, root)

    resolved_by_name: Dict[str, str] = {}
    names_by_canonical: Dict[str, List[str]] = {}
    for name, lexical in zip(names, lexical_paths):
        resolved = _assert_declared_file_resolves_inside(
            ops,
            name=name,
            lexical=lexical,
            root=root,
            canonical_root=canonical_root,
        )
        resolved_by_name[name] = resolved
        names_by_canonical.setdefault(resolved, []).append(name)

    paths = [resolved_by_name[name] for name in names]
    command = "sha256sum -- " + " ".join(shlex.quote(path) for path in paths)
    result = ops.execute(command)
    ops.require_ok(result, what="the remote sha256sum of the stage output")
    found: Dict[str, str] = {}
    for line in result.stdout.splitlines():
        match = _SHA256_LINE_RE.match(line.strip())
        if not match:
            continue
        path = match.group("name").strip()
        for name in names_by_canonical.get(path, ()):
            found[name] = match.group("sha")
    missing = [name for name in names if name not in found]
    if missing:
        raise _refuse(
            "adapter_remote_sha256_missing",
            f"the remote sha256sum produced no digest for {missing}.",
            missing=missing,
            root=root,
        )
    return found


# ---------------------------------------------------------------------------
# Requests and results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DownloadRequest:
    """Everything one verified download needs.

    ``remote_root`` must be the directory FastSurfer actually wrote the subject
    files into -- ``task.subject_dir`` -- never ``task.output_root`` or
    ``task.stage_dir``.  :func:`build_download_request` builds a correct request;
    a hand-built one is the caller's responsibility.
    """

    spec: FastSurferSpec
    task: StageTask
    attempt_id: str
    remote_root: str
    local_root: Any
    declared_files: Mapping[str, Any]
    manifest_expected: Mapping[str, Any]
    qc_report: QcReport
    manifest_document: Optional[Mapping[str, Any]] = None
    manifest_path: str = ""
    now: str = ""
    hash_file: Optional[Callable[[Path], str]] = None
    require_act_hsvs_ready: bool = False
    dry_run: bool = False
    timeout: int = 60
    include_stage_logs: bool = True


@dataclass(frozen=True)
class DownloadResult:
    """The verified local download of one attempt."""

    spec_hash: str
    attempt_id: str
    task_key: str
    local_root: str
    files: Tuple[Tuple[str, str], ...]
    verified_path: str
    remote_sha_path: str
    verified_sha256: str
    remote_manifest_sha256: str = ""
    added_required_files: Tuple[str, ...] = ()
    stage_logs: Tuple[Tuple[str, str], ...] = ()
    dry_run: bool = False
    commands: Tuple[str, ...] = ()
    evidence: Tuple[Any, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spec_hash": self.spec_hash,
            "attempt_id": self.attempt_id,
            "task_key": self.task_key,
            "local_root": self.local_root,
            "files": {name: sha for name, sha in self.files},
            "verified_path": self.verified_path,
            "remote_sha_path": self.remote_sha_path,
            "verified_sha256": self.verified_sha256,
            "remote_manifest_sha256": self.remote_manifest_sha256,
            "added_required_files": list(self.added_required_files),
            "stage_logs": {name: sha for name, sha in self.stage_logs},
            "dry_run": self.dry_run,
            "commands": list(self.commands),
            "evidence": [
                item.to_dict() if hasattr(item, "to_dict") else item
                for item in self.evidence
            ],
        }


@dataclass(frozen=True)
class CleanupRequest:
    """Everything one staging cleanup needs.

    ``state`` is required: cleanup is refused when the run state is omitted or
    ``None``, because an unknown session state is never treated as idle.
    """

    spec: FastSurferSpec
    work_root: str
    target: str
    cleanup_id: str
    attempt_id: str
    session_id: str
    download_verified_path: Any
    local_marker_path: Any
    token: str
    approval_id: str
    state: Optional[SchedulerState]
    hash_file: Optional[Callable[[Path], str]] = None
    now: str = ""
    dry_run: bool = False
    timeout: int = 120


@dataclass(frozen=True)
class CleanupResult:
    """The outcome of one :func:`cleanup_staging` call.

    ``command`` is the **full** remote command string -- the atomic compound
    ``test ! -e <sentinel> && rm -rf -- <target>`` -- for both the executed and
    the dry-run path; a dry run builds exactly the same string and runs nothing.
    """

    cleanup_id: str
    target: str
    command: str
    marker_path: str
    marker_status: str = ""
    dry_run: bool = False
    evidence: Tuple[Any, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cleanup_id": self.cleanup_id,
            "target": self.target,
            "command": self.command,
            "marker_path": self.marker_path,
            "marker_status": self.marker_status,
            "dry_run": self.dry_run,
            "evidence": [
                item.to_dict() if hasattr(item, "to_dict") else item
                for item in self.evidence
            ],
        }


# ---------------------------------------------------------------------------
# Download plan helpers
# ---------------------------------------------------------------------------


def find_dag_task(dag: StageDag, task_key: str, attempt_id: str) -> StageTask:
    """Return the one DAG task matching **both** ``task_key`` and ``attempt_id``.

    A DAG may legitimately carry several attempts of the same task key, so a
    key-only lookup would silently pick the wrong attempt.  A missing task and
    an ambiguous task are both structured refusals.
    """

    wanted_key = str(task_key)
    wanted_attempt = str(attempt_id)
    matches = tuple(
        task
        for task in tuple(getattr(dag, "tasks", ()) or ())
        if str(task.task_key) == wanted_key
        and str(task.attempt.attempt_id) == wanted_attempt
    )
    if not matches:
        raise _refuse(
            "adapter_dag_task_missing",
            f"the DAG has no task {wanted_key!r} for attempt {wanted_attempt!r}; "
            "nothing is downloaded.",
            task_key=wanted_key,
            attempt_id=wanted_attempt,
            available=sorted(
                f"{task.task_key}|{task.attempt.attempt_id}"
                for task in tuple(getattr(dag, "tasks", ()) or ())
            ),
        )
    if len(matches) > 1:
        raise _refuse(
            "adapter_dag_task_ambiguous",
            f"the DAG declares {len(matches)} tasks for {wanted_key!r} and attempt "
            f"{wanted_attempt!r}; an ambiguous task is never downloaded.",
            task_key=wanted_key,
            attempt_id=wanted_attempt,
            matches=len(matches),
        )
    return matches[0]


def _require_inside(candidate: str, root: str, *, label: str, what: str) -> str:
    """Return *candidate* when it resolves strictly inside *root*, else refuse."""

    candidate_norm = posixpath.normpath(str(candidate))
    root_norm = posixpath.normpath(str(root))
    if not root_norm or not candidate_norm.startswith(root_norm.rstrip("/") + "/"):
        raise _refuse(
            "adapter_download_plan_invalid",
            f"{what} {candidate_norm!r} is not inside {label} {root_norm!r}; a "
            "download plan is refused rather than pointing at the wrong root.",
            what=what,
            path=candidate_norm,
            root=root_norm,
        )
    return candidate_norm


def build_download_request(
    *,
    spec: FastSurferSpec,
    task: StageTask,
    session_input: Any,
    local_root: Any,
    declared_files: Optional[Mapping[str, Any]] = None,
    manifest_document: Optional[Mapping[str, Any]] = None,
    qc_report: QcReport,
    attempt_id: Optional[str] = None,
    require_act_hsvs_ready: bool = False,
    dry_run: bool = False,
    hash_file: Optional[Callable[[Path], str]] = None,
    now: str = "",
    timeout: int = 60,
    include_stage_logs: bool = True,
) -> DownloadRequest:
    """Build a :class:`DownloadRequest` with the roots and fields FastSurfer uses.

    This exists so a UI cannot wire the wrong roots: ``remote_root`` is always
    ``task.subject_dir`` -- the directory FastSurfer writes ``mri/``, ``surf/``
    and ``stats/`` into -- and never ``task.output_root`` or ``task.stage_dir``.
    For a surface task whose upstream segmentation ran under a *different*
    attempt id, ``task.subject_dir`` is already the upstream segmentation
    subjects root's subject directory, so the assertion below holds for both
    stages and for a retried segmentation.

    ``manifest_expected`` is computed from the **real** rendered manifest of the
    task (the runtime partition / pool / gres fields are excluded by
    :func:`manifest_expected_fields`), and ``declared_files`` defaults to the
    full default stage-required file set.
    """

    if session_input is None:
        raise _refuse(
            "adapter_download_plan_invalid",
            f"task {task.task_key!r} has no session input, so no download plan can "
            "be built.",
            task_key=str(task.task_key),
        )
    if str(getattr(session_input, "session_hash", "")) != str(task.session_hash):
        raise _refuse(
            "adapter_download_plan_invalid",
            f"the supplied session input does not belong to task {task.task_key!r}; "
            "its session hash does not match the task's.",
            task_key=str(task.task_key),
            task_session_hash=str(task.session_hash),
            session_hash=str(getattr(session_input, "session_hash", "")),
        )

    output_root = posixpath.normpath(str(spec.remote.output_root))
    remote_root = _require_inside(
        task.subject_dir, task.subjects_root, label="the task subjects root",
        what="the subject directory",
    )
    _require_inside(
        remote_root, output_root, label="the production output root",
        what="the subject directory",
    )
    for label, forbidden in (
        ("the task output root", task.output_root),
        ("the task stage directory", task.stage_dir),
        ("the task log directory", task.log_dir),
    ):
        forbidden_norm = posixpath.normpath(str(forbidden))
        if remote_root == forbidden_norm or remote_root.startswith(
            forbidden_norm.rstrip("/") + "/"
        ):
            raise _refuse(
                "adapter_download_plan_invalid",
                f"the subject directory {remote_root!r} is {label} {forbidden_norm!r} "
                "or inside it; the remote root of a download is always "
                "task.subject_dir.",
                path=remote_root,
                forbidden=forbidden_norm,
            )

    log_dir = _require_inside(
        task.log_dir, output_root, label="the production output root",
        what="the stage log directory",
    )
    manifest_path = _require_inside(
        task.manifest_path, log_dir, label="the stage log directory",
        what="the stage manifest path",
    )

    document = build_stage_manifest(
        spec=spec, task=task, partition="", pool="", gres="", t1=session_input
    )
    expected = manifest_expected_fields(document)

    if declared_files is None:
        declared = {name: "" for name in _stage_required_files(task.stage)}
    else:
        declared = dict(declared_files)

    return DownloadRequest(
        spec=spec,
        task=task,
        attempt_id=str(attempt_id) if attempt_id is not None else str(task.attempt.attempt_id),
        remote_root=remote_root,
        local_root=local_root,
        declared_files=declared,
        manifest_expected=expected,
        qc_report=qc_report,
        manifest_document=manifest_document,
        manifest_path=manifest_path,
        now=now,
        hash_file=hash_file,
        require_act_hsvs_ready=require_act_hsvs_ready,
        dry_run=dry_run,
        timeout=timeout,
        include_stage_logs=include_stage_logs,
    )


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------


def _fetch_manifest(
    ops: ConnectionOps,
    *,
    manifest_document: Optional[Mapping[str, Any]],
    manifest_path: str,
    task_key: str,
) -> Mapping[str, Any]:
    if manifest_document is not None:
        return manifest_document
    if not str(manifest_path or "").strip():
        raise _refuse(
            "adapter_manifest_unverified",
            "no stage manifest was supplied and no manifest path was given; a "
            "download requires the remote stage manifest.",
            task_key=task_key,
        )
    text = ops.read_file(manifest_path, operation="read stage manifest")
    if text is None:
        raise _refuse(
            "adapter_manifest_unverified",
            f"the remote stage manifest {manifest_path!r} could not be read.",
            task_key=task_key,
            path=manifest_path,
        )
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise _refuse(
            "adapter_manifest_unverified",
            f"the remote stage manifest {manifest_path!r} is not valid JSON: {exc}.",
            task_key=task_key,
            path=manifest_path,
        ) from exc
    if not isinstance(parsed, Mapping):
        raise _refuse(
            "adapter_manifest_unverified",
            f"the remote stage manifest {manifest_path!r} is not a JSON object.",
            task_key=task_key,
            path=manifest_path,
        )
    return parsed


def _assert_qc_ready(
    report: QcReport, *, task: StageTask, require_act_hsvs_ready: bool
) -> None:
    if report.status == "fail":
        raise _refuse(
            "adapter_qc_not_ready",
            f"the QC report for {task.task_key!r} is a failure; nothing is "
            "downloaded.",
            task_key=task.task_key,
            status=report.status,
        )
    if require_act_hsvs_ready and not report.act_hsvs_ready:
        raise _refuse(
            "adapter_qc_not_ready",
            f"the QC report for {task.task_key!r} is not act_hsvs_ready; nothing is "
            "downloaded.",
            task_key=task.task_key,
        )


def _verify_local_files(
    local: Path,
    names: Sequence[str],
    remote_map: Mapping[str, str],
    hasher: Callable[[Path], str],
) -> Dict[str, str]:
    verified: Dict[str, str] = {}
    problems = []
    for name in names:
        path = local / name
        if path.is_symlink():
            problems.append(
                _refusal(
                    "adapter_declared_file_invalid",
                    f"downloaded file {name!r} is a symlink.",
                    {"file": name},
                )
            )
            continue
        if not path.is_file():
            problems.append(
                _refusal(
                    "adapter_download_hash_mismatch",
                    f"declared file {name!r} is absent after the download.",
                    {"file": name, "expected": remote_map.get(name, "")},
                )
            )
            continue
        actual = str(hasher(path)).strip().lower()
        expected = str(remote_map.get(name, "")).strip().lower()
        if actual != expected:
            problems.append(
                _refusal(
                    "adapter_download_hash_mismatch",
                    f"downloaded file {name!r} hashes {actual!r}, not the remote "
                    f"{expected!r}.",
                    {"file": name, "expected": expected, "actual": actual},
                )
            )
            continue
        verified[name] = actual
    if problems:
        raise AdapterRefused(tuple(problems))
    return verified


def _assert_stage_log_dir_is_clean(
    log_local: Path, log_names: Sequence[str]
) -> None:
    """Refuse a stale, symlinked or otherwise unreferenced local stage-log dir.

    A verified marker records exactly the stage logs the **current** remote
    listing names.  Leaving an extra file, directory or symlink behind in
    ``<local_root>/stage_logs`` would put an unreferenced artefact next to a
    verified marker, so the whole download is refused instead: the operator must
    point the download at a clean per-task ``local_root``.

    The same holds for a symlinked target log path, which is refused here for
    exactly the reason :func:`_verify_local_files` refuses a symlinked subject
    file.
    """

    if log_local.is_symlink():
        raise _refuse(
            "adapter_declared_file_invalid",
            f"the local stage log directory {log_local} is a symlink.",
            path=str(log_local),
        )
    if not log_local.exists():
        return
    if not log_local.is_dir():
        raise _refuse(
            "adapter_declared_file_invalid",
            f"the local stage log path {log_local} exists but is not a directory.",
            path=str(log_local),
        )
    expected = {str(name) for name in log_names}
    unexpected = sorted(
        entry.name for entry in log_local.iterdir() if entry.name not in expected
    )
    if unexpected:
        raise _refuse(
            "adapter_download_log_stale",
            f"the local stage log directory {log_local} already contains "
            f"{unexpected}, which the current remote stage log listing does not "
            "name; a verified marker must never sit next to unreferenced files. "
            "Use a clean per-task local_root.",
            path=str(log_local),
            unexpected=unexpected,
            expected=sorted(expected),
        )
    for name in sorted(expected):
        candidate = log_local / name
        if candidate.is_symlink():
            raise _refuse(
                "adapter_declared_file_invalid",
                f"the local stage log path {candidate} is a symlink.",
                path=str(candidate),
                file=name,
            )


def download_and_verify(
    connection: Any,
    request: DownloadRequest,
    runner: Optional[Callable[[str, str, Sequence[str]], Any]] = None,
) -> DownloadResult:
    """Download one attempt and verify every file against the **remote** map.

    The real ``HPCConnection`` has no rsync method, so ``runner`` is required;
    :func:`make_rsync_download_runner` builds one.  Nothing on the remote side
    is altered.

    When ``request.include_stage_logs`` is true, the regular files directly
    inside ``task.log_dir`` (the stage log directory, which also holds the stage
    manifest) are hashed remotely, fetched into the **sibling** local directory
    ``<local_root>/stage_logs`` -- never mixed into the subject-file relative
    paths -- verified against the remote digests, and recorded in their own
    ``stage_logs`` map of the marker.

    A missing ``runner`` is refused **before** the connection is touched at all,
    so not even a stage-manifest read happens; ``dry_run=True`` needs no runner
    and makes zero remote calls.  A pre-existing ``<local_root>/stage_logs``
    that is a symlink, is not a directory, contains an entry the current remote
    listing does not name, or holds a symlinked target log path is refused, so a
    verified marker never sits next to unreferenced artefacts.
    """

    spec = request.spec
    task = request.task
    hasher = request.hash_file or sha256_path
    local = Path(request.local_root)
    names, added = _resolve_declared_files(
        request.declared_files, stage=task.stage, local_root=local
    )
    remote_root = posixpath.normpath(str(request.remote_root))
    log_local = local / STAGE_LOGS_DIRNAME
    log_remote_root = posixpath.normpath(str(task.log_dir))
    commands = ["download_runner(local_dest, remote_root, relative_names)"]
    if request.include_stage_logs:
        commands.append(
            f"download_runner({STAGE_LOGS_DIRNAME}, task.log_dir, stage_log_names)"
        )

    if request.dry_run:
        return DownloadResult(
            spec_hash=spec.spec_hash,
            attempt_id=request.attempt_id,
            task_key=task.task_key,
            local_root=str(local),
            files=tuple((name, "") for name in names),
            verified_path=str(local / DOWNLOAD_VERIFIED_FILENAME),
            remote_sha_path=str(local / REMOTE_SHA_FILENAME),
            verified_sha256="",
            added_required_files=added,
            stage_logs=(),
            dry_run=True,
            commands=tuple(commands),
        )

    # The runner gate runs **before** the connection is touched at all, so a
    # missing runner makes zero remote calls -- not even a stage-manifest read.
    if runner is None:
        raise _refuse(
            "adapter_download_runner_unavailable",
            "no download runner was injected and the real HPCConnection exposes no "
            "rsync method; use make_rsync_download_runner().",
            task_key=task.task_key,
        )

    ops = ConnectionOps(connection, timeout=request.timeout)
    document = _fetch_manifest(
        ops,
        manifest_document=request.manifest_document,
        manifest_path=request.manifest_path,
        task_key=task.task_key,
    )
    refusals = verify_manifest_document(document, request.manifest_expected)
    if refusals:
        raise AdapterRefused(
            tuple(
                _refusal("adapter_manifest_unverified", item.message, item.details)
                for item in refusals
            )
        )
    _assert_qc_ready(
        request.qc_report,
        task=task,
        require_act_hsvs_ready=request.require_act_hsvs_ready,
    )

    remote_map = _remote_file_hashes(ops, remote_root=remote_root, names=names)

    log_names: Tuple[str, ...] = ()
    log_remote_map: Dict[str, str] = {}
    if request.include_stage_logs:
        if log_local.is_symlink():
            raise _refuse(
                "adapter_declared_file_invalid",
                f"the local stage log directory {log_local} is a symlink.",
                path=str(log_local),
            )
        log_names = _list_remote_stage_log_names(ops, log_dir=log_remote_root)
        if log_names:
            log_remote_map = _remote_file_hashes(
                ops, remote_root=log_remote_root, names=log_names
            )

    # A verified marker must never sit next to unreferenced stage-log files, so
    # the local stage-log directory is checked against the remote listing before
    # anything is written into it.
    _assert_stage_log_dir_is_clean(log_local, log_names)

    try:
        raw = runner(str(local), remote_root, names)
    except Exception as exc:  # noqa: BLE001
        raise TransportError(f"the injected download runner failed: {exc}") from exc
    run_result = normalize_result("download_runner", raw)
    if not run_result.ok:
        raise _refuse(
            "adapter_command_failed",
            f"the download runner exited with status {run_result.exit_code}: "
            f"{(run_result.stderr or run_result.stdout).strip() or 'no output'}.",
            exit_code=run_result.exit_code,
        )

    local_map = _verify_local_files(local, names, remote_map, hasher)

    log_local_map: Dict[str, str] = {}
    if log_names:
        try:
            raw_logs = runner(str(log_local), log_remote_root, log_names)
        except Exception as exc:  # noqa: BLE001
            raise TransportError(
                f"the injected download runner failed for the stage logs: {exc}"
            ) from exc
        log_result = normalize_result("download_runner", raw_logs)
        if not log_result.ok:
            raise _refuse(
                "adapter_command_failed",
                f"the stage log download runner exited with status "
                f"{log_result.exit_code}: "
                f"{(log_result.stderr or log_result.stdout).strip() or 'no output'}.",
                exit_code=log_result.exit_code,
            )
        log_local_map = _verify_local_files(
            log_local, log_names, log_remote_map, hasher
        )

    remote_document = {
        "schema": REMOTE_SHA_SCHEMA,
        "root": remote_root,
        "files": dict(sorted(remote_map.items())),
        "stage_logs_root": log_remote_root if request.include_stage_logs else "",
        "remote_stage_logs": dict(sorted(log_remote_map.items())),
    }
    remote_path = local / REMOTE_SHA_FILENAME
    local.mkdir(parents=True, exist_ok=True)
    atomic_write_json(remote_path, remote_document)
    remote_manifest_sha = sha256_text(
        json.dumps(remote_document, sort_keys=True, ensure_ascii=True)
    )

    marker = {
        "schema": DOWNLOAD_VERIFIED_SCHEMA,
        "spec_hash": spec.spec_hash,
        "attempt_id": request.attempt_id,
        "task_key": task.task_key,
        "session_hash": task.session_hash,
        "remote_manifest_sha256": remote_manifest_sha,
        "remote": dict(sorted(remote_map.items())),
        "local": dict(sorted(local_map.items())),
        "stage_logs": dict(sorted(log_local_map.items())),
        "timestamp": str(request.now or "").strip(),
    }
    marker["verification_hash"] = hash_payload(marker)
    verified_path = local / DOWNLOAD_VERIFIED_FILENAME
    atomic_write_json(verified_path, marker)

    return DownloadResult(
        spec_hash=spec.spec_hash,
        attempt_id=request.attempt_id,
        task_key=task.task_key,
        local_root=str(local),
        files=tuple(sorted(local_map.items())),
        verified_path=str(verified_path),
        remote_sha_path=str(remote_path),
        verified_sha256=marker["verification_hash"],
        remote_manifest_sha256=remote_manifest_sha,
        added_required_files=added,
        stage_logs=tuple(sorted(log_local_map.items())),
        commands=tuple(commands),
        evidence=tuple(ops.evidence),
    )


# ---------------------------------------------------------------------------
# rsync runner factory
# ---------------------------------------------------------------------------


def _validated_port(value: Any) -> int:
    if value is None or str(value).strip() == "":
        return 22
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise _refuse(
            "adapter_download_runner_unavailable",
            f"the SSH port {value!r} is not an integer.",
            port=str(value),
        ) from exc
    if not 1 <= port <= 65535:
        raise _refuse(
            "adapter_download_runner_unavailable",
            f"the SSH port {port} is outside 1..65535.",
            port=port,
        )
    return port


def make_rsync_download_runner(
    connection: Any = None,
    *,
    host: str = "",
    user: str = "",
    port: Any = None,
    rsync_binary: str = "rsync",
    extra_args: Sequence[str] = (),
    runner_override: Optional[Callable[[Sequence[str]], Any]] = None,
) -> Callable[[str, str, Sequence[str]], Any]:
    """Build a ``download_runner`` that shells out to ``rsync``.

    ``subprocess`` is imported **inside** this factory, so importing this module
    never loads a process-spawning dependency.  The command is a list argv --
    never ``shell=True``.

    Each remote file is sourced as ``<user>@<host>:<root>/./<relative_name>``
    and ``-R`` is passed, so a nested path such as ``mri/aseg.mgz`` lands at
    ``<local_dest>/mri/aseg.mgz`` instead of being flattened.  The SSH port
    comes from ``connection.config.port`` (default 22, validated to 1..65535)
    and is passed with ``-e "ssh -p <port> -o BatchMode=yes"``, so a tunnel on
    ``localhost:2222`` really uses port 2222.

    ``--copy-links`` is always passed, so a declared file that is a **symlink
    on the remote side** -- FastSurfer 2.6.1 writes ``stats/aseg+DKT.stats`` as
    a relative symlink to ``aseg+DKT.VINN.stats`` inside the subject root -- is
    **materialised** as a regular local file holding the referent's content.
    Without it the downloaded alias would still be a symlink and
    :func:`_verify_local_files` would refuse the whole download.  Materialising
    is safe because :func:`_remote_file_hashes` has already refused every
    declared file that does not canonicalise to a regular file inside the
    canonical remote root, and because the local hash is still compared with
    the remote digest of that canonical target.  A local symlink is never
    accepted.  A validate/transfer retarget race (the remote link changing
    between ``realpath`` validation and ``rsync --copy-links``) is theoretical:
    local hash verification refuses any mismatch and no
    ``DOWNLOAD_VERIFIED.json`` is written in that case; already-downloaded
    unverified files are preserved for diagnosis.

    ``rsync_binary`` lets a test point at a wrapper, and ``runner_override``
    lets a test capture the exact argv instead of executing it.
    """

    config = getattr(connection, "config", None)
    resolved_host = str(host or getattr(config, "host", "") or "").strip()
    resolved_user = str(user or getattr(config, "user", "") or "").strip()
    resolved_port = _validated_port(
        port if port is not None else getattr(config, "port", None)
    )
    if not resolved_host or not resolved_user:
        raise _refuse(
            "adapter_download_runner_unavailable",
            "the rsync runner needs a host and a user; supply them explicitly or "
            "pass a connection exposing config.host / config.user. No user or host "
            "is ever hardcoded.",
            host=resolved_host,
            user=resolved_user,
        )
    prefix = f"{resolved_user}@{resolved_host}:"
    extras = tuple(str(item) for item in extra_args)

    def runner(
        local_dest: str, remote_root: str, relative_names: Sequence[str]
    ) -> Any:
        argv = [
            str(rsync_binary),
            "-az",
            "--checksum",
            "-R",
            # Materialise an approved internal symlink into a regular file so
            # _verify_local_files sees a regular file; the remote side was
            # already validated to resolve inside the canonical remote root.
            "--copy-links",
            "-e",
            f"ssh -p {resolved_port} -o BatchMode=yes",
            *extras,
            "--",
        ]
        root = str(remote_root).rstrip("/")
        argv.extend(f"{prefix}{root}/./{name}" for name in relative_names)
        argv.append(str(local_dest))
        if runner_override is not None:
            return runner_override(argv)
        import subprocess  # local import on purpose

        completed = subprocess.run(  # noqa: S603 - list argv, shell=False
            argv, shell=False, capture_output=True, text=True
        )
        return (completed.stdout, completed.stderr, completed.returncode)

    return runner


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def _load_marker(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        raise _refuse(
            "adapter_download_verified_missing",
            f"no {DOWNLOAD_VERIFIED_FILENAME} exists at {path}; cleanup is refused.",
            path=str(path),
        )
    document = _read_json_file(
        path, code="adapter_download_verified_invalid", label=DOWNLOAD_VERIFIED_FILENAME
    )
    if not isinstance(document, Mapping):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{path} is not a JSON object.",
            path=str(path),
        )
    recorded = str(document.get("verification_hash", ""))
    payload = {k: v for k, v in document.items() if k != "verification_hash"}
    if not recorded or hash_payload(payload) != recorded:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{path} does not carry a matching verification hash.",
            path=str(path),
        )
    return dict(document)


def _matched_prefix(target: str, *, work_root: str, spec: FastSurferSpec) -> str:
    """Return the staging prefix *target* lives under, or refuse."""

    root = posixpath.normpath(str(work_root))
    allowed = [posixpath.join(root, prefix) for prefix in STAGING_PREFIXES]
    if target in allowed:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} is a staging prefix itself; only a directory inside it may "
            "be removed.",
            path=target,
        )
    matched = next(
        (prefix for prefix in allowed if target.startswith(prefix + "/")), ""
    )
    if not matched:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} is not under {allowed}; cleanup never removes the output "
            "root, a shared subjects root or any attempt result directory.",
            path=target,
            allowed=allowed,
        )
    if "subjects" in target.split("/"):
        raise _refuse(
            "adapter_cleanup_path_refused",
            f"{target!r} contains a shared 'subjects' root.",
            path=target,
        )
    output_root = posixpath.normpath(spec.remote.output_root)
    if target == output_root or target.startswith(output_root.rstrip("/") + "/"):
        raise _refuse(
            "adapter_cleanup_path_refused",
            f"{target!r} is inside the production output root {output_root!r}; "
            "cleanup never removes production output.",
            path=target,
            protected_root=output_root,
        )
    return matched


def _resolve_session(spec: FastSurferSpec, session_id: Any) -> Any:
    """Return the spec session whose canonical id is exactly *session_id*.

    ``session_id`` must be a non-empty string exactly equal to
    ``session.session_id`` (``sub-<label>/ses-<label>``) of one session of the
    spec.  An empty value, a bare ``ses-01``, a bare ``034``, a foreign session
    or any non-string is refused with ``adapter_cleanup_session_invalid`` -- an
    invalid value is never normalised into acceptance, because a prefix that
    matches nothing would make the idle check vacuously pass.
    """

    if not isinstance(session_id, str) or not session_id:
        raise _refuse(
            "adapter_cleanup_session_invalid",
            f"the cleanup session id {session_id!r} is not a non-empty string; cleanup "
            "requires the canonical 'sub-<label>/ses-<label>' id of a session of the "
            "spec.",
            session=repr(session_id),
        )
    matches = tuple(
        session for session in spec.sessions if session.session_id == session_id
    )
    if len(matches) != 1:
        raise _refuse(
            "adapter_cleanup_session_invalid",
            f"the cleanup session id {session_id!r} is not the canonical id of exactly "
            "one session of this spec; an unknown or ambiguous session is never "
            "treated as idle.",
            session=session_id,
            known=sorted(session.session_id for session in spec.sessions),
        )
    return matches[0]


def _assert_state_matches_spec(request: CleanupRequest) -> SchedulerState:
    """Refuse a missing state, then refuse a state that belongs to another spec."""

    state = request.state
    if state is None:
        raise _refuse(
            "adapter_state_missing",
            f"cleanup for session {request.session_id!r} requires the run state; "
            "a missing or null state is refused rather than treated as idle.",
            session=request.session_id,
        )
    recorded = str(getattr(state, "spec_hash", "") or "")
    if recorded != request.spec.spec_hash:
        raise _refuse(
            "adapter_state_spec_mismatch",
            "the supplied run state does not belong to this spec; an empty or foreign "
            "state spec hash is refused rather than treated as idle.",
            session=request.session_id,
            state_spec_hash=recorded,
            spec_hash=request.spec.spec_hash,
        )
    return state


def _active_records(state: SchedulerState, *, prefix: str) -> Tuple[List[str], List[str]]:
    """Return the active submissions and active tasks matching *prefix*.

    An empty *prefix* matches **every** record of the state.

    A ``submitted`` submission record is **not** resolved through
    :data:`ACTIVE_SUBMISSION_PHASES`: stage 1 keeps
    ``SubmissionRecord.phase == "submitted"`` forever and
    :func:`fastsurfer_state.apply_decision` merges scheduler observations into
    ``state.tasks`` without ever changing a submission phase.  A ``submitted``
    record is therefore resolved through the matching ``(task_key,
    attempt_id)`` task observation:

    * no matching task observation -> **active**.  A ``submitted`` record whose
      task was never observed is never treated as idle.
    * a matching observation whose status is in :data:`ACTIVE_TASK_STATUSES`
      (``pending`` / ``running`` / ``unknown``) -> **active**.
    * a matching terminal observation (``completed`` / ``failed`` /
      ``cancelled``) -> inactive, so a finished run is finally cleanable.

    ``planned`` and ``uncertain`` (:data:`UNCONDITIONAL_ACTIVE_PHASES`) stay
    active unconditionally -- even when the task observation says ``completed``
    -- because an unconfirmed submission may still have reached ``sbatch``.
    ``voided`` is inactive.  Any other phase fails closed as active.
    """

    def _matches(task_key: str) -> bool:
        return True if not prefix else str(task_key).startswith(prefix)

    task_by_key_attempt = {
        (str(task.task_key), str(task.attempt_id)): task for task in state.tasks
    }

    active_submissions: List[str] = []
    for record in state.submissions:
        if not _matches(record.task_key):
            continue
        if record.phase in UNCONDITIONAL_ACTIVE_PHASES:
            active_submissions.append(record.submission_key)
            continue
        if record.phase == "voided":
            continue
        if record.phase == TASK_RESOLVED_PHASE:
            task = task_by_key_attempt.get(
                (str(record.task_key), str(record.attempt_id))
            )
            if task is None or task.status in ACTIVE_TASK_STATUSES:
                active_submissions.append(record.submission_key)
            continue
        # An unknown phase fails closed: it is never treated as idle.
        active_submissions.append(record.submission_key)

    active_tasks = [
        f"{record.task_key}|{record.attempt_id}"
        for record in state.tasks
        if _matches(record.task_key) and record.status in ACTIVE_TASK_STATUSES
    ]
    return active_submissions, active_tasks


def _assert_session_is_idle(request: CleanupRequest, session: Any) -> None:
    """Refuse while the validated session still has an active / non-terminal record.

    A missing or ``None`` state is refused rather than treated as idle; cleanup
    never runs without the run state it is supposed to verify.
    """

    state = _assert_state_matches_spec(request)
    prefix = f"{session.session_id}/"
    active_submissions, active_tasks = _active_records(state, prefix=prefix)
    if active_submissions or active_tasks:
        raise _refuse(
            "adapter_cleanup_session_active",
            f"session {session.session_id!r} still has active or non-terminal state "
            "records; cleanup is refused until they are resolved.",
            session=session.session_id,
            active_submissions=active_submissions,
            active_tasks=active_tasks,
        )


def _assert_every_session_is_idle(request: CleanupRequest) -> None:
    """Refuse a shared per-spec staging target while **any** session is active.

    ``<work_root>/fastsurfer/staging/<spec_hash>`` holds the staged scripts and
    the run lock of every session of the spec, so removing it while another
    session still has an active submission or a non-terminal task would delete
    that session's staging.  The state is already bound to this spec, so every
    record in it is scanned.
    """

    state = _assert_state_matches_spec(request)
    active_submissions, active_tasks = _active_records(state, prefix="")
    if active_submissions or active_tasks:
        raise _refuse(
            "adapter_cleanup_session_active",
            "the shared per-spec staging directory holds every session of this spec; "
            "cleanup is refused while any session still has an active or "
            "non-terminal state record.",
            session=request.session_id,
            active_submissions=active_submissions,
            active_tasks=active_tasks,
        )


def _assert_sha_map(value: Any, *, label: str, marker_path: Path) -> Dict[str, str]:
    """Return a validated ``{name: 64-hex}`` map, or refuse."""

    if not isinstance(value, Mapping):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} field {label!r} is not a JSON object.",
            path=str(marker_path),
            field=label,
        )
    validated: Dict[str, str] = {}
    for raw_name in sorted(value):
        name = str(raw_name)
        if not name or name.startswith("/") or "\\" in name:
            raise _refuse(
                "adapter_download_verified_invalid",
                f"{DOWNLOAD_VERIFIED_FILENAME} field {label!r} carries the unsafe name "
                f"{name!r}.",
                path=str(marker_path),
                field=label,
                file=name,
            )
        if any(part in ("", ".", "..") for part in name.split("/")):
            raise _refuse(
                "adapter_download_verified_invalid",
                f"{DOWNLOAD_VERIFIED_FILENAME} field {label!r} carries the unsafe name "
                f"{name!r}.",
                path=str(marker_path),
                field=label,
                file=name,
            )
        digest = str(value[raw_name] or "").strip().lower()
        if not _SHA256_HEX_RE.match(digest):
            raise _refuse(
                "adapter_download_verified_invalid",
                f"{DOWNLOAD_VERIFIED_FILENAME} field {label!r} records {digest!r} for "
                f"{name!r}, which is not a 64-character lowercase SHA-256 digest.",
                path=str(marker_path),
                field=label,
                file=name,
                recorded=digest,
            )
        validated[name] = digest
    return validated


def _assert_marker_consistent(
    marker: Mapping[str, Any],
    *,
    marker_path: Path,
    spec: FastSurferSpec,
    attempt_id: str,
    session: Any,
    session_id: str,
    hasher: Callable[[Path], str],
) -> None:
    """Cross-check the marker against the spec, the session, the request and disk.

    The recomputed ``verification_hash`` binds the field set, and the explicit
    field checks below bind the marker to *this* cleanup request, so a marker
    whose ``attempt_id`` / ``session_hash`` / ``task_key`` was rewritten -- even
    with a recomputed verification hash -- is still refused.
    """

    recorded_keys = set(marker)
    if recorded_keys != _MARKER_KEYS:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} does not carry exactly the expected field "
            "set; a marker with an added, dropped or renamed field is refused.",
            path=str(marker_path),
            missing=sorted(_MARKER_KEYS - recorded_keys),
            unexpected=sorted(recorded_keys - _MARKER_KEYS),
        )
    if str(marker.get("schema", "")) != DOWNLOAD_VERIFIED_SCHEMA:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} declares schema "
            f"{marker.get('schema')!r}, not {DOWNLOAD_VERIFIED_SCHEMA!r}.",
            path=str(marker_path),
            recorded=str(marker.get("schema", "")),
            expected=DOWNLOAD_VERIFIED_SCHEMA,
        )
    payload = {key: value for key, value in marker.items() if key != "verification_hash"}
    if hash_payload(payload) != str(marker.get("verification_hash", "")):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} does not carry a matching verification "
            "hash.",
            path=str(marker_path),
        )
    if str(marker.get("spec_hash", "")) != spec.spec_hash:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} names a different spec hash.",
            recorded=str(marker.get("spec_hash", "")),
            expected=spec.spec_hash,
        )
    if str(marker.get("attempt_id", "")) != str(attempt_id):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} names a different attempt id.",
            recorded=str(marker.get("attempt_id", "")),
            expected=str(attempt_id),
        )
    if str(marker.get("session_hash", "")) != str(session.session_hash):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} names a different session hash than session "
            f"{session_id!r}.",
            recorded=str(marker.get("session_hash", "")),
            expected=str(session.session_hash),
            session=session_id,
        )
    task_key = str(marker.get("task_key", ""))
    if not task_key.startswith(f"{session_id}/"):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} records task key {task_key!r}, which does "
            f"not belong to session {session_id!r}.",
            recorded=task_key,
            session=session_id,
        )
    remote_path = marker_path.parent / REMOTE_SHA_FILENAME
    if not remote_path.is_file():
        raise _refuse(
            "adapter_download_verified_invalid",
            f"the remote hash manifest {remote_path} is missing; cleanup is refused.",
            path=str(remote_path),
        )
    remote_document = _read_json_file(
        remote_path,
        code="adapter_download_verified_invalid",
        label=REMOTE_SHA_FILENAME,
    )
    if not isinstance(remote_document, Mapping):
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{remote_path} is not a JSON object.",
            path=str(remote_path),
        )
    if set(remote_document) != _REMOTE_DOC_KEYS:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{REMOTE_SHA_FILENAME} does not carry exactly the expected field set.",
            path=str(remote_path),
            missing=sorted(_REMOTE_DOC_KEYS - set(remote_document)),
            unexpected=sorted(set(remote_document) - _REMOTE_DOC_KEYS),
        )
    remote_sha = sha256_text(
        json.dumps(remote_document, sort_keys=True, ensure_ascii=True)
    )
    if remote_sha != str(marker.get("remote_manifest_sha256", "")):
        raise _refuse(
            "adapter_download_verified_invalid",
            "the remote hash manifest no longer matches the marker; cleanup is "
            "refused.",
            path=str(remote_path),
        )

    remote_map = _assert_sha_map(marker.get("remote"), label="remote", marker_path=marker_path)
    document_files = _assert_sha_map(
        remote_document.get("files"), label="files", marker_path=marker_path
    )
    if remote_map != document_files:
        raise _refuse(
            "adapter_download_verified_invalid",
            "the remote map recorded in the marker no longer equals the files map of "
            f"{REMOTE_SHA_FILENAME}; a remote-map edit is refused.",
            path=str(remote_path),
        )
    local_map = _assert_sha_map(marker.get("local"), label="local", marker_path=marker_path)
    if not local_map:
        raise _refuse(
            "adapter_download_verified_invalid",
            f"{DOWNLOAD_VERIFIED_FILENAME} declares no local verified map.",
            path=str(marker_path),
        )
    if set(local_map) != set(remote_map):
        raise _refuse(
            "adapter_download_verified_invalid",
            "the local and remote maps of the marker do not name the same files.",
            path=str(marker_path),
            only_local=sorted(set(local_map) - set(remote_map)),
            only_remote=sorted(set(remote_map) - set(local_map)),
        )
    for name in sorted(local_map):
        path = marker_path.parent / name
        if path.is_symlink() or not path.is_file():
            raise _refuse(
                "adapter_download_verified_invalid",
                f"verified file {name!r} is missing locally.",
                file=name,
            )
        actual = str(hasher(path)).strip().lower()
        if actual != local_map[name]:
            raise _refuse(
                "adapter_download_verified_invalid",
                f"verified file {name!r} now hashes {actual!r}, not the recorded "
                f"{local_map[name]!r}.",
                file=name,
            )

    stage_logs = _assert_sha_map(
        marker.get("stage_logs"), label="stage_logs", marker_path=marker_path
    )
    document_logs = _assert_sha_map(
        remote_document.get("remote_stage_logs"),
        label="remote_stage_logs",
        marker_path=marker_path,
    )
    if stage_logs != document_logs:
        raise _refuse(
            "adapter_download_verified_invalid",
            "the stage log map recorded in the marker no longer equals "
            f"{REMOTE_SHA_FILENAME}; a stage-log map edit is refused.",
            path=str(remote_path),
        )
    if stage_logs:
        log_root = marker_path.parent / STAGE_LOGS_DIRNAME
        if log_root.is_symlink() or not log_root.is_dir():
            raise _refuse(
                "adapter_download_verified_invalid",
                f"the local stage log directory {log_root} is missing or is a symlink.",
                path=str(log_root),
            )
    for name in sorted(stage_logs):
        if not _LOG_NAME_RE.match(name):
            raise _refuse(
                "adapter_download_verified_invalid",
                f"the stage log map records {name!r}, which is not a single safe path "
                "component.",
                file=name,
            )
        path = marker_path.parent / STAGE_LOGS_DIRNAME / name
        if path.is_symlink() or not path.is_file():
            raise _refuse(
                "adapter_download_verified_invalid",
                f"verified stage log {name!r} is missing locally.",
                file=name,
            )
        actual = str(hasher(path)).strip().lower()
        if actual != stage_logs[name]:
            raise _refuse(
                "adapter_download_verified_invalid",
                f"verified stage log {name!r} now hashes {actual!r}, not the recorded "
                f"{stage_logs[name]!r}.",
                file=name,
            )


def _assert_realpath(ops: ConnectionOps, target: str, *, prefix: str) -> str:
    """Resolve target and prefix remotely and refuse any symlinked escape.

    Both sides are resolved, so a symlinked **base** (for example ``/home``)
    is accepted, while a symlinked component inside the prefix that escapes it
    is refused.
    """

    target_result = ops.execute(f"realpath -- {shlex.quote(target)}")
    ops.require_ok(target_result, what=f"realpath of {target!r}")
    resolved = target_result.stdout.strip().splitlines()
    resolved_target = resolved[0].strip() if resolved else ""

    prefix_result = ops.execute(f"realpath -m -- {shlex.quote(prefix)}")
    ops.require_ok(prefix_result, what=f"realpath -m of {prefix!r}")
    prefix_lines = prefix_result.stdout.strip().splitlines()
    canonical_prefix = prefix_lines[0].strip() if prefix_lines else ""

    expected = posixpath.join(
        canonical_prefix, posixpath.relpath(target, prefix)
    )
    if resolved_target != expected:
        raise _refuse(
            "adapter_realpath_mismatch",
            f"{target!r} resolves to {resolved_target!r}, not to the expected "
            f"{expected!r}; a symlinked component that escapes the staging prefix "
            "is never removed.",
            expected=expected,
            resolved=resolved_target,
            prefix=canonical_prefix,
        )
    return resolved_target


def _lock_probe_path(
    normalised: str, *, prefix: str, work_root: str
) -> str:
    """Return the active-lock sentinel path for a validated cleanup target."""

    root = posixpath.normpath(str(work_root))
    staging_prefix = posixpath.join(root, STAGING_PREFIXES[0])
    if prefix == staging_prefix:
        return posixpath.join(normalised, "lock")
    return posixpath.join(normalised, ".prep.lock")


def _assert_t1prep_target_shape(
    request: CleanupRequest, target: str, *, t1prep_prefix: str
) -> None:
    """Refuse anything but the exact per-session preparation directory.

    The only removable preparation target is
    ``<work>/fastsurfer/t1prep/<64-hex inventory_hash>/bids/<session_id>/anat/
    .fastsurfer_t1_prep`` for the **requesting** session.  The shared
    ``t1prep/<hash>``, ``.../bids`` and ``.../sub-X`` parents and another
    session's preparation directory are all refused, so one session's cleanup
    can never remove another session's data or a shared root.
    """

    session_id = str(request.session_id)
    relative = posixpath.relpath(target, t1prep_prefix)
    parts = relative.split("/")
    if len(parts) != 6:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} is not a per-session preparation directory; the only "
            "removable preparation target is "
            f"{t1prep_prefix}/<inventory_hash>/bids/<session_id>/anat/"
            f"{PREP_DIR_NAME}.",
            path=target,
            relative=relative,
        )
    digest, bids, subject, session, anat, marker_name = parts
    if not _SHA256_HEX_RE.match(digest):
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} does not carry a 64-character lowercase inventory hash.",
            path=target,
            inventory_hash=digest,
        )
    if bids != "bids" or anat != "anat" or marker_name != PREP_DIR_NAME:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} is not the {PREP_DIR_NAME!r} directory of one session's anat "
            "folder.",
            path=target,
        )
    if f"{subject}/{session}" != session_id:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} is the preparation directory of session "
            f"{subject}/{session!r}, not of the requesting session {session_id!r}; "
            "another session's preparation data is never removed.",
            path=target,
            session=session_id,
            target_session=f"{subject}/{session}",
        )
    expected_bids = posixpath.normpath(str(request.spec.remote.bids_root))
    if posixpath.join(t1prep_prefix, digest, "bids") != expected_bids:
        raise _refuse(
            "adapter_cleanup_target_refused",
            f"{target!r} belongs to the preparation inventory {digest!r}, which is not "
            f"the preparation BIDS root {expected_bids!r} of this spec.",
            path=target,
            inventory_hash=digest,
            expected_bids_root=expected_bids,
        )


def _validate_cleanup_target_shape(request: CleanupRequest, target: str) -> str:
    """Return the matched prefix after enforcing the exact removable shapes.

    Only two shapes are removable:

    * ``<work_root>/fastsurfer/staging/<spec.spec_hash>`` -- the run staging
      directory of **this** spec, which holds the staged scripts and the run
      lock of every session of the spec, so it requires every session of the
      spec to be idle;
    * the per-session ``.fastsurfer_t1_prep`` directory of the requesting
      session.

    Both the dry-run and the execute path call this, so a dry run reports the
    command it *would* run without ever running a remote command.
    """

    prefix = _matched_prefix(target, work_root=request.work_root, spec=request.spec)
    root = posixpath.normpath(str(request.work_root))
    staging_prefix = posixpath.join(root, STAGING_PREFIXES[0])
    t1prep_prefix = posixpath.join(root, STAGING_PREFIXES[1])
    if prefix == staging_prefix:
        expected = posixpath.join(staging_prefix, str(request.spec.spec_hash))
        if target != expected:
            raise _refuse(
                "adapter_cleanup_target_refused",
                f"{target!r} is not the run staging directory {expected!r} of this "
                "spec; the staged scripts of another spec are never removed.",
                path=target,
                expected=expected,
            )
        _assert_every_session_is_idle(request)
        return prefix
    if prefix == t1prep_prefix:
        _assert_t1prep_target_shape(request, target, t1prep_prefix=t1prep_prefix)
        return prefix
    raise _refuse(
        "adapter_cleanup_target_refused",
        f"{target!r} is not under a known staging prefix.",
        path=target,
    )


def _atomic_cleanup_command(*, probe_path: str, target: str) -> str:
    """Return the single compound remote command that tests and then removes.

    ``test ! -e <sentinel> && rm -rf -- <target>`` is evaluated by **one** remote
    shell invocation, so a lock created between the separate diagnostic probe
    and the removal can never be removed: the compound command fails as a whole.
    Both paths are ``shlex.quote``d.
    """

    return (
        f"test ! -e {shlex.quote(probe_path)} && rm -rf -- {shlex.quote(target)}"
    )


def cleanup_staging(connection: Any, request: CleanupRequest) -> CleanupResult:
    """Remove one staging or work-preparation directory after a verified download.

    Every gate runs before the destructive command is built: the typed approval
    token ``CLEANUP <cleanup_id>``, the cleanup approval id, a strictly validated
    canonical ``session_id``, a run state bound to this spec, a hash-verified
    ``DOWNLOAD_VERIFIED.json`` that is cross-checked against the spec, the
    session, the requested attempt, the remote hash manifest and the local
    files, a required idle session state (a missing or ``None`` state is
    refused), lexical confinement to one of the two exact removable shapes, and
    a ``realpath`` check that rejects any symlinked escape.
    The single compound command
    ``test ! -e <sentinel> && rm -rf -- <exact resolved dir>`` runs only after
    all of them pass, and the local marker moves to ``CLEANED`` only after that
    command succeeds.

    The execute path first probes the active-lock sentinel (``<target>/lock`` for
    the run staging directory, ``<target>/.prep.lock`` for a T1 preparation
    directory) with the diagnostic ``test ! -e <quoted path>`` after the
    ``realpath`` check; a non-zero probe -- including a transport or permission
    failure -- is refused with ``adapter_cleanup_lock_present`` and nothing is
    removed.  The removal itself is then the **atomic** compound command above,
    which re-tests the same sentinel inside the very shell invocation that would
    remove the directory: a lock acquired between the diagnostic probe and the
    removal makes the compound command exit non-zero, which is refused with
    ``adapter_cleanup_command_failed`` (exit code plus a stdout/stderr tail), the
    local ``CLEANED`` marker is never written and no separate ``rm -rf`` is ever
    run.  The remaining contract is the lock itself: ``submit_action`` creates
    ``<spec_hash>/lock`` with ``mkdir``, and the UI must offer cleanup only for
    an idle run and disable new submissions while it is offered (UI gate in
    stage 2b).

    ``dry_run=True`` runs every lexical, token, marker and session gate and
    returns the **exact** command string it would run -- the full compound
    command -- without executing any remote command at all and without making a
    single remote call; it does not probe remote locks.  Every real execution
    always probes after these dry-run gates.
    """

    hasher = request.hash_file or sha256_path
    expected_token = f"CLEANUP {request.cleanup_id}"
    if str(request.token or "").strip() != expected_token:
        raise _refuse(
            "adapter_cleanup_token_invalid",
            f"cleanup requires the typed token {expected_token!r}.",
            expected=expected_token,
            supplied=str(request.token or "").strip(),
        )
    if not str(request.approval_id or "").strip():
        raise _refuse(
            "adapter_cleanup_approval_missing",
            "cleanup requires an explicit cleanup approval id.",
        )

    session = _resolve_session(request.spec, request.session_id)
    session_id = session.session_id
    marker_path = Path(request.download_verified_path)
    marker = _load_marker(marker_path)
    _assert_marker_consistent(
        marker,
        marker_path=marker_path,
        spec=request.spec,
        attempt_id=request.attempt_id,
        session=session,
        session_id=session_id,
        hasher=hasher,
    )
    _assert_session_is_idle(request, session)

    normalised = posixpath.normpath(str(request.target))
    prefix = _validate_cleanup_target_shape(request, normalised)
    probe_path = _lock_probe_path(
        normalised, prefix=prefix, work_root=request.work_root
    )
    probe_command = "test ! -e " + shlex.quote(probe_path)
    command = _atomic_cleanup_command(probe_path=probe_path, target=normalised)
    if request.dry_run:
        return CleanupResult(
            cleanup_id=request.cleanup_id,
            target=normalised,
            command=command,
            marker_path=str(request.local_marker_path),
            dry_run=True,
        )

    ops = ConnectionOps(connection, timeout=request.timeout)
    _assert_realpath(ops, normalised, prefix=prefix)
    try:
        probe_result = ops.execute(probe_command)
    except TransportError as exc:
        raise _refuse(
            "adapter_cleanup_lock_present",
            f"the remote lock probe for {probe_path!r} could not be completed: "
            f"{exc}; cleanup is refused rather than removing a directory that "
            "may be locked by an active job.",
            probe_path=probe_path,
            probe_command=probe_command,
            exit_code=None,
            stderr_present=False,
            transport_error=str(exc),
        ) from exc
    if not probe_result.ok:
        stderr_text = str(probe_result.stderr or "")
        raise _refuse(
            "adapter_cleanup_lock_present",
            f"the remote lock probe {probe_path!r} reported the path exists or "
            f"could not verify its absence (exit status {probe_result.exit_code}); "
            "cleanup is refused rather than removing a locked directory.",
            probe_path=probe_path,
            probe_command=probe_command,
            exit_code=probe_result.exit_code,
            stderr_present=bool(stderr_text.strip()),
            stderr=stderr_text,
        )
    # One remote shell invocation re-tests the sentinel and only then removes:
    # a lock created after the diagnostic probe above makes this fail as a whole
    # and no separate ``rm -rf`` is ever run.
    result = ops.execute(command)
    if not result.ok:
        stdout_tail = str(result.stdout or "")[-2000:]
        stderr_tail = str(result.stderr or "")[-2000:]
        raise _refuse(
            "adapter_cleanup_command_failed",
            f"the atomic cleanup command exited with status {result.exit_code}; the "
            "lock sentinel is re-tested inside the same command, so a failure means "
            "nothing was removed and the local marker was not moved to CLEANED.",
            command=command,
            exit_code=result.exit_code,
            probe_path=probe_path,
            stdout_tail=stdout_tail,
            stderr_tail=stderr_tail,
            stderr_present=bool(stderr_tail.strip()),
        )

    local_marker = Path(request.local_marker_path)
    local_marker.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        local_marker,
        {
            "status": "CLEANED",
            "cleanup_id": request.cleanup_id,
            "target": normalised,
            "spec_hash": request.spec.spec_hash,
            "attempt_id": request.attempt_id,
            "session_id": session_id,
            "approval_id": str(request.approval_id).strip(),
            "command": command,
            "timestamp": str(request.now or "").strip(),
        },
    )
    return CleanupResult(
        cleanup_id=request.cleanup_id,
        target=normalised,
        command=command,
        marker_path=str(local_marker),
        marker_status="CLEANED",
        evidence=tuple(ops.evidence),
    )


def cleanup_work(connection: Any, request: CleanupRequest) -> CleanupResult:
    """Compatibility wrapper: legacy output-root cleanup is refused.

    The stage-2a shape is kept so an existing caller fails loudly instead of
    silently deleting a production directory.  Only a target inside a staging
    prefix is delegated to :func:`cleanup_staging`.
    """

    root = posixpath.normpath(str(request.work_root))
    allowed = [posixpath.join(root, prefix) for prefix in STAGING_PREFIXES]
    target = posixpath.normpath(str(request.target))
    if not any(target.startswith(prefix + "/") for prefix in allowed):
        raise _refuse(
            "adapter_cleanup_target_refused",
            "legacy cleanup of an attempt output directory is refused: this adapter "
            "only removes staging or work-preparation directories under "
            f"{allowed}.",
            path=target,
            allowed=allowed,
        )
    return cleanup_staging(connection, request)
