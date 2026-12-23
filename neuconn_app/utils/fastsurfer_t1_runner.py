"""T1 source upload, preparation script rendering and two-phase prep submission.

Stage 2b-i of the HPC-WORKFLOW lane.  Pure Python plus the stage-1 / stage-2a
modules; ``streamlit``, ``paramiko`` and ``utils.hpc`` are never imported, and
``subprocess`` is imported only inside :func:`check_script_syntax`.  An
:class:`~utils.fastsurfer_hpc_adapter.ConnectionOps` wraps a connection object
that the **caller** injects.

What this module owns
---------------------
* :func:`expand_remote_path` -- the single place that turns ``${base}/work``
  style configuration into an absolute remote path;
* :func:`upload_t1_sources` -- verified upload of the local T1w runs into the
  isolated per-inventory source copy, never into the original remote BIDS;
* :func:`render_t1_prep_slurm_script` -- a deterministic CPU-only SLURM script
  that acquires ``<prep_root>/.prep.lock``, installs an owner-only cleanup trap
  and then runs ``plan.commands``;
* the two-phase ``planned`` -> ``submitted`` / ``uncertain`` / ``voided``
  preparation state with an explicit ``prep_attempt_id``, operator
  reconciliation, evidence collection and stale-lock release.

Fail-closed rules
-----------------
* A remote source file that already exists with a **different** hash is never
  overwritten; a local source whose fresh hash differs from the approved hash is
  refused before the connection is touched at all.
* A dry run touches neither the connection nor the local filesystem.
* An ``sbatch`` whose outcome is non-zero, unparsable or lost to a transport
  error leaves the record ``uncertain`` and raises
  :class:`T1PrepReconciliationRequired`; nothing is resubmitted and nothing is
  voided.  Voiding is reserved for failures that provably happened **before**
  ``sbatch`` was issued, plus an explicit admin ``proven_absent`` decision.
* This module never runs ``rm -rf``: a preparation lock is released with
  ``rm`` on its single ``owner.json`` file and ``rmdir`` on the lock directory.
"""

from __future__ import annotations

import base64
import json
import os
import posixpath
import re
import shlex
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_approvals import (
    MIN_REASON_LENGTH,
    ServiceRefusal,
    hash_payload,
    refuse,
    resolve_admin_actor,
    utc_now_iso,
)
from .fastsurfer_hpc_adapter import (
    DEFAULT_SACCT_STARTTIME,
    SACCT_FORMAT,
    SQUEUE_COMMAND,
    ConnectionOps,
    normalize_result,
    parse_sacct_output,
    parse_squeue_output,
)
from .fastsurfer_spec import MEMORY_RE, PARTITION_RE, T1Input
from .fastsurfer_t1 import (
    PREP_DIR_NAME,
    PREP_WORK_PREFIX,
    T1PrepPlan,
    T1RunFile,
    prep_bids_root_for,
    sha256_path,
    verify_t1_prep_evidence,
)
from .paths import atomic_write_json, file_lock

__all__ = [
    "T1_PREP_STATE_SCHEMA_VERSION",
    "T1_PREP_PHASES",
    "T1_UPLOAD_STATUSES",
    "BASE64_CHUNK_BYTES",
    "DEFAULT_MAX_FILE_BYTES",
    "T1PrepReconciliationRequired",
    "T1UploadItem",
    "T1UploadReport",
    "T1PrepSubmissionOutcome",
    "T1PrepReconcileOutcome",
    "T1EvidenceResult",
    "expand_remote_path",
    "source_bids_root_for",
    "t1_prep_job_name",
    "upload_t1_sources",
    "render_t1_prep_slurm_script",
    "check_script_syntax",
    "default_prep_state_path",
    "load_t1_prep_state",
    "save_t1_prep_state",
    "parse_sbatch_job_id",
    "submit_t1_prep",
    "reconcile_t1_prep",
    "collect_and_verify_t1_evidence",
    "save_verified_t1_bundle",
    "load_verified_t1_bundle",
    "release_stale_prep_lock",
]

#: Schema version of the local T1 preparation state document.
T1_PREP_STATE_SCHEMA_VERSION = 1

#: The phases a preparation record may carry.
T1_PREP_PHASES: Tuple[str, ...] = ("planned", "submitted", "uncertain", "voided")

#: The statuses one upload entry may carry.
T1_UPLOAD_STATUSES: Tuple[str, ...] = (
    "uploaded",
    "already_present_verified",
    "dry_run",
)

#: Default preflight cap for one uploaded source file (512 MiB).
DEFAULT_MAX_FILE_BYTES = 512 * 1024 * 1024

#: Raw bytes per base64 chunk.  32 KiB of raw bytes becomes ~43.7 KiB of base64,
#: which stays far below the Linux per-argument limit (``MAX_ARG_STRLEN``,
#: 128 KiB) even after shell quoting.
BASE64_CHUNK_BYTES = 32 * 1024

_REF_RE = re.compile(r"\$\{(\w+)\}")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ATTEMPT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:@/-]+$")
_MODULE_RE = re.compile(r"^[A-Za-z0-9_.+/-]+$")
_UMASK_RE = re.compile(r"^[0-7]{3,4}$")
_TIME_RE = re.compile(r"^(?:\d+-)?\d+:[0-5]\d:[0-5]\d$")
_SBATCH_LINE_RE = re.compile(r"^\s*Submitted batch job (?P<job>\d+)\s*$")
_SHA256_LINE_RE = re.compile(r"^(?P<sha>[0-9a-f]{64})[ \t]+(?P<name>.+)$")
_STARTTIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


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


def _require_remote_path(value: Any, *, label: str) -> str:
    """Return an absolute, normalised POSIX path with no traversal segment."""

    text = _text(value)
    if not text:
        raise refuse("remote_path_unresolved", f"{label} is required.", label=label)
    if any(token in text for token in ("\x00", "\n", "\r", "\t", " ", "'", '"')):
        raise refuse(
            "remote_path_unresolved",
            f"{label} must not contain whitespace, quotes or control characters.",
            label=label,
            value=text,
        )
    if not text.startswith("/"):
        raise refuse(
            "remote_path_unresolved",
            f"{label} must be an absolute POSIX path (got {text!r}).",
            label=label,
            value=text,
        )
    if ".." in text.split("/"):
        raise refuse(
            "remote_path_unresolved",
            f"{label} must not contain a '..' traversal segment.",
            label=label,
            value=text,
        )
    normalised = posixpath.normpath(text)
    if ".." in normalised.split("/"):
        raise refuse(
            "remote_path_unresolved",
            f"{label} must not contain a '..' traversal segment.",
            label=label,
            value=text,
        )
    return normalised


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


def _require_label(value: Any, *, label: str) -> str:
    from .fastsurfer_spec import normalize_session_label, normalize_subject_label

    text = _text(value)
    if not text:
        raise refuse("service_input_invalid", f"{label} is required.", label=label)
    if label.startswith("session"):
        text = normalize_session_label(text)
    elif label.startswith("subject"):
        text = normalize_subject_label(text)
    if not _LABEL_RE.match(text) or ".." in text:
        raise refuse(
            "service_input_invalid",
            f"{label} {text!r} must match {_LABEL_RE.pattern}.",
            label=label,
            value=text,
        )
    return text


def _require_positive_int(value: Any, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise refuse(
            "service_input_invalid",
            f"{label} must be an integer, not {type(value).__name__}.",
            label=label,
            value=str(value),
        )
    if value <= 0:
        raise refuse(
            "service_input_invalid", f"{label} must be positive (got {value}).", label=label
        )
    return value


def _safe_token(value: Any, *, label: str) -> str:
    text = _text(value)
    if not text or not _SAFE_TOKEN_RE.match(text):
        raise refuse(
            "service_input_invalid",
            f"{label} {value!r} is not a safe token; it is never interpolated into a "
            "command.",
            label=label,
            value=str(value),
        )
    return text


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:  # pragma: no cover - best effort on exotic file systems
        pass


# ---------------------------------------------------------------------------
# Remote path expansion
# ---------------------------------------------------------------------------


def expand_remote_path(config: Mapping[str, Any], value: Any) -> str:
    """Expand ``${ref}`` references of ``hpc.remote_paths`` into an absolute path.

    References are resolved against ``hpc.remote_paths`` first and then against
    ``project_root``; ``~`` and environment variables are expanded last.  A value
    that is still unresolved, relative or traversal-bearing is refused, so a raw
    ``"${base}/work"`` can never reach a remote function.
    """

    settings = _require_mapping(config, label="config")
    text = _text(value)
    if not text:
        raise refuse("remote_path_unresolved", "a remote path value is required.")

    context: Dict[str, str] = {}
    hpc = settings.get("hpc")
    remote = hpc.get("remote_paths") if isinstance(hpc, Mapping) else None
    if isinstance(remote, Mapping):
        for key, item in remote.items():
            if isinstance(item, str):
                context[str(key)] = item
    root_value = settings.get("project_root")
    if isinstance(root_value, str) and root_value:
        context["project_root"] = root_value

    for _ in range(10):
        replaced = _REF_RE.sub(
            lambda match: context.get(match.group(1), match.group(0)), text
        )
        if replaced == text:
            break
        text = replaced
    text = os.path.expandvars(os.path.expanduser(text))
    if "${" in text:
        raise refuse(
            "remote_path_unresolved",
            f"the remote path still contains an unresolved reference ({text!r}).",
            value=text,
        )
    return _require_remote_path(text, label="remote path")


def source_bids_root_for(*, work_root: str, inventory_hash: str) -> str:
    """The isolated **source** copy of one inventory, disjoint from the work copy."""

    root = _require_remote_path(work_root, label="work_root")
    digest = _require_sha256(inventory_hash, label="inventory_hash")
    prep_bids = prep_bids_root_for(work_root=root, inventory_hash=digest)
    candidate = posixpath.join(root, PREP_WORK_PREFIX, "t1prep", digest, "source_bids")
    prefix = posixpath.join(root, PREP_WORK_PREFIX, "t1prep") + "/"
    if not candidate.startswith(prefix):
        raise refuse(
            "t1_prep_path_refused",
            f"the source copy {candidate!r} is not under {prefix!r}.",
            path=candidate,
            required_prefix=prefix,
        )
    if (
        candidate == prep_bids
        or candidate.startswith(prep_bids + "/")
        or prep_bids.startswith(candidate + "/")
    ):
        raise refuse(
            "t1_prep_path_refused",
            "the source copy and the preparation work copy must be disjoint.",
            source_bids_root=candidate,
            prep_bids_root=prep_bids,
        )
    return candidate


def t1_prep_job_name(plan: T1PrepPlan, prep_attempt_id: str) -> str:
    """The unique remote job name of one preparation attempt."""

    if not isinstance(plan, T1PrepPlan):
        raise refuse(
            "service_input_invalid",
            f"plan must be a T1PrepPlan, not {type(plan).__name__}.",
        )
    attempt = _text(prep_attempt_id)
    if not attempt or not _ATTEMPT_RE.match(attempt) or ".." in attempt:
        raise refuse(
            "service_input_invalid",
            f"prep_attempt_id {prep_attempt_id!r} must match {_ATTEMPT_RE.pattern} and "
            "must not contain '..'.",
            prep_attempt_id=str(prep_attempt_id),
        )
    name = f"fs_t1p_{plan.plan_hash[:12]}_{attempt}"
    if len(name) > 128 or not _LABEL_RE.match(name):
        raise refuse(
            "service_input_invalid",
            f"the derived job name {name!r} is not a safe SLURM job name.",
            job_name=name,
        )
    return name


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1UploadItem:
    """One session whose T1w runs must be present in the remote source copy."""

    subject: str
    session: str
    runs: Tuple[T1RunFile, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "runs", tuple(self.runs))

    @property
    def session_id(self) -> str:
        return f"{self.subject}/{self.session}"


@dataclass(frozen=True)
class T1UploadReport:
    """The outcome of one verified source upload."""

    source_bids_root: str
    entries: Tuple[Dict[str, Any], ...] = ()
    remote_sha_verified: bool = False
    evidence: Tuple[Dict[str, Any], ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_bids_root": self.source_bids_root,
            "entries": [dict(item) for item in self.entries],
            "remote_sha_verified": self.remote_sha_verified,
            "evidence": [dict(item) for item in self.evidence],
        }


def _run_fields(run: Any, *, subject: str, session: str, label: str) -> Tuple[str, str, str]:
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
            f"{label}.relative_path must be a relative POSIX path under {prefix!r}.",
            label=label,
            value=path_text,
            required_prefix=prefix,
        )
    digest = _require_sha256(sha256, label=f"{label}.sha256")
    return run_id_text, path_text, digest


def _parse_sha256_lines(stdout: str, *, wanted: Sequence[str]) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for line in str(stdout).splitlines():
        text = line.strip()
        if not text:
            continue
        match = _SHA256_LINE_RE.match(text)
        if not match:
            raise refuse(
                "t1_remote_hash_unparsable",
                f"sha256sum produced the unparsable line {text!r}.",
                line=text,
            )
        found[match.group("name").strip()] = match.group("sha").lower()
    missing = [path for path in wanted if path not in found]
    if missing:
        raise refuse(
            "t1_remote_hash_missing",
            f"sha256sum reported no digest for {missing}.",
            missing=missing,
        )
    return found


def upload_t1_sources(
    connection: Any,
    *,
    local_bids_root: Any,
    items: Sequence[T1UploadItem],
    work_root: str,
    source_bids_root: str,
    protected_bids_root: str = "",
    timeout: int = 60,
    dry_run: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> T1UploadReport:
    """Upload the approved local T1w runs into the isolated remote source copy.

    **Every** local check -- containment under the local BIDS root, existence,
    a non-empty size, the ``max_file_bytes`` preflight cap and a fresh SHA-256
    equal to the approved hash -- runs for **every** item before the connection
    is touched at all, so a too-large or tampered file in the last item cannot
    leave a partially uploaded batch behind.  A dry run returns the plan and
    makes zero connection calls.
    """

    root = _require_remote_path(work_root, label="work_root")
    source_root = _require_remote_path(source_bids_root, label="source_bids_root")
    t1prep_prefix = posixpath.join(root, PREP_WORK_PREFIX, "t1prep")
    if not source_root.startswith(t1prep_prefix + "/"):
        raise refuse(
            "t1_source_root_refused",
            f"the source copy {source_root!r} must live strictly inside "
            f"{t1prep_prefix!r}.",
            source_bids_root=source_root,
            required_prefix=t1prep_prefix,
        )
    protected = _text(protected_bids_root)
    if protected:
        protected_norm = _require_remote_path(protected, label="protected_bids_root")
        if source_root == protected_norm or source_root.startswith(
            protected_norm.rstrip("/") + "/"
        ):
            raise refuse(
                "t1_source_root_refused",
                "the source copy must never be the original remote BIDS root.",
                source_bids_root=source_root,
                protected_bids_root=protected_norm,
            )
    if isinstance(items, (str, bytes)) or not isinstance(items, Sequence):
        raise refuse("service_input_invalid", "items must be a sequence of T1UploadItem.")
    local_root = Path(local_bids_root)
    if not local_root.is_dir():
        raise refuse(
            "service_input_invalid",
            f"the local BIDS root {local_root} does not exist.",
            path=str(local_root),
        )
    resolved_local_root = local_root.resolve()
    if isinstance(max_file_bytes, bool) or not isinstance(max_file_bytes, int):
        raise refuse(
            "service_input_invalid",
            "max_file_bytes must be an integer, not "
            f"{type(max_file_bytes).__name__}.",
            value=str(max_file_bytes),
        )
    if max_file_bytes <= 0:
        raise refuse(
            "service_input_invalid",
            f"max_file_bytes must be positive (got {max_file_bytes}).",
            value=max_file_bytes,
        )

    planned: List[Dict[str, Any]] = []
    for item_index, item in enumerate(items):
        if not isinstance(item, T1UploadItem):
            raise refuse(
                "service_input_invalid",
                f"items[{item_index}] must be a T1UploadItem, not "
                f"{type(item).__name__}.",
            )
        subject = _require_label(item.subject, label="subject")
        session = _require_label(item.session, label="session")
        if not item.runs:
            raise refuse(
                "service_input_invalid",
                f"item {item_index} ({subject}/{session}) names no T1w run.",
                session=f"{subject}/{session}",
            )
        for run_index, run in enumerate(item.runs):
            run_id, relative_path, digest = _run_fields(
                run,
                subject=subject,
                session=session,
                label=f"items[{item_index}].runs[{run_index}]",
            )
            local_path = local_root / relative_path
            try:
                resolved = local_path.resolve()
                resolved.relative_to(resolved_local_root)
            except (OSError, ValueError) as exc:
                raise refuse(
                    "t1_source_local_path_refused",
                    f"the local source {relative_path!r} resolves outside the local "
                    f"BIDS root {local_root}.",
                    relative_path=relative_path,
                ) from exc
            if not resolved.is_file():
                raise refuse(
                    "t1_source_local_missing",
                    f"the local source {relative_path!r} does not exist.",
                    relative_path=relative_path,
                )
            size = resolved.stat().st_size
            if size <= 0:
                raise refuse(
                    "t1_source_local_empty",
                    f"the local source {relative_path!r} is {size} bytes; an empty "
                    "T1w file is never uploaded.",
                    relative_path=relative_path,
                    size_bytes=size,
                )
            if size > max_file_bytes:
                raise refuse(
                    "t1_source_too_large",
                    f"the local source {relative_path!r} is {size} bytes, above the "
                    f"{max_file_bytes} byte preflight cap; nothing was uploaded.",
                    relative_path=relative_path,
                    size_bytes=size,
                    max_file_bytes=max_file_bytes,
                )
            actual = sha256_path(resolved).lower()
            if actual != digest:
                raise refuse(
                    "t1_source_local_hash_mismatch",
                    f"the local source {relative_path!r} hashes {actual!r}, not the "
                    f"approved {digest!r}; nothing was uploaded.",
                    relative_path=relative_path,
                    expected=digest,
                    actual=actual,
                )
            remote_target = posixpath.normpath(posixpath.join(source_root, relative_path))
            if not remote_target.startswith(source_root.rstrip("/") + "/"):
                raise refuse(
                    "t1_source_root_refused",
                    f"the remote target {remote_target!r} escapes the source copy.",
                    remote_path=remote_target,
                    source_bids_root=source_root,
                )
            planned.append(
                {
                    "session_id": f"{subject}/{session}",
                    "run_id": run_id,
                    "relative_path": relative_path,
                    "remote_path": remote_target,
                    "sha256": digest,
                    "size_bytes": size,
                    "local_path": resolved,
                }
            )

    if dry_run:
        return T1UploadReport(
            source_bids_root=source_root,
            entries=tuple(
                {
                    "session_id": item["session_id"],
                    "relative_path": item["relative_path"],
                    "remote_path": item["remote_path"],
                    "sha256": item["sha256"],
                    "size_bytes": item["size_bytes"],
                    "status": "dry_run",
                }
                for item in planned
            ),
            remote_sha_verified=False,
            evidence=(),
        )

    ops = ConnectionOps(connection, timeout=timeout)
    entries: List[Dict[str, Any]] = []
    evidence: List[Dict[str, Any]] = []
    verified_all = True

    for item in planned:
        target = item["remote_path"]
        expected = item["sha256"]
        quoted_target = shlex.quote(target)
        probe = ops.execute("test -f " + quoted_target)
        if probe.exit_code == 0:
            exists = True
        elif probe.exit_code == 1 and not probe.stderr.strip():
            exists = False
        else:
            ops.require_ok(probe, what=f"probing the remote source {target!r}")

        if exists:
            result = ops.execute("sha256sum -- " + quoted_target)
            ops.require_ok(result, what=f"sha256sum of {target!r}")
            remote = _parse_sha256_lines(result.stdout, wanted=(target,))
            if remote[target] != expected:
                raise refuse(
                    "adapter_upload_hash_conflict",
                    f"the remote source {target!r} already exists and hashes "
                    f"{remote[target]!r}, not the approved {expected!r}; an existing "
                    "remote source file is never overwritten.",
                    remote_path=target,
                    expected=expected,
                    actual=remote[target],
                )
            entries.append(
                {
                    "session_id": item["session_id"],
                    "relative_path": item["relative_path"],
                    "remote_path": target,
                    "sha256": expected,
                    "size_bytes": item["size_bytes"],
                    "status": "already_present_verified",
                }
            )
            continue

        tmp_path = f"{target}.uploading-{uuid.uuid4().hex}"
        if not tmp_path.startswith(source_root.rstrip("/") + "/"):
            raise refuse(
                "t1_source_root_refused",
                "the temporary upload path escapes the source copy.",
                remote_path=tmp_path,
            )
        quoted_tmp = shlex.quote(tmp_path)
        parent = posixpath.dirname(target)
        uploader = getattr(connection, "upload_file", None)
        if callable(uploader):
            ops.mkdir_p(parent, operation="create t1 source directory")
            try:
                uploader(str(item["local_path"]), tmp_path)
            except Exception as exc:  # noqa: BLE001 - surfaced as a refusal
                ops.execute("rm -f -- " + quoted_tmp)
                raise refuse(
                    "t1_upload_transport_failed",
                    f"the connection's upload_file failed for {target!r}: {exc}.",
                    remote_path=target,
                ) from exc
            evidence.append(
                {
                    "operation": "upload_file",
                    "remote_path": target,
                    "bytes": item["size_bytes"],
                }
            )
        else:
            ops.mkdir_p(parent, operation="create t1 source directory")
            chunks: List[bytes] = []
            with open(item["local_path"], "rb") as handle:
                while True:
                    chunk = handle.read(BASE64_CHUNK_BYTES)
                    if not chunk:
                        break
                    chunks.append(chunk)
            total = len(chunks)
            for index, chunk in enumerate(chunks):
                encoded = base64.b64encode(chunk).decode("ascii")
                redirect = ">" if index == 0 else ">>"
                command = (
                    f"printf '%s' {shlex.quote(encoded)} | base64 -d {redirect} "
                    f"{quoted_tmp}"
                )
                try:
                    raw = connection.execute(command, timeout=timeout)
                except Exception as exc:  # noqa: BLE001 - surfaced as a refusal
                    ops.execute("rm -f -- " + quoted_tmp)
                    raise refuse(
                        "t1_upload_transport_failed",
                        f"the base64 upload chunk {index + 1}/{total} failed: {exc}.",
                        remote_path=target,
                        chunk=index,
                    ) from exc
                result = normalize_result(command, raw)
                if result.exit_code != 0:
                    ops.execute("rm -f -- " + quoted_tmp)
                    raise refuse(
                        "t1_upload_transport_failed",
                        f"the base64 upload chunk {index + 1}/{total} exited with "
                        f"status {result.exit_code}.",
                        remote_path=target,
                        chunk=index,
                        exit_code=result.exit_code,
                    )
                evidence.append(
                    {
                        "operation": "base64_chunk",
                        "remote_path": target,
                        "chunk": index,
                        "chunks": total,
                        "bytes": len(chunk),
                        "b64_len": len(encoded),
                    }
                )

        result = ops.execute("sha256sum -- " + quoted_tmp)
        ops.require_ok(result, what=f"sha256sum of the temporary upload {tmp_path!r}")
        temporary = _parse_sha256_lines(result.stdout, wanted=(tmp_path,))
        if temporary[tmp_path] != expected:
            ops.execute("rm -f -- " + quoted_tmp)
            raise refuse(
                "t1_upload_hash_mismatch",
                f"the uploaded temporary file hashed {temporary[tmp_path]!r}, not the "
                f"approved {expected!r}; the final target was never created.",
                remote_path=target,
                expected=expected,
                actual=temporary[tmp_path],
            )
        move = ops.execute(f"mv -- {quoted_tmp} {quoted_target}")
        ops.require_ok(move, what=f"the atomic rename of {target!r}")
        final = ops.remote_sha256(target, operation="verify uploaded t1 source")
        if final.lower() != expected:
            verified_all = False
            raise refuse(
                "t1_upload_hash_mismatch",
                f"the final remote source {target!r} hashed {final!r}, not the approved "
                f"{expected!r}.",
                remote_path=target,
                expected=expected,
                actual=final,
            )
        entries.append(
            {
                "session_id": item["session_id"],
                "relative_path": item["relative_path"],
                "remote_path": target,
                "sha256": expected,
                "size_bytes": item["size_bytes"],
                "status": "uploaded",
            }
        )

    return T1UploadReport(
        source_bids_root=source_root,
        entries=tuple(entries),
        remote_sha_verified=verified_all,
        evidence=tuple(evidence),
    )


# ---------------------------------------------------------------------------
# Script rendering
# ---------------------------------------------------------------------------


def _cpu_partition(config: Mapping[str, Any]) -> str:
    hpc = config.get("hpc")
    resources = hpc.get("resources") if isinstance(hpc, Mapping) else None
    if not isinstance(resources, Mapping):
        raise refuse(
            "t1_prep_cpu_partition_unavailable",
            "hpc.resources is not configured, so no CPU partition can be selected.",
        )
    cpu_parts = resources.get("cpu_partitions")
    if isinstance(cpu_parts, str):
        cpu_parts = [part.strip() for part in cpu_parts.split(",")]
    if not isinstance(cpu_parts, Sequence) or isinstance(cpu_parts, (str, bytes)):
        raise refuse(
            "t1_prep_cpu_partition_unavailable",
            "hpc.resources.cpu_partitions is not a list of partitions.",
        )
    allowed_raw = resources.get("allowed_partitions")
    if isinstance(allowed_raw, str):
        allowed_raw = [part.strip() for part in allowed_raw.split(",")]
    allowed = (
        {str(item).strip() for item in allowed_raw}
        if isinstance(allowed_raw, Sequence) and not isinstance(allowed_raw, (str, bytes))
        else set()
    )
    for candidate in cpu_parts:
        name = _text(candidate)
        if not name or "," in name or not PARTITION_RE.match(name):
            continue
        if allowed and name not in allowed:
            continue
        return name
    raise refuse(
        "t1_prep_cpu_partition_unavailable",
        "no configured CPU partition is both allowed and well formed; a preparation "
        "job is never submitted without a single valid CPU partition.",
        cpu_partitions=[_text(item) for item in cpu_parts],
        allowed_partitions=sorted(allowed),
    )


def _slurm_account(config: Mapping[str, Any]) -> Tuple[str, str]:
    hpc = config.get("hpc")
    slurm = hpc.get("slurm") if isinstance(hpc, Mapping) else None
    if not isinstance(slurm, Mapping):
        raise refuse(
            "service_input_invalid", "hpc.slurm is not configured.", key="hpc.slurm"
        )
    account = _text(slurm.get("account"))
    group = _text(slurm.get("file_group")) or account
    for label, value in (("hpc.slurm.account", account), ("hpc.slurm.file_group", group)):
        if not value:
            raise refuse(
                "service_input_invalid", f"{label} is required.", key=label
            )
        if any(
            token in value
            for token in (" ", "\t", "\n", "\r", ";", "&", "|", "$", "`", "'", '"')
        ):
            raise refuse(
                "service_input_invalid",
                f"{label} must be a single safe token.",
                key=label,
                value=value,
            )
    return account, group


def render_t1_prep_slurm_script(
    *,
    config: Mapping[str, Any],
    plan: T1PrepPlan,
    work_root: str,
    job_name: str = "",
    cpus: int = 2,
    memory: str = "8G",
    time_limit: str = "00:30:00",
) -> str:
    """Render the deterministic CPU-only SLURM preparation script.

    The rendered text contains no timestamp and no random token, so identical
    arguments always produce an identical ``script_sha256``.
    """

    settings = _require_mapping(config, label="config")
    if not isinstance(plan, T1PrepPlan):
        raise refuse(
            "service_input_invalid",
            f"plan must be a T1PrepPlan, not {type(plan).__name__}.",
        )
    root = _require_remote_path(work_root, label="work_root")
    cpus_value = _require_positive_int(cpus, label="cpus")
    memory_text = _text(memory)
    if not MEMORY_RE.match(memory_text):
        raise refuse(
            "service_input_invalid",
            f"memory {memory!r} must match {MEMORY_RE.pattern}.",
            value=str(memory),
        )
    time_text = _text(time_limit)
    if not _TIME_RE.match(time_text):
        raise refuse(
            "service_input_invalid",
            f"time_limit {time_limit!r} must match {_TIME_RE.pattern}.",
            value=str(time_limit),
        )
    account, _group = _slurm_account(settings)
    partition = _cpu_partition(settings)
    hpc = settings.get("hpc")
    slurm = hpc.get("slurm") if isinstance(hpc, Mapping) else {}
    umask = _text(slurm.get("umask")) if isinstance(slurm, Mapping) else ""
    if umask and not _UMASK_RE.match(umask):
        raise refuse(
            "service_input_invalid",
            f"hpc.slurm.umask {umask!r} must match {_UMASK_RE.pattern}.",
            value=umask,
        )

    prep_root = _require_remote_path(plan.prep_root, label="plan.prep_root")
    source_root = _require_remote_path(plan.source_bids_root, label="plan.source_bids_root")
    t1prep_prefix = posixpath.join(root, PREP_WORK_PREFIX, "t1prep")
    if not prep_root.startswith(t1prep_prefix + "/"):
        raise refuse(
            "t1_prep_path_refused",
            f"the preparation root {prep_root!r} is not under {t1prep_prefix!r}.",
            prep_root=prep_root,
            required_prefix=t1prep_prefix,
        )
    if prep_root == source_root or prep_root.startswith(source_root.rstrip("/") + "/"):
        raise refuse(
            "t1_prep_path_refused",
            "the preparation root resolves inside the read-only source BIDS root.",
            prep_root=prep_root,
            source_bids_root=source_root,
        )
    module = _text(plan.tool_module)
    if (
        not module
        or not _MODULE_RE.match(module)
        or ".." in module
        or module.startswith("-")
    ):
        raise refuse(
            "service_input_invalid",
            f"the preparation tool module {module!r} is not a safe module name.",
            module=module,
        )
    name = _text(job_name) or t1_prep_job_name(plan, "p01")
    if not _LABEL_RE.match(name) or ".." in name or len(name) > 128:
        raise refuse(
            "service_input_invalid",
            f"the job name {name!r} is not a safe SLURM job name.",
            job_name=name,
        )
    for command in plan.commands:
        if "\n" in command or "\r" in command:
            raise refuse(
                "service_input_invalid",
                "a plan command contains a newline; the renderer never mangles a "
                "multi-line command.",
            )

    logs_dir = posixpath.join(prep_root, "logs")
    lock_dir = posixpath.join(prep_root, ".prep.lock")
    marker = posixpath.join(prep_root, "PREP_COMPLETE")
    owner_document = json.dumps(
        {
            "owner_token": plan.plan_hash,
            "plan_hash": plan.plan_hash,
            "job_name": name,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    if "'" in owner_document:
        raise refuse(
            "service_input_invalid",
            "the lock owner document is not single-quote safe.",
        )

    lines: List[str] = [
        "#!/bin/bash",
        f"#SBATCH --job-name={name}",
        f"#SBATCH --account={account}",
        f"#SBATCH --partition={partition}",
        "#SBATCH --nodes=1",
        "#SBATCH --ntasks=1",
        f"#SBATCH --cpus-per-task={cpus_value}",
        f"#SBATCH --mem={memory_text}",
        f"#SBATCH --time={time_text}",
        f"#SBATCH --output={logs_dir}/slurm-%j.out",
        f"#SBATCH --error={logs_dir}/slurm-%j.err",
        "set -euo pipefail",
    ]
    if umask:
        lines.append(f"umask {umask}")
    lines.extend(
        [
            f"PREP_ROOT={shlex.quote(prep_root)}",
            'GUARD_PATH="$(realpath -m -- "$PREP_ROOT")"',
            f'GUARD_T1PREP_PREFIX="$(realpath -m -- {shlex.quote(t1prep_prefix)})"',
            f'GUARD_SOURCE_ROOT="$(realpath -m -- {shlex.quote(source_root)})"',
            'case "$GUARD_PATH" in',
            '    "$GUARD_T1PREP_PREFIX"/*) ;;',
            (
                '    *) echo "[fastsurfer-t1prep] ERROR: the preparation root resolves '
                'outside $GUARD_T1PREP_PREFIX." >&2; exit 1 ;;'
            ),
            "esac",
            'case "$GUARD_PATH" in',
            '    "$GUARD_SOURCE_ROOT"|"$GUARD_SOURCE_ROOT"/*)',
            (
                '        echo "[fastsurfer-t1prep] ERROR: the preparation root resolves '
                'inside the read-only source BIDS root $GUARD_SOURCE_ROOT." >&2; exit 1 ;;'
            ),
            "esac",
            "if [ -f /etc/profile.d/modules.sh ]; then",
            "    . /etc/profile.d/modules.sh",
            "fi",
            "if ! type module >/dev/null 2>&1; then",
            (
                '    echo "[fastsurfer-t1prep] ERROR: the environment module system is '
                'not available." >&2'
            ),
            "    exit 1",
            "fi",
            f"module load {shlex.quote(module)}",
            f"mkdir -p -- {shlex.quote(logs_dir)}",
            f"LOCK_DIR={shlex.quote(lock_dir)}",
            'OWNER_FILE="$LOCK_DIR/owner.json"',
            'if ! mkdir -- "$LOCK_DIR" 2>/dev/null; then',
            (
                '    echo "[fastsurfer-t1prep] ERROR: the preparation lock $LOCK_DIR is '
                'already held; nothing was removed." >&2'
            ),
            "    exit 1",
            "fi",
            (
                "trap '_rc=$?; rm -f -- \"$OWNER_FILE\" >/dev/null 2>&1 || true; "
                'rmdir -- "$LOCK_DIR" >/dev/null 2>&1 || true; exit $_rc\' EXIT'
            ),
            "trap 'exit 130' INT",
            "trap 'exit 143' TERM",
            f"printf '%s\\n' {shlex.quote(owner_document)} > \"$OWNER_FILE\"",
            (
                "if ! command -v flirt >/dev/null 2>&1 "
                "|| ! command -v fslmerge >/dev/null 2>&1 "
                "|| ! command -v fslmaths >/dev/null 2>&1; then"
            ),
            (
                '    echo "[fastsurfer-t1prep] ERROR: flirt, fslmerge and fslmaths are '
                'required." >&2'
            ),
            "    exit 1",
            "fi",
        ]
    )
    lines.extend(plan.commands)
    lines.append(f"printf 'PREP_COMPLETE\\n' > {shlex.quote(marker)}")
    lines.append("")
    return "\n".join(lines)


def check_script_syntax(script: str) -> bool:
    """Run ``bash -n`` over *script*; ``subprocess`` is imported only here."""

    import subprocess  # noqa: PLC0415 - deliberately local

    result = subprocess.run(
        ["bash", "-n"],
        input=str(script),
        text=True,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


# ---------------------------------------------------------------------------
# Preparation state
# ---------------------------------------------------------------------------


def default_prep_state_path(project: Any, inventory_hash: str) -> Path:
    """The default local preparation-state path of one inventory."""

    root = getattr(project, "root", None)
    if not root:
        raise refuse(
            "service_input_invalid",
            "the project exposes no root, so no preparation state path can be derived.",
        )
    digest = _require_sha256(inventory_hash, label="inventory_hash")
    base = Path(root) / ".neuconn" / "fastsurfer" / "t1prep"
    candidate = base / digest / "state.json"
    try:
        candidate.resolve().relative_to(base.resolve())
    except (OSError, ValueError) as exc:  # pragma: no cover - defensive
        raise refuse(
            "service_input_invalid",
            "the derived preparation state path escapes its root.",
            path=str(candidate),
        ) from exc
    return candidate


def _empty_state() -> Dict[str, Any]:
    document: Dict[str, Any] = {
        "schema_version": T1_PREP_STATE_SCHEMA_VERSION,
        "records": {},
    }
    document["state_hash"] = hash_payload(document)
    return document


def _validate_state(
    document: Any, *, path: Path, verify_hash: bool = True
) -> Dict[str, Any]:
    if not isinstance(document, Mapping):
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} is not a JSON object.",
            path=str(path),
        )
    if document.get("schema_version") != T1_PREP_STATE_SCHEMA_VERSION:
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} declares schema version "
            f"{document.get('schema_version')!r}, expected "
            f"{T1_PREP_STATE_SCHEMA_VERSION}.",
            path=str(path),
        )
    records = document.get("records")
    if not isinstance(records, Mapping):
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} carries no records mapping.",
            path=str(path),
        )
    for key, record in records.items():
        if not isinstance(key, str) or not isinstance(record, Mapping):
            raise refuse(
                "t1_prep_state_invalid",
                f"the preparation state at {path} carries a malformed record.",
                path=str(path),
                record_key=str(key),
            )
        if _text(record.get("phase")) not in T1_PREP_PHASES:
            raise refuse(
                "t1_prep_state_invalid",
                f"record {key!r} declares the unknown phase "
                f"{record.get('phase')!r}.",
                record_key=key,
            )
    payload = {key: value for key, value in document.items() if key != "state_hash"}
    recomputed = hash_payload(payload)
    recorded = _text(document.get("state_hash"))
    if verify_hash and recorded and recorded != recomputed:
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} was modified: the recorded state hash "
            "does not match the recomputed one.",
            path=str(path),
            recorded=recorded,
            recomputed=recomputed,
        )
    result = dict(payload)
    result["state_hash"] = recomputed
    return result


def load_t1_prep_state(state_path: Any) -> Dict[str, Any]:
    """Read and verify the preparation state; an absent file is an empty state."""

    path = Path(state_path)
    if not path.exists():
        return _empty_state()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} could not be read: {exc}.",
            path=str(path),
        ) from exc
    try:
        document = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise refuse(
            "t1_prep_state_invalid",
            f"the preparation state at {path} is not valid JSON: {exc}.",
            path=str(path),
        ) from exc
    return _validate_state(document, path=path)


def _write_state_locked(
    path: Path, document: Mapping[str, Any], expected_state_hash: str
) -> str:
    """Compare-and-swap one state document; the state lock must be held."""

    current = load_t1_prep_state(path)
    current_hash = current["state_hash"] if path.exists() else ""
    if current_hash != _text(expected_state_hash):
        raise refuse(
            "t1_prep_state_stale",
            "the persisted preparation state changed since it was read; nothing was "
            "written.",
            expected=_text(expected_state_hash),
            actual=current_hash,
            path=str(path),
        )
    payload = {key: value for key, value in document.items() if key != "state_hash"}
    new_hash = hash_payload(payload)
    stored = dict(payload)
    stored["state_hash"] = new_hash
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, 0o700)
    atomic_write_json(path, stored, mode=0o600)
    return new_hash


def save_t1_prep_state(
    state_path: Any, state: Mapping[str, Any], expected_state_hash: str
) -> str:
    """Compare-and-swap the preparation state and return the new state hash.

    ``state`` is the **desired** document; any ``state_hash`` it carries is
    ignored and recomputed.  ``expected_state_hash`` is the hash of the document
    currently on disk, and ``""`` is the documented create case.
    """

    path = Path(state_path)
    supplied = dict(_require_mapping(state, label="state"))
    supplied.pop("state_hash", None)
    document = _validate_state(supplied, path=path, verify_hash=False)
    with file_lock(Path(str(path) + ".lock")):
        return _write_state_locked(path, document, expected_state_hash)


def _mutate_state(state_path: Any, mutator: Callable[[Dict[str, Any]], None]) -> str:
    """Load, mutate and CAS-write the preparation state under its own lock."""

    path = Path(state_path)
    with file_lock(Path(str(path) + ".lock")):
        document = load_t1_prep_state(path)
        expected = document["state_hash"] if path.exists() else ""
        mutator(document)
        return _write_state_locked(path, document, expected)


def _record_key(plan_hash: str, prep_attempt_id: str) -> str:
    return f"{plan_hash}|{prep_attempt_id}"


def _new_record(
    *,
    plan: T1PrepPlan,
    prep_attempt_id: str,
    job_name: str,
    script_path: str,
    script_sha256: str,
    approval_id: str,
    planned_at: str,
) -> Dict[str, Any]:
    return {
        "record_key": _record_key(plan.plan_hash, prep_attempt_id),
        "plan_hash": plan.plan_hash,
        "session_id": plan.session_id,
        "subject": plan.subject,
        "session": plan.session,
        "prep_attempt_id": prep_attempt_id,
        "phase": "planned",
        "job_id": "",
        "job_name": job_name,
        "script_path": script_path,
        "script_sha256": script_sha256,
        "approval_id": approval_id,
        "planned_at": planned_at,
        "note": "",
    }


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1PrepSubmissionOutcome:
    """The outcome of one :func:`submit_t1_prep` call."""

    record_key: str
    plan_hash: str
    phase: str
    job_id: str = ""
    job_name: str = ""
    script_path: str = ""
    script_sha256: str = ""
    dry_run: bool = False
    script_text: str = ""
    commands: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "record_key": self.record_key,
            "plan_hash": self.plan_hash,
            "phase": self.phase,
            "job_id": self.job_id,
            "job_name": self.job_name,
            "script_path": self.script_path,
            "script_sha256": self.script_sha256,
            "dry_run": self.dry_run,
            "commands": list(self.commands),
            "notes": list(self.notes),
        }


class T1PrepReconciliationRequired(ServiceRefusal):
    """An ``sbatch`` outcome that must be reconciled by an operator."""

    def __init__(
        self,
        message: str,
        *,
        outcome: T1PrepSubmissionOutcome,
        **details: Any,
    ) -> None:
        super().__init__(
            "t1_prep_reconciliation_required", message, details=details
        )
        self.outcome = outcome


def parse_sbatch_job_id(stdout: Any) -> Optional[str]:
    """Return the job id of an exact ``Submitted batch job <digits>`` line."""

    for line in str(stdout or "").splitlines():
        match = _SBATCH_LINE_RE.match(line)
        if match:
            return match.group("job")
    return None


def submit_t1_prep(
    connection: Any,
    *,
    state_path: Any,
    plan: T1PrepPlan,
    config: Mapping[str, Any],
    work_root: str,
    inventory_hash: str,
    prep_attempt_id: str,
    approval_id: str,
    hostname: str = "",
    now: str = "",
    timeout: int = 60,
    dry_run: bool = False,
) -> T1PrepSubmissionOutcome:
    """Submit one T1 preparation job in two phases.

    ``prep_attempt_id`` is explicit and is never auto-incremented: an attempt
    whose record already exists -- in any phase, including ``voided`` -- is
    refused, so a resubmission always needs a **new** attempt id.
    """

    if not isinstance(plan, T1PrepPlan):
        raise refuse(
            "service_input_invalid",
            f"plan must be a T1PrepPlan, not {type(plan).__name__}.",
        )
    settings = _require_mapping(config, label="config")
    root = _require_remote_path(work_root, label="work_root")
    digest = _require_sha256(inventory_hash, label="inventory_hash")
    expected_prep_bids = prep_bids_root_for(work_root=root, inventory_hash=digest)
    if plan.prep_bids_root != expected_prep_bids:
        raise refuse(
            "t1_prep_plan_mismatch",
            "the plan's preparation BIDS root does not belong to this work root and "
            "inventory hash.",
            plan_prep_bids_root=plan.prep_bids_root,
            expected_prep_bids_root=expected_prep_bids,
        )
    attempt = _text(prep_attempt_id)
    if not attempt or not _ATTEMPT_RE.match(attempt) or ".." in attempt:
        raise refuse(
            "service_input_invalid",
            f"prep_attempt_id {prep_attempt_id!r} must match {_ATTEMPT_RE.pattern} and "
            "must not contain '..'.",
            prep_attempt_id=str(prep_attempt_id),
        )
    approval = _text(approval_id)
    if not approval:
        raise refuse(
            "service_input_invalid",
            "a T1 preparation submission requires an explicit approval id.",
        )
    job_name = t1_prep_job_name(plan, attempt)
    script = render_t1_prep_slurm_script(
        config=settings, plan=plan, work_root=root, job_name=job_name
    )
    import hashlib

    script_sha = hashlib.sha256(script.encode("utf-8")).hexdigest()
    staging_dir = posixpath.join(
        root, PREP_WORK_PREFIX, "t1prep", digest, "staging", plan.plan_hash, attempt
    )
    script_path = posixpath.join(staging_dir, "t1prep.sh")
    tmp_path = script_path + ".tmp"
    record_key = _record_key(plan.plan_hash, attempt)
    planned_at = _text(now) or utc_now_iso()

    if dry_run:
        return T1PrepSubmissionOutcome(
            record_key=record_key,
            plan_hash=plan.plan_hash,
            phase="dry_run",
            job_id="",
            job_name=job_name,
            script_path=script_path,
            script_sha256=script_sha,
            dry_run=True,
            script_text=script,
            commands=(
                f"mkdir -p -- {shlex.quote(staging_dir)}",
                f"write {tmp_path}",
                f"sha256sum -- {shlex.quote(tmp_path)}",
                f"mv -f -- {shlex.quote(tmp_path)} {shlex.quote(script_path)}",
                f"sbatch {shlex.quote(script_path)}",
            ),
            notes=("dry run: no remote call and no local write was made.",),
        )

    target = Path(state_path)
    with file_lock(Path(str(target) + ".submit.lock")):
        document = load_t1_prep_state(target)
        records = document["records"]
        if record_key in records:
            raise refuse(
                "duplicate_submission",
                f"preparation attempt {attempt!r} already exists for this plan in phase "
                f"{records[record_key].get('phase')!r}; use a NEW prep_attempt_id.",
                record_key=record_key,
                phase=str(records[record_key].get("phase", "")),
            )
        for existing_key, existing in records.items():
            if _text(existing.get("plan_hash")) != plan.plan_hash:
                continue
            if _text(existing.get("phase")) in ("planned", "submitted", "uncertain"):
                raise refuse(
                    "duplicate_submission",
                    f"an active preparation record {existing_key!r} already exists for "
                    "this plan; a second concurrent preparation is never started.",
                    record_key=existing_key,
                    phase=_text(existing.get("phase")),
                )
        record = _new_record(
            plan=plan,
            prep_attempt_id=attempt,
            job_name=job_name,
            script_path=script_path,
            script_sha256=script_sha,
            approval_id=approval,
            planned_at=planned_at,
        )
        expected_hash = document["state_hash"] if target.exists() else ""
        document["records"][record_key] = record
        save_t1_prep_state(target, document, expected_state_hash=expected_hash)

        ops = ConnectionOps(connection, timeout=timeout)
        notes: List[str] = []
        try:
            ops.mkdir_p(staging_dir, operation="create t1 prep staging directory")
            ops.write_file(script, tmp_path, operation="stage t1 prep script")
            staged_sha = ops.remote_sha256(tmp_path, operation="verify staged t1 prep script")
            if staged_sha.lower() != script_sha:
                raise refuse(
                    "t1_prep_script_hash_mismatch",
                    f"the remotely staged script hashed {staged_sha!r}, not the rendered "
                    f"{script_sha!r}; sbatch was not called.",
                    path=tmp_path,
                    expected=script_sha,
                    actual=staged_sha,
                )
            move = ops.execute(f"mv -f -- {shlex.quote(tmp_path)} {shlex.quote(script_path)}")
            ops.require_ok(move, what="the atomic rename of the staged preparation script")
            final_sha = ops.remote_sha256(
                script_path, operation="verify staged t1 prep script"
            )
            if final_sha.lower() != script_sha:
                raise refuse(
                    "t1_prep_script_hash_mismatch",
                    f"the staged script hashed {final_sha!r}, not the rendered "
                    f"{script_sha!r}; sbatch was not called.",
                    path=script_path,
                    expected=script_sha,
                    actual=final_sha,
                )
            # SLURM opens --output / --error before it runs the batch script, so
            # the log directory must already exist remotely; otherwise sbatch
            # accepts the job and the job then fails to start.  This is still
            # inside the pre-sbatch block, so a failure voids the record.
            ops.mkdir_p(
                posixpath.join(plan.prep_root, "logs"),
                operation="create remote SLURM log directory",
            )
        except BaseException as exc:  # noqa: BLE001 - void, then re-raise unchanged
            failure_note = f"pre-sbatch failure: {type(exc).__name__}: {exc}"
            _mutate_state(
                target,
                lambda doc: doc["records"].__setitem__(
                    record_key,
                    {
                        **doc["records"][record_key],
                        "phase": "voided",
                        "note": failure_note,
                    },
                ),
            )
            raise

        try:
            sbatch = ops.execute(
                "sbatch " + shlex.quote(script_path), timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001 - an unknown sbatch outcome
            _mark_uncertain(target, record_key, f"sbatch did not return: {exc}")
            outcome = T1PrepSubmissionOutcome(
                record_key=record_key,
                plan_hash=plan.plan_hash,
                phase="uncertain",
                job_id="",
                job_name=job_name,
                script_path=script_path,
                script_sha256=script_sha,
                script_text=script,
                commands=("sbatch " + shlex.quote(script_path),),
                notes=tuple(notes) + ("sbatch did not return; the record is uncertain.",),
            )
            raise T1PrepReconciliationRequired(
                "sbatch did not return: the preparation record is uncertain and must be "
                "reconciled through squeue / sacct. Nothing was resubmitted and nothing "
                "was voided.",
                outcome=outcome,
                record_key=record_key,
                job_name=job_name,
                cause=str(exc),
            ) from exc

        job_id = parse_sbatch_job_id(sbatch.stdout)
        if job_id is None or sbatch.exit_code != 0:
            _mark_uncertain(
                target,
                record_key,
                f"sbatch exit {sbatch.exit_code} with stdout {sbatch.stdout!r}",
            )
            outcome = T1PrepSubmissionOutcome(
                record_key=record_key,
                plan_hash=plan.plan_hash,
                phase="uncertain",
                job_id="",
                job_name=job_name,
                script_path=script_path,
                script_sha256=script_sha,
                script_text=script,
                commands=("sbatch " + shlex.quote(script_path),),
                notes=tuple(notes)
                + ("sbatch returned no parsable job id; the record is uncertain.",),
            )
            raise T1PrepReconciliationRequired(
                "sbatch returned no parsable 'Submitted batch job <id>' line: the "
                "preparation record is uncertain and must be reconciled. Nothing was "
                "resubmitted.",
                outcome=outcome,
                record_key=record_key,
                job_name=job_name,
                stdout=sbatch.stdout,
                stderr=sbatch.stderr,
                exit_code=sbatch.exit_code,
            )

        _mutate_state(
            target,
            lambda doc: doc["records"].__setitem__(
                record_key,
                {
                    **doc["records"][record_key],
                    "phase": "submitted",
                    "job_id": job_id,
                    "note": "",
                },
            ),
        )
        return T1PrepSubmissionOutcome(
            record_key=record_key,
            plan_hash=plan.plan_hash,
            phase="submitted",
            job_id=job_id,
            job_name=job_name,
            script_path=script_path,
            script_sha256=script_sha,
            script_text=script,
            commands=("sbatch " + shlex.quote(script_path),),
            notes=tuple(notes),
        )


def _mark_uncertain(state_path: Any, record_key: str, note: str) -> None:
    _mutate_state(
        state_path,
        lambda doc: doc["records"].__setitem__(
            record_key,
            {**doc["records"][record_key], "phase": "uncertain", "note": note},
        ),
    )


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1PrepReconcileOutcome:
    """The outcome of one preparation reconciliation."""

    record_key: str
    kind: str
    phase: str = ""
    job_id: str = ""
    job_name: str = ""
    plan_timestamp: str = ""
    sacct_starttime: str = ""
    window: str = ""
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "record_key": self.record_key,
            "kind": self.kind,
            "phase": self.phase,
            "job_id": self.job_id,
            "job_name": self.job_name,
            "plan_timestamp": self.plan_timestamp,
            "sacct_starttime": self.sacct_starttime,
            "window": self.window,
            "note": self.note,
        }


def _plan_timestamp(value: Any) -> str:
    text = _text(value)
    if not text:
        return DEFAULT_SACCT_STARTTIME
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        moment = datetime.fromisoformat(candidate)
    except (TypeError, ValueError):
        return DEFAULT_SACCT_STARTTIME
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def _sacct_command(*, name: str, starttime: str, job_ids: Sequence[str] = ()) -> str:
    parts = ["sacct", "-X", "-nP"]
    if starttime:
        parts.extend(["-S", _safe_token(starttime, label="sacct starttime")])
    if job_ids:
        parts.extend(["-j", ",".join(_safe_token(item, label="job id") for item in job_ids)])
    if name:
        parts.extend(["--name", shlex.quote(_safe_token(name, label="job name"))])
    parts.append(f"--format={SACCT_FORMAT}")
    return " ".join(parts)


def reconcile_t1_prep(
    connection: Any,
    *,
    state_path: Any,
    record_key: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    operator_decision: str = "",
    approval_id: str = "",
    window_margin_hours: int = 24,
    timeout: int = 60,
) -> T1PrepReconcileOutcome:
    """Reconcile an unconfirmed preparation record; nothing is ever submitted."""

    target = Path(state_path)
    document = load_t1_prep_state(target)
    key = _text(record_key)
    record = document["records"].get(key)
    if record is None:
        raise refuse(
            "t1_prep_record_missing",
            f"no preparation record {key!r} exists.",
            record_key=key,
        )
    job_name = _text(record.get("job_name"))
    phase = _text(record.get("phase"))
    if phase not in ("planned", "uncertain"):
        return T1PrepReconcileOutcome(
            record_key=key,
            kind="not_unconfirmed",
            phase=phase,
            job_id=_text(record.get("job_id")),
            job_name=job_name,
            note="the record is already resolved; nothing was queried and nothing changed.",
        )
    decision = _text(operator_decision)
    if decision not in ("", "proven_absent"):
        raise refuse(
            "service_input_invalid",
            "operator_decision must be '' or 'proven_absent'.",
            operator_decision=decision,
        )
    if isinstance(window_margin_hours, bool) or not isinstance(window_margin_hours, int):
        raise refuse(
            "service_input_invalid",
            "window_margin_hours must be an integer.",
            value=str(window_margin_hours),
        )
    if not 0 <= window_margin_hours <= 24 * 30:
        raise refuse(
            "service_input_invalid",
            "window_margin_hours must be between 0 and 720.",
            value=window_margin_hours,
        )

    plan_timestamp = _plan_timestamp(record.get("planned_at"))
    if plan_timestamp == DEFAULT_SACCT_STARTTIME:
        resolved_start = plan_timestamp
    else:
        moment = datetime.strptime(plan_timestamp, "%Y-%m-%dT%H:%M:%S") - timedelta(
            hours=window_margin_hours
        )
        resolved_start = moment.strftime("%Y-%m-%dT%H:%M:%S")
    window = f"{resolved_start}..now"

    ops = ConnectionOps(connection, timeout=timeout)
    found: Dict[str, str] = {}

    queue_command = f"{SQUEUE_COMMAND} --name={shlex.quote(_safe_token(job_name, label='job name'))}"
    queue_result = ops.execute(queue_command)
    if not queue_result.ok:
        raise refuse(
            "t1_prep_reconcile_query_failed",
            f"the read-only squeue name query exited with status "
            f"{queue_result.exit_code}; a failed query is never read as 'no job'.",
            command=queue_command,
            exit_code=queue_result.exit_code,
        )
    for row in parse_squeue_output(queue_result.stdout, command=queue_command):
        if row.name == job_name:
            found.setdefault(row.job_id, row.state)

    sacct_command = _sacct_command(name=job_name, starttime=resolved_start)
    sacct_result = ops.execute(sacct_command)
    if not sacct_result.ok:
        raise refuse(
            "t1_prep_reconcile_query_failed",
            f"the read-only sacct name query exited with status "
            f"{sacct_result.exit_code}; a failed query is never read as 'no job'.",
            command=sacct_command,
            exit_code=sacct_result.exit_code,
        )
    for row in parse_sacct_output(sacct_result.stdout, command=sacct_command):
        if row.name == job_name:
            found.setdefault(row.job_id, row.state)

    recorded_job_id = _text(record.get("job_id"))
    if recorded_job_id:
        id_command = _sacct_command(
            name="", starttime=resolved_start, job_ids=(recorded_job_id,)
        )
        id_result = ops.execute(id_command)
        if not id_result.ok:
            raise refuse(
                "t1_prep_reconcile_query_failed",
                f"the read-only sacct job-id query exited with status "
                f"{id_result.exit_code}.",
                command=id_command,
                exit_code=id_result.exit_code,
            )
        for row in parse_sacct_output(id_result.stdout, command=id_command):
            if row.job_id == recorded_job_id and row.name == job_name:
                found.setdefault(row.job_id, row.state)

    if len(found) > 1:
        raise refuse(
            "t1_prep_reconcile_ambiguous",
            f"{len(found)} jobs carry the name {job_name!r}; an ambiguous "
            "reconciliation is refused and nothing is voided.",
            job_name=job_name,
            job_ids=sorted(found),
        )

    if len(found) == 1:
        job_id = next(iter(found))
        _mutate_state(
            target,
            lambda doc: doc["records"].__setitem__(
                key,
                {
                    **doc["records"][key],
                    "phase": "submitted",
                    "job_id": job_id,
                    "note": "reconciled: found",
                },
            ),
        )
        return T1PrepReconcileOutcome(
            record_key=key,
            kind="found",
            phase="submitted",
            job_id=job_id,
            job_name=job_name,
            plan_timestamp=plan_timestamp,
            sacct_starttime=resolved_start,
            window=window,
            note="the job was found in the widened window and the record is submitted.",
        )

    if decision == "proven_absent":
        if not _text(approval_id):
            raise refuse(
                "t1_prep_reconcile_approval_missing",
                "a 'proven_absent' reconciliation requires an explicit approval id.",
                record_key=key,
            )
        actor = resolve_admin_actor(auth, username, project_id)
        note = (
            f"reconciled: proven absent in window {window} by {actor['username']} "
            f"with approval { _text(approval_id) }"
        )
        _mutate_state(
            target,
            lambda doc: doc["records"].__setitem__(
                key,
                {
                    **doc["records"][key],
                    "phase": "voided",
                    "job_id": "",
                    "approval_id": _text(approval_id),
                    "note": note,
                },
            ),
        )
        return T1PrepReconcileOutcome(
            record_key=key,
            kind="voided",
            phase="voided",
            job_id="",
            job_name=job_name,
            plan_timestamp=plan_timestamp,
            sacct_starttime=resolved_start,
            window=window,
            note=note,
        )

    return T1PrepReconcileOutcome(
        record_key=key,
        kind="absent_unconfirmed",
        phase=phase,
        job_id=recorded_job_id,
        job_name=job_name,
        plan_timestamp=plan_timestamp,
        sacct_starttime=resolved_start,
        window=window,
        note="no job was found and no proven_absent decision was supplied; the record "
        "is unchanged.",
    )


# ---------------------------------------------------------------------------
# Evidence collection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1EvidenceResult:
    """One verified T1 preparation result."""

    session_id: str
    t1_input: T1Input
    evidence: Dict[str, Any]
    remote_hashes: Dict[str, str]
    plan_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "plan_hash": self.plan_hash,
            "t1_input": self.t1_input.to_dict(),
            "evidence": dict(self.evidence),
            "remote_hashes": dict(self.remote_hashes),
        }


def collect_and_verify_t1_evidence(
    connection: Any,
    *,
    plan: T1PrepPlan,
    state: Mapping[str, Any],
    record_key: str,
    pipeline_version: str,
    timeout: int = 60,
) -> T1EvidenceResult:
    """Collect fresh remote evidence and verify it against the plan."""

    if not isinstance(plan, T1PrepPlan):
        raise refuse(
            "service_input_invalid",
            f"plan must be a T1PrepPlan, not {type(plan).__name__}.",
        )
    document = _require_mapping(state, label="state")
    records = document.get("records")
    key = _text(record_key)
    record = records.get(key) if isinstance(records, Mapping) else None
    if not isinstance(record, Mapping):
        raise refuse(
            "t1_prep_unconfirmed",
            f"no preparation record {key!r} exists in the supplied state.",
            record_key=key,
        )
    if _text(record.get("plan_hash")) != plan.plan_hash:
        raise refuse(
            "t1_prep_unconfirmed",
            "the preparation record belongs to a different plan.",
            record_key=key,
            recorded_plan_hash=_text(record.get("plan_hash")),
            plan_hash=plan.plan_hash,
        )
    if _text(record.get("phase")) != "submitted":
        raise refuse(
            "t1_prep_unconfirmed",
            f"the preparation record is {_text(record.get('phase'))!r}; only a "
            "submitted record may produce evidence.",
            record_key=key,
            phase=_text(record.get("phase")),
        )
    job_id = _text(record.get("job_id"))
    if not job_id:
        raise refuse(
            "t1_prep_unconfirmed",
            "the submitted preparation record carries no job id.",
            record_key=key,
        )

    ops = ConnectionOps(connection, timeout=timeout)

    sacct_command = _sacct_command(name="", starttime="", job_ids=(job_id,))
    sacct_result = ops.execute(sacct_command)
    ops.require_ok(sacct_result, what="the read-only sacct job-id query")
    rows = parse_sacct_output(sacct_result.stdout, command=sacct_command)
    row = next((item for item in rows if item.job_id == job_id), None)
    if row is None:
        raise refuse(
            "t1_prep_not_completed",
            f"sacct reports no row for job {job_id}; the preparation is not verified "
            "as completed.",
            job_id=job_id,
        )
    state_token = row.state.lower().split("+")[0]
    if state_token != "completed":
        raise refuse(
            "t1_prep_not_completed",
            f"job {job_id} is {row.state!r}, not completed.",
            job_id=job_id,
            state=row.state,
        )

    queue_command = f"{SQUEUE_COMMAND} -j {_safe_token(job_id, label='job id')}"
    queue_result = ops.execute(queue_command)
    if queue_result.ok:
        for item in parse_squeue_output(queue_result.stdout, command=queue_command):
            if item.job_id == job_id:
                raise refuse(
                    "t1_prep_still_running",
                    f"job {job_id} is still listed by squeue as {item.state!r}.",
                    job_id=job_id,
                    state=item.state,
                )

    lock_path = posixpath.join(plan.prep_root, ".prep.lock")
    lock_probe = ops.execute("test ! -e " + shlex.quote(lock_path))
    if not lock_probe.ok:
        raise refuse(
            "t1_prep_lock_present",
            f"the preparation lock {lock_path} is still present; the job did not "
            "clean up after itself.",
            path=lock_path,
            exit_code=lock_probe.exit_code,
        )
    marker_path = posixpath.join(plan.prep_root, "PREP_COMPLETE")
    marker_probe = ops.execute("test -f " + shlex.quote(marker_path))
    if not marker_probe.ok:
        raise refuse(
            "t1_prep_marker_missing",
            f"the completion marker {marker_path} is absent.",
            path=marker_path,
            exit_code=marker_probe.exit_code,
        )

    version_path = posixpath.join(plan.prep_root, "flirt_version.txt")
    version_text = ops.read_file(version_path, operation="read flirt version")
    if version_text is None:
        raise refuse(
            "t1_prep_tool_version_missing",
            f"{version_path} could not be read.",
            path=version_path,
        )
    tool_version = next(
        (line.strip() for line in str(version_text).splitlines() if line.strip()), ""
    )
    if not tool_version:
        raise refuse(
            "t1_prep_tool_version_missing",
            f"{version_path} is empty; the tool version is required evidence.",
            path=version_path,
        )

    wanted = tuple(plan.source_paths) + (plan.output_path,)
    hash_result = ops.execute(
        "sha256sum -- " + " ".join(shlex.quote(path) for path in wanted)
    )
    ops.require_ok(hash_result, what="the fresh remote sha256sum of the preparation")
    actual_hashes = _parse_sha256_lines(hash_result.stdout, wanted=wanted)

    recorded_output = ops.read_file(
        posixpath.join(plan.prep_root, "output.sha256"), operation="read output hash"
    )
    if recorded_output is None:
        raise refuse(
            "t1_prep_output_hash_record_missing",
            "the preparation wrote no output.sha256 file.",
            path=posixpath.join(plan.prep_root, "output.sha256"),
        )
    recorded_token = str(recorded_output).split()
    recorded_digest = recorded_token[0].lower() if recorded_token else ""
    if recorded_digest != actual_hashes[plan.output_path]:
        raise refuse(
            "t1_prep_output_hash_record_mismatch",
            "the self-recorded output.sha256 does not match the freshly computed "
            "remote hash.",
            recorded=recorded_digest,
            actual=actual_hashes[plan.output_path],
        )

    evidence = dict(plan.evidence_template())
    evidence["tool_version"] = tool_version
    evidence["output_sha256"] = actual_hashes[plan.output_path]
    verified = verify_t1_prep_evidence(
        plans=[plan],
        evidences=[evidence],
        actual_hashes=actual_hashes,
        pipeline_version=_text(pipeline_version),
    )
    return T1EvidenceResult(
        session_id=plan.session_id,
        t1_input=verified[0],
        evidence=evidence,
        remote_hashes=dict(actual_hashes),
        plan_hash=plan.plan_hash,
    )


# ---------------------------------------------------------------------------
# Verified bundle persistence
# ---------------------------------------------------------------------------


def _bundle_payload(
    *, inventory_hash: str, results: Sequence[T1EvidenceResult], saved_at: str
) -> Tuple[Dict[str, Any], str]:
    entries: Dict[str, Any] = {}
    for result in results:
        if not isinstance(result, T1EvidenceResult):
            raise refuse(
                "service_input_invalid",
                f"results must contain T1EvidenceResult items, not "
                f"{type(result).__name__}.",
            )
        entries[result.session_id] = {
            "plan_hash": result.plan_hash,
            "t1_input": result.t1_input.to_dict(),
            "evidence": dict(result.evidence),
            "remote_hashes": dict(result.remote_hashes),
        }
    payload = {
        "schema_version": T1_PREP_STATE_SCHEMA_VERSION,
        "inventory_hash": inventory_hash,
        "saved_at": saved_at,
        "entries": entries,
    }
    return payload, hash_payload(payload)


def save_verified_t1_bundle(
    path: Any,
    *,
    inventory_hash: str,
    results: Sequence[T1EvidenceResult],
    now: str = "",
    replace_bundle: bool = False,
) -> str:
    """Persist a verified T1 bundle; an existing different bundle is refused."""

    target = Path(path)
    digest = _require_sha256(inventory_hash, label="inventory_hash")
    if isinstance(results, (str, bytes)) or not isinstance(results, Sequence):
        raise refuse("service_input_invalid", "results must be a sequence.")
    payload, bundle_hash = _bundle_payload(
        inventory_hash=digest, results=tuple(results), saved_at=_text(now) or utc_now_iso()
    )
    stored = dict(payload)
    stored["bundle_hash"] = bundle_hash

    if target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise refuse(
                "t1_bundle_conflict",
                f"the existing bundle at {target} could not be read: {exc}.",
                path=str(target),
            ) from exc
        if not isinstance(existing, Mapping):
            raise refuse(
                "t1_bundle_conflict",
                f"the existing bundle at {target} is not a JSON object.",
                path=str(target),
            )
        recorded = _text(existing.get("bundle_hash"))
        existing_payload = {
            key: value for key, value in existing.items() if key != "bundle_hash"
        }
        if recorded and hash_payload(existing_payload) != recorded:
            raise refuse(
                "t1_bundle_conflict",
                f"the existing bundle at {target} does not carry a matching bundle hash.",
                path=str(target),
            )
        if recorded == bundle_hash:
            return bundle_hash
        if not replace_bundle:
            raise refuse(
                "t1_bundle_conflict",
                f"a different verified bundle already exists at {target}; pass "
                "replace_bundle=True to replace it explicitly.",
                path=str(target),
            )

    target.parent.mkdir(parents=True, exist_ok=True)
    _chmod(target.parent, 0o700)
    atomic_write_json(target, stored, mode=0o600)
    return bundle_hash


def load_verified_t1_bundle(
    path: Any,
    *,
    expected_inventory_hash: str,
    local_bids_root: Any,
    expected_source_hashes: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, T1Input]:
    """Load a verified bundle and re-hash every local source run."""

    target = Path(path)
    if not target.is_file():
        raise refuse(
            "t1_bundle_missing",
            f"no verified T1 bundle exists at {target}.",
            path=str(target),
        )
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise refuse(
            "t1_bundle_invalid",
            f"the bundle at {target} could not be read: {exc}.",
            path=str(target),
        ) from exc
    if not isinstance(document, Mapping):
        raise refuse(
            "t1_bundle_invalid",
            f"the bundle at {target} is not a JSON object.",
            path=str(target),
        )
    payload = {key: value for key, value in document.items() if key != "bundle_hash"}
    recorded = _text(document.get("bundle_hash"))
    if not recorded or hash_payload(payload) != recorded:
        raise refuse(
            "t1_bundle_invalid",
            f"the bundle at {target} does not carry a matching bundle hash.",
            path=str(target),
        )
    if _text(document.get("inventory_hash")) != _text(expected_inventory_hash).lower():
        raise refuse(
            "t1_bundle_inventory_mismatch",
            "the bundle belongs to a different inventory.",
            recorded=_text(document.get("inventory_hash")),
            expected=_text(expected_inventory_hash).lower(),
        )
    entries = document.get("entries")
    if not isinstance(entries, Mapping):
        raise refuse(
            "t1_bundle_invalid", f"the bundle at {target} carries no entries mapping."
        )
    local_root = Path(local_bids_root)
    loaded: Dict[str, T1Input] = {}
    for session_id, entry in entries.items():
        if not isinstance(entry, Mapping):
            raise refuse(
                "t1_bundle_invalid",
                f"bundle entry {session_id!r} is not a JSON object.",
                session=str(session_id),
            )
        t1_input = T1Input.from_dict(entry.get("t1_input", {}))
        for run in t1_input.runs:
            local_path = local_root / run.relative_path
            if not local_path.is_file():
                raise refuse(
                    "t1_bundle_source_missing",
                    f"the local source {run.relative_path!r} of session "
                    f"{session_id!r} is absent.",
                    session=str(session_id),
                    relative_path=run.relative_path,
                )
            actual = sha256_path(local_path).lower()
            if actual != run.sha256.lower():
                raise refuse(
                    "t1_bundle_source_changed",
                    f"the local source {run.relative_path!r} of session "
                    f"{session_id!r} hashes {actual!r}, not the verified "
                    f"{run.sha256!r}.",
                    session=str(session_id),
                    relative_path=run.relative_path,
                    expected=run.sha256,
                    actual=actual,
                )
        if expected_source_hashes is not None:
            wanted = expected_source_hashes.get(str(session_id))
            if wanted is None:
                raise refuse(
                    "t1_bundle_source_unexpected",
                    f"the bundle carries session {session_id!r}, which the caller did "
                    "not expect.",
                    session=str(session_id),
                )
            recorded_hashes = tuple(run.sha256.lower() for run in t1_input.runs)
            if recorded_hashes != tuple(str(item).lower() for item in wanted):
                raise refuse(
                    "t1_bundle_source_changed",
                    f"the verified source hashes of session {session_id!r} do not "
                    "match the expected ones.",
                    session=str(session_id),
                )
        loaded[str(session_id)] = t1_input
    return loaded


# ---------------------------------------------------------------------------
# Stale lock release
# ---------------------------------------------------------------------------


def release_stale_prep_lock(
    connection: Any,
    *,
    work_root: str,
    inventory_hash: str,
    prep_root: str,
    expected_owner_token: str,
    approval_id: str,
    auth: Mapping[str, Any],
    username: str,
    project_id: str,
    reason: str,
    timeout: int = 60,
) -> Dict[str, Any]:
    """Release a stale ``.prep.lock`` after an exact owner-token check.

    Only the single ``owner.json`` file is removed with ``rm`` and the lock
    directory is then removed with ``rmdir``; ``rm -rf`` is never used, so a
    lock that still holds anything else stays in place.
    """

    actor = resolve_admin_actor(auth, username, project_id)
    reason_text = _text(reason)
    if len(reason_text) < MIN_REASON_LENGTH:
        raise refuse(
            "approval_reason_too_short",
            f"reason must document at least {MIN_REASON_LENGTH} characters.",
            length=len(reason_text),
        )
    token = _text(expected_owner_token)
    approval = _text(approval_id)
    if not token or not approval:
        raise refuse(
            "service_input_invalid",
            "releasing a stale preparation lock requires both an expected owner token "
            "and an approval id.",
        )
    root = _require_remote_path(work_root, label="work_root")
    digest = _require_sha256(inventory_hash, label="inventory_hash")
    resolved_prep_root = _require_remote_path(prep_root, label="prep_root")
    expected_prep_bids = prep_bids_root_for(work_root=root, inventory_hash=digest)
    if posixpath.basename(resolved_prep_root) != PREP_DIR_NAME:
        raise refuse(
            "t1_prep_path_refused",
            f"the preparation root must end with {PREP_DIR_NAME!r}.",
            prep_root=resolved_prep_root,
        )
    derived_bids = resolved_prep_root
    for _ in range(4):
        derived_bids = posixpath.dirname(derived_bids)
    if derived_bids != expected_prep_bids:
        raise refuse(
            "t1_prep_path_refused",
            "the preparation root does not belong to this work root and inventory "
            "hash.",
            prep_root=resolved_prep_root,
            expected_prep_bids_root=expected_prep_bids,
        )

    lock_dir = posixpath.join(resolved_prep_root, ".prep.lock")
    owner_file = posixpath.join(lock_dir, "owner.json")
    ops = ConnectionOps(connection, timeout=timeout)
    raw = ops.read_file(owner_file, operation="read preparation lock owner")
    if raw is None:
        raise refuse(
            "t1_prep_lock_owner_mismatch",
            f"the lock owner document {owner_file} could not be read; a lock without a "
            "readable owner document is never released automatically.",
            path=owner_file,
        )
    try:
        owner = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise refuse(
            "t1_prep_lock_owner_mismatch",
            f"the lock owner document {owner_file} is not valid JSON: {exc}.",
            path=owner_file,
        ) from exc
    if not isinstance(owner, Mapping) or _text(owner.get("owner_token")) != token:
        raise refuse(
            "t1_prep_lock_owner_mismatch",
            "the recorded owner token does not match the expected one; nothing was "
            "removed.",
            path=owner_file,
        )
    removed = ops.execute("rm -- " + shlex.quote(owner_file))
    ops.require_ok(removed, what=f"removing the lock owner file {owner_file!r}")
    rmdir_result = ops.execute("rmdir -- " + shlex.quote(lock_dir))
    if not rmdir_result.ok:
        raise refuse(
            "t1_prep_lock_still_present",
            f"rmdir exited with status {rmdir_result.exit_code}; the lock at "
            f"{lock_dir} is still present.",
            path=lock_dir,
            exit_code=rmdir_result.exit_code,
        )
    return {
        "released": True,
        "lock_path": lock_dir,
        "owner_token": token,
        "approval_id": approval,
        "released_by": actor["username"],
        "reason": reason_text,
        "evidence": [item.to_dict() for item in ops.evidence],
    }
