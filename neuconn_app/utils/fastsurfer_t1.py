"""T1 run enumeration, work-copy preparation plan and evidence verification.

Stage 2a of the HPC-WORKFLOW lane.  Pure model plus file-safe helpers: the
only filesystem access is a **local** BIDS tree (directory listing, optional
hashing).  Nothing here executes ``flirt``, ``fslmerge`` or ``fslmaths``; the
plan is script text and the verifier only compares declared hashes against
hashes computed from real files.

BIDS immutability
-----------------
The original BIDS tree is **read-only**.  A derived within-session average is
never written into it.  Instead every plan targets an isolated, per-inventory
**work copy**::

    <hpc.remote_paths.work>/fastsurfer/t1prep/<inventory_hash>/bids
        sub-<id>/ses-<id>/anat/.fastsurfer_t1_prep/
            <sub>_<ses>_T1w_avg.nii.gz

Only derived files are written into that synthetic work copy; a source run is
never modified, moved or re-encoded.  The work copy is keyed by
:class:`utils.fastsurfer_workflow.CohortInventory.inventory_hash` (not by
``spec_hash``) because the spec itself embeds the preparation BIDS root.

The rendered script re-checks the guard at run time with ``realpath -m``: the
resolved preparation root must begin with ``<work_root>/fastsurfer/`` and must
not be, or lie under, the read-only source BIDS root.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_refusals import (
    RefusalCollector,
    WorkflowRefusal,
    WorkflowRefused,
    workflow_refuse as _refuse,
)
from .fastsurfer_spec import (
    APPROVED_AVERAGING_METHOD,
    FREESURFER_STREAM_CROSS_SECTIONAL,
    IDENTITY_APPROVED,
    IDENTITY_REJECTED,
    SingleRunException,
    T1Input,
    T1Run,
    boundary,
    hash_payload,
    normalize_session_label,
    normalize_subject_label,
)

__all__ = [
    "T1_RUN_GLOBS",
    "T1_PREP_METHOD",
    "T1_PREP_MULTI",
    "T1_PREP_SINGLE_COPY",
    "T1_PREP_EVIDENCE_SCHEMA",
    "PREP_DIR_NAME",
    "PREP_WORK_PREFIX",
    "sha256_path",
    "T1RunFile",
    "enumerate_t1_runs",
    "identify_run_case",
    "prep_bids_root_for",
    "prep_session_anat",
    "prep_work_dir",
    "T1PrepPlan",
    "build_t1_prep_plan",
    "verify_t1_prep_evidence",
]

#: The only glob names a T1w run may have.
T1_RUN_GLOBS: Tuple[str, ...] = ("*_T1w.nii", "*_T1w.nii.gz")

#: Path tokens that mark a derived or historical copy; never a source run.
_EXCLUDED_PATH_TOKENS: Tuple[str, ...] = ("derivatives", "history")

#: The only approved within-session averaging method of this backend.
T1_PREP_METHOD = "fsl_flirt_fslmerge_mean"

T1_PREP_MULTI = "multi_run_average"
T1_PREP_SINGLE_COPY = "single_run_copy"

#: Schema marker of the provenance / evidence document the prep run writes.
T1_PREP_EVIDENCE_SCHEMA = "fastsurfer-t1-prep-evidence/2"

#: Name of the isolated preparation directory inside the work-copy ``anat``.
PREP_DIR_NAME = ".fastsurfer_t1_prep"

#: Every preparation path must resolve under this work-root prefix.
PREP_WORK_PREFIX = "fastsurfer"

_RUN_ENTITY_RE = re.compile(r"(?:^|_)run-([A-Za-z0-9]+)(?:_|\.)")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _require_remote_path(value: Any, *, label: str) -> str:
    """Return an absolute POSIX path, refusing ``~``, whitespace and traversal."""

    text = _text(value)
    if not text:
        raise _refuse("t1_prep_plan_invalid", f"{label} is required.", label=label)
    if any(token in text for token in ("\x00", "\n", "\r", "\t", " ", "'", '"')):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"{label} must not contain whitespace, quotes or control characters.",
            label=label,
            value=text,
        )
    if text.startswith("~") or not text.startswith("/"):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"{label} must be an absolute remote path; '~' is never expanded here.",
            label=label,
            value=text,
        )
    normalised = posixpath.normpath(text)
    if ".." in normalised.split("/"):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"{label} must not contain a '..' traversal segment.",
            label=label,
            value=text,
        )
    return normalised


def _require_label(value: Any, *, label: str, code: str) -> str:
    text = _text(value)
    if not text:
        raise _refuse(code, f"{label} is required and must not be empty.", label=label)
    if not _LABEL_RE.match(text):
        raise _refuse(
            code, f"{label} must match {_LABEL_RE.pattern} (got {value!r}).", label=label
        )
    return text


def _require_sha256(value: Any, *, label: str, code: str) -> str:
    text = _text(value).lower()
    if not text:
        raise _refuse(code, f"{label} is required and must not be empty.", label=label)
    if not _SHA256_RE.match(text):
        raise _refuse(
            code,
            f"{label} must be a lowercase 64-character SHA-256 hex digest.",
            label=label,
            value=str(value),
        )
    return text


def _require_relative_run_path(value: Any, *, label: str) -> str:
    text = _text(value)
    if not text or text.startswith("/") or "\\" in text:
        raise _refuse(
            "t1_prep_plan_invalid",
            f"{label} must be a POSIX path relative to the source BIDS root.",
            label=label,
            value=text,
        )
    if any(part in ("", ".", "..") for part in text.split("/")):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"{label} must not contain empty, '.' or '..' segments.",
            label=label,
            value=text,
        )
    return text


def sha256_path(path: Path) -> str:
    """Return the SHA-256 of a local file without loading it into memory."""

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1RunFile:
    """One T1w run discovered on disk, before it becomes a stage-1 ``T1Run``."""

    run_id: str
    relative_path: str
    name: str
    sha256: str = ""
    identity_status: Optional[str] = None
    identity_flags: Tuple[str, ...] = ()
    acquisition: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "identity_flags", tuple(self.identity_flags))

    def with_hash(self, sha256: str) -> "T1RunFile":
        return T1RunFile(
            run_id=self.run_id,
            relative_path=self.relative_path,
            name=self.name,
            sha256=str(sha256),
            identity_status=self.identity_status,
            identity_flags=self.identity_flags,
            acquisition=self.acquisition,
        )

    def with_identity(
        self, *, status: Optional[str], flags: Sequence[str] = ()
    ) -> "T1RunFile":
        return T1RunFile(
            run_id=self.run_id,
            relative_path=self.relative_path,
            name=self.name,
            sha256=self.sha256,
            identity_status=status,
            identity_flags=tuple(flags),
            acquisition=self.acquisition,
        )

    def to_t1_run(self) -> T1Run:
        return T1Run(
            run_id=self.run_id,
            relative_path=self.relative_path,
            sha256=self.sha256,
            identity_status=self.identity_status,
            acquisition=self.acquisition,
            identity_flags=self.identity_flags,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "relative_path": self.relative_path,
            "name": self.name,
            "sha256": self.sha256,
            "identity_status": self.identity_status,
            "identity_flags": list(self.identity_flags),
            "acquisition": self.acquisition,
        }

    @classmethod
    @boundary("spec_field_invalid", "T1RunFile.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "T1RunFile":
        return cls(
            run_id=str(payload.get("run_id", "")),
            relative_path=str(payload.get("relative_path", "")),
            name=str(payload.get("name", "")),
            sha256=str(payload.get("sha256", "")),
            identity_status=(
                None
                if payload.get("identity_status") is None
                else str(payload.get("identity_status"))
            ),
            identity_flags=tuple(payload.get("identity_flags", ()) or ()),
            acquisition=str(payload.get("acquisition", "")),
        )


def _candidate_run_paths(anat_dir: Path) -> List[Path]:
    candidates: List[Path] = []
    for pattern in T1_RUN_GLOBS:
        candidates.extend(sorted(anat_dir.glob(pattern)))
    return sorted(candidates, key=lambda item: item.name)


@boundary("spec_field_invalid", "enumerate_t1_runs")
def enumerate_t1_runs(
    *,
    bids_root: Any,
    subject: str,
    session: str,
    hash_file: Optional[Callable[[Path], str]] = None,
) -> Tuple[T1RunFile, ...]:
    """Enumerate the T1w runs of one session in ``sub-<id>/ses-<id>/anat/``.

    Only the safe glob names ``*_T1w.nii`` / ``*_T1w.nii.gz`` are considered,
    names are sorted, hidden files and anything under a ``derivatives`` or
    ``history`` component are excluded.  ``hash_file`` is the caller-supplied
    hasher: this module never decides on its own when to read file content.
    """

    subject_label = normalize_subject_label(subject)
    session_label = normalize_session_label(session)
    if not subject_label or not session_label:
        raise _refuse(
            "t1_prep_plan_invalid",
            "a subject and a session label are required to enumerate T1w runs.",
            subject=str(subject),
            session=str(session),
        )
    anat_dir = Path(bids_root) / subject_label / session_label / "anat"
    if not anat_dir.is_dir():
        raise _refuse(
            "t1_runs_absent",
            f"{anat_dir} does not exist; there is no anat directory to enumerate.",
            session=f"{subject_label}/{session_label}",
        )

    seen_ids: Dict[str, str] = {}
    runs: List[T1RunFile] = []
    ordinal = 0
    for path in _candidate_run_paths(anat_dir):
        if not path.is_file() or path.name.startswith("."):
            continue
        relative = f"{subject_label}/{session_label}/anat/{path.name}"
        if any(token in relative.split("/") for token in _EXCLUDED_PATH_TOKENS):
            continue
        ordinal += 1
        match = _RUN_ENTITY_RE.search(path.name)
        run_id = f"run-{match.group(1)}" if match else f"run-{ordinal:02d}"
        if run_id in seen_ids:
            raise _refuse(
                "t1_run_duplicate_id",
                f"runs {seen_ids[run_id]!r} and {path.name!r} of session "
                f"{subject_label}/{session_label} both resolve to run id "
                f"{run_id!r}.",
                session=f"{subject_label}/{session_label}",
                run_id=run_id,
                first=seen_ids[run_id],
                second=path.name,
            )
        seen_ids[run_id] = path.name
        runs.append(
            T1RunFile(
                run_id=run_id,
                relative_path=relative,
                name=path.name,
                sha256=str(hash_file(path) or "") if hash_file is not None else "",
            )
        )
    if not runs:
        raise _refuse(
            "t1_runs_absent",
            f"session {subject_label}/{session_label} has no T1w run matching "
            f"{list(T1_RUN_GLOBS)}.",
            session=f"{subject_label}/{session_label}",
        )
    return tuple(runs)


def identify_run_case(runs: Sequence[T1RunFile]) -> str:
    """Return ``"single"``, ``"multi"`` or ``"none"`` for an enumerated set."""

    count = len(tuple(runs))
    if count == 0:
        return "none"
    return "single" if count == 1 else "multi"


# ---------------------------------------------------------------------------
# Work-copy layout
# ---------------------------------------------------------------------------


def prep_bids_root_for(*, work_root: str, inventory_hash: str) -> str:
    """The isolated preparation BIDS work copy of one inventory."""

    root = _require_remote_path(work_root, label="work_root")
    digest = _require_sha256(
        inventory_hash, label="inventory_hash", code="t1_prep_plan_invalid"
    )
    return posixpath.join(root, PREP_WORK_PREFIX, "t1prep", digest, "bids")


def prep_session_anat(*, prep_bids_root: str, subject: str, session: str) -> str:
    """``<prep_bids_root>/sub-<id>/ses-<id>/anat``."""

    root = _require_remote_path(prep_bids_root, label="prep_bids_root")
    return posixpath.join(
        root, normalize_subject_label(subject), normalize_session_label(session), "anat"
    )


def prep_work_dir(*, prep_bids_root: str, subject: str, session: str) -> str:
    """The isolated preparation directory inside the work-copy ``anat``."""

    return posixpath.join(
        prep_session_anat(
            prep_bids_root=prep_bids_root, subject=subject, session=session
        ),
        PREP_DIR_NAME,
    )


def _assert_prep_path_allowed(
    candidate: str, *, work_root: str, source_bids_root: str
) -> None:
    """Refuse a preparation path outside the work root or inside source BIDS."""

    prefix = posixpath.join(work_root, PREP_WORK_PREFIX) + "/"
    if not candidate.startswith(prefix):
        raise _refuse(
            "t1_prep_path_refused",
            f"the preparation path {candidate!r} is not under {prefix!r}; a derived "
            "file may only be written into the isolated work copy.",
            path=candidate,
            required_prefix=prefix,
        )
    source = source_bids_root.rstrip("/")
    if candidate == source or candidate.startswith(source + "/"):
        raise _refuse(
            "t1_prep_path_refused",
            f"the preparation path {candidate!r} resolves inside the read-only "
            f"source BIDS root {source_bids_root!r}; the original BIDS tree is "
            "never written to.",
            path=candidate,
            source_bids_root=source_bids_root,
        )


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class T1PrepPlan:
    """The commands, matrices and manifest of one session's T1 preparation."""

    subject: str
    session: str
    mode: str
    runs: Tuple[T1RunFile, ...]
    reference_run_id: str
    source_bids_root: str
    prep_bids_root: str
    prep_root: str
    output_relative_path: str
    output_path: str
    source_paths: Tuple[str, ...]
    commands: Tuple[str, ...]
    matrices: Tuple[str, ...]
    aligned_paths: Tuple[str, ...]
    merged_path: str
    tool: str
    tool_module: str
    geometry_approval_id: str
    identity_approval_id: str
    single_run_exception: Optional[SingleRunException] = None
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "runs",
            "commands",
            "matrices",
            "aligned_paths",
            "source_paths",
            "notes",
        ):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @property
    def session_key(self) -> Tuple[str, str]:
        return (self.subject, self.session)

    @property
    def session_id(self) -> str:
        return f"{self.subject}/{self.session}"

    def hash_payload(self) -> Dict[str, Any]:
        return {
            "schema": T1_PREP_EVIDENCE_SCHEMA,
            "subject": self.subject,
            "session": self.session,
            "mode": self.mode,
            "runs": [run.to_dict() for run in self.runs],
            "reference_run_id": self.reference_run_id,
            "source_bids_root": self.source_bids_root,
            "prep_bids_root": self.prep_bids_root,
            "prep_root": self.prep_root,
            "output_relative_path": self.output_relative_path,
            "source_paths": list(self.source_paths),
            "tool": self.tool,
            "tool_module": self.tool_module,
            "commands": list(self.commands),
            "matrices": list(self.matrices),
            "aligned_paths": list(self.aligned_paths),
            "merged_path": self.merged_path,
            "geometry_approval_id": self.geometry_approval_id,
            "identity_approval_id": self.identity_approval_id,
            "single_run_exception": (
                self.single_run_exception.to_dict()
                if self.single_run_exception is not None
                else None
            ),
        }

    @property
    def plan_hash(self) -> str:
        return hash_payload(self.hash_payload())

    def evidence_template(self) -> Dict[str, Any]:
        """The provenance document the preparation run must fill in."""

        return {
            "schema": T1_PREP_EVIDENCE_SCHEMA,
            "plan_hash": self.plan_hash,
            "session_key": self.session_id,
            "mode": self.mode,
            "tool": self.tool,
            "tool_module": self.tool_module,
            "tool_version": "",
            "source_root": self.source_bids_root,
            "prep_bids_root": self.prep_bids_root,
            "sources": [
                {
                    "run_id": run.run_id,
                    "relative_path": run.relative_path,
                    "source_path": source,
                    "sha256": run.sha256,
                }
                for run, source in zip(self.runs, self.source_paths)
            ],
            "matrices": list(self.matrices),
            "commands": list(self.commands),
            "output_relative_path": self.output_relative_path,
            "output_sha256": "",
            "single_run_exception": (
                self.single_run_exception.to_dict()
                if self.single_run_exception is not None
                else None
            ),
            "geometry_approval_id": self.geometry_approval_id,
            "identity_approval_id": self.identity_approval_id,
        }

    def script(self) -> str:
        """The bash script that performs the preparation (never run here)."""

        lines = [
            "#!/bin/bash",
            "# FastSurfer T1 preparation -- generated, never executed by Python.",
            f"# session {self.session_id} mode {self.mode} plan {self.plan_hash}",
            f"# source BIDS root (READ ONLY): {self.source_bids_root}",
            f"# work-copy BIDS root: {self.prep_bids_root}",
            "set -eo pipefail",
            "if [ -f /etc/profile.d/modules.sh ]; then",
            "    source /etc/profile.d/modules.sh",
            "fi",
            "if ! type module >/dev/null 2>&1; then",
            '    echo "[fastsurfer-prep] ERROR: the environment module system is not available." >&2',
            "    exit 1",
            "fi",
            f"module load {shlex.quote(self.tool_module)}",
            "",
        ]
        lines.extend(self.commands)
        lines.append("")
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        payload = self.hash_payload()
        payload["output_path"] = self.output_path
        payload["plan_hash"] = self.plan_hash
        payload["notes"] = list(self.notes)
        return payload

    @classmethod
    @boundary("spec_field_invalid", "T1PrepPlan.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "T1PrepPlan":
        exception = payload.get("single_run_exception")
        return cls(
            subject=str(payload.get("subject", "")),
            session=str(payload.get("session", "")),
            mode=str(payload.get("mode", "")),
            runs=tuple(T1RunFile.from_dict(item) for item in payload.get("runs", ()) or ()),
            reference_run_id=str(payload.get("reference_run_id", "")),
            source_bids_root=str(payload.get("source_bids_root", "")),
            prep_bids_root=str(payload.get("prep_bids_root", "")),
            prep_root=str(payload.get("prep_root", "")),
            output_relative_path=str(payload.get("output_relative_path", "")),
            output_path=str(payload.get("output_path", "")),
            source_paths=tuple(payload.get("source_paths", ()) or ()),
            commands=tuple(payload.get("commands", ()) or ()),
            matrices=tuple(payload.get("matrices", ()) or ()),
            aligned_paths=tuple(payload.get("aligned_paths", ()) or ()),
            merged_path=str(payload.get("merged_path", "")),
            tool=str(payload.get("tool", "")),
            tool_module=str(payload.get("tool_module", "")),
            geometry_approval_id=str(payload.get("geometry_approval_id", "")),
            identity_approval_id=str(payload.get("identity_approval_id", "")),
            single_run_exception=(
                SingleRunException.from_dict(exception)
                if isinstance(exception, Mapping)
                else None
            ),
            notes=tuple(payload.get("notes", ()) or ()),
        )


def _read_t1_tool(config: Mapping[str, Any]) -> Tuple[str, str]:
    """Return ``(method, module)`` from ``hpc.fastsurfer.t1_tool``."""

    hpc = config.get("hpc") if isinstance(config, Mapping) else None
    fastsurfer = hpc.get("fastsurfer") if isinstance(hpc, Mapping) else None
    tool = fastsurfer.get("t1_tool") if isinstance(fastsurfer, Mapping) else None
    if not isinstance(tool, Mapping):
        raise _refuse(
            "t1_prep_plan_invalid",
            "hpc.fastsurfer.t1_tool is not configured; the preparation tool is "
            "configuration, never hardcoded.",
            key="hpc.fastsurfer.t1_tool",
        )
    method = _text(tool.get("method"))
    module = _text(tool.get("module"))
    if method != T1_PREP_METHOD:
        raise _refuse(
            "t1_prep_plan_invalid",
            f"hpc.fastsurfer.t1_tool.method must be {T1_PREP_METHOD!r} (got "
            f"{method!r}).",
            method=method,
        )
    if not module:
        raise _refuse(
            "t1_prep_plan_invalid",
            "hpc.fastsurfer.t1_tool.module is required.",
            key="hpc.fastsurfer.t1_tool.module",
        )
    if any(token in module for token in ("\n", "\r", ";", "&", "|", " ")):
        raise _refuse(
            "t1_prep_plan_invalid",
            "hpc.fastsurfer.t1_tool.module must be a plain module name.",
            module=module,
        )
    return method, module


def _guard_lines(*, prep_root: str, work_root: str, source_bids_root: str) -> List[str]:
    """The ``realpath -m`` guard that runs before any directory is created.

    Both the work prefix and the source BIDS prefix are canonicalised with
    ``realpath -m`` before comparing against the resolved preparation root, so
    a symlinked base (for example ``/home``) is accepted while a target that
    resolves outside the canonical work prefix or inside the canonical source
    BIDS root is refused.
    """

    work_prefix = posixpath.join(work_root, PREP_WORK_PREFIX) + "/"
    source = source_bids_root.rstrip("/")
    return [
        f"PREP_ROOT={shlex.quote(prep_root)}",
        'GUARD_PATH="$(realpath -m "$PREP_ROOT")"',
        f'GUARD_WORK_PREFIX="$(realpath -m {shlex.quote(work_prefix)})"',
        f'GUARD_SOURCE_ROOT="$(realpath -m {shlex.quote(source)})"',
        'case "$GUARD_PATH" in',
        '"$GUARD_WORK_PREFIX"/*) ;;',
        (
            '    *) echo "[fastsurfer-prep] ERROR: the preparation root resolves '
            'outside $GUARD_WORK_PREFIX." >&2; exit 1 ;;'
        ),
        "esac",
        'case "$GUARD_PATH" in',
        '"$GUARD_SOURCE_ROOT"|"$GUARD_SOURCE_ROOT/"*)',
        (
            '    echo "[fastsurfer-prep] ERROR: the preparation root resolves inside '
            'the read-only source BIDS root $GUARD_SOURCE_ROOT." >&2; exit 1 ;;'
        ),
        "esac",
        'mkdir -p -- "$PREP_ROOT"',
    ]


def _source_manifest_lines(
    *, prep_root: str, runs: Sequence[T1RunFile], source_paths: Sequence[str]
) -> List[str]:
    """Write ``sources.sha256`` and verify it **before** any registration."""

    sources_file = posixpath.join(prep_root, "sources.sha256")
    entries = " ".join(
        shlex.quote(f"{run.sha256}  {source}")
        for run, source in zip(runs, source_paths)
    )
    return [
        f"SOURCES_FILE={shlex.quote(sources_file)}",
        f"printf '%s\\n' {entries} > \"$SOURCES_FILE\"",
        'sha256sum -c "$SOURCES_FILE"',
    ]


def _multi_run_commands(
    *,
    prep_root: str,
    runs: Sequence[T1RunFile],
    source_paths: Sequence[str],
    output_path: str,
) -> Tuple[List[str], List[str], List[str], str]:
    """``flirt`` alignment, ordered ``fslmerge`` and float ``fslmaths`` mean."""

    reference_path = source_paths[0]
    aligned_dir = posixpath.join(prep_root, "aligned")
    commands: List[str] = [f'mkdir -p -- {shlex.quote(aligned_dir)}']
    matrices: List[str] = []
    aligned: List[str] = []
    for run, source in zip(runs[1:], source_paths[1:]):
        matrix = posixpath.join(
            prep_root, f"{run.run_id}_to_{runs[0].run_id}.mat"
        )
        aligned_path = posixpath.join(aligned_dir, f"{run.run_id}_aligned.nii.gz")
        matrices.append(matrix)
        aligned.append(aligned_path)
        commands.append(
            "flirt -in "
            + shlex.quote(source)
            + " -ref "
            + shlex.quote(reference_path)
            + " -dof 6 -omat "
            + shlex.quote(matrix)
            + " -out "
            + shlex.quote(aligned_path)
        )
    merged = posixpath.join(prep_root, "merged.nii.gz")
    ordered = aligned + [reference_path]
    commands.append(
        "fslmerge -t "
        + shlex.quote(merged)
        + " "
        + " ".join(shlex.quote(path) for path in ordered)
    )
    commands.append(
        "fslmaths "
        + shlex.quote(merged)
        + " -Tmean "
        + shlex.quote(output_path)
        + " -odt float"
    )
    return commands, matrices, aligned, merged


def _single_run_commands(*, source_path: str, output_path: str, prep_root: str) -> List[str]:
    """Byte copy plus an explicit SHA-256 equality check."""

    return [
        f"cp -- {shlex.quote(source_path)} {shlex.quote(output_path)}",
        f"sha256sum -- {shlex.quote(output_path)} > "
        f"{shlex.quote(posixpath.join(prep_root, 'output.sha256'))}",
        'src_sha="$(sha256sum -- ' + shlex.quote(source_path) + " | cut -d' ' -f1)\"",
        'out_sha="$(sha256sum -- ' + shlex.quote(output_path) + " | cut -d' ' -f1)\"",
        (
            'if [ "$src_sha" != "$out_sha" ]; then echo "[fastsurfer-prep] ERROR: '
            'the single-run copy is not byte-identical to its source." >&2; '
            "exit 1; fi"
        ),
    ]


@boundary("spec_field_invalid", "build_t1_prep_plan")
def build_t1_prep_plan(
    *,
    config: Mapping[str, Any],
    work_root: str,
    source_bids_root: str,
    inventory_hash: str,
    subject: str,
    session: str,
    runs: Sequence[T1RunFile],
    geometry_approval_id: str,
    identity_approval_id: str,
    prep_root: str = "",
    single_run_exception: Optional[SingleRunException] = None,
    output_name: str = "",
) -> T1PrepPlan:
    """Build the T1 preparation plan (commands only; nothing is executed).

    The original BIDS tree is read-only: the plan reads sources from
    ``source_bids_root`` and writes only into the isolated work copy derived
    from ``work_root`` and ``inventory_hash``.
    """

    tool, tool_module = _read_t1_tool(config)
    subject_label = _require_label(subject, label="subject", code="t1_prep_plan_invalid")
    session_label = _require_label(session, label="session", code="t1_prep_plan_invalid")
    work = _require_remote_path(work_root, label="work_root")
    source_root = _require_remote_path(source_bids_root, label="source_bids_root")
    geometry = _require_label(
        geometry_approval_id, label="geometry_approval_id", code="t1_prep_plan_invalid"
    )
    identity = _require_label(
        identity_approval_id, label="identity_approval_id", code="t1_prep_plan_invalid"
    )

    run_list = tuple(runs)
    if not run_list:
        raise _refuse(
            "t1_runs_absent",
            f"session {subject_label}/{session_label} has no T1w run.",
            session=f"{subject_label}/{session_label}",
        )
    for run in run_list:
        if not _text(run.sha256):
            raise _refuse(
                "t1_run_hash_missing",
                f"run {run.run_id!r} of session {subject_label}/{session_label} "
                "carries no source SHA-256; the source manifest cannot be built.",
                session=f"{subject_label}/{session_label}",
                run_id=run.run_id,
            )
        _require_relative_run_path(run.relative_path, label="run.relative_path")

    prep_bids = prep_bids_root_for(work_root=work, inventory_hash=inventory_hash)
    resolved_prep_root = (
        _require_remote_path(prep_root, label="prep_root")
        if _text(prep_root)
        else prep_work_dir(
            prep_bids_root=prep_bids, subject=subject_label, session=session_label
        )
    )
    _assert_prep_path_allowed(
        resolved_prep_root, work_root=work, source_bids_root=source_root
    )

    anat_prefix = f"{subject_label}/{session_label}/anat/"
    if not resolved_prep_root.startswith(posixpath.join(prep_bids, anat_prefix.rstrip("/"))):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"the preparation root {resolved_prep_root!r} must live inside "
            f"{posixpath.join(prep_bids, anat_prefix.rstrip('/'))!r} so the derived "
            "average keeps the required stage-1 prefix.",
            prep_root=resolved_prep_root,
        )

    name = _text(output_name) or f"{subject_label}_{session_label}_T1w_avg.nii.gz"
    if not name.endswith((".nii", ".nii.gz")) or "/" in name or name.startswith("."):
        raise _refuse(
            "t1_prep_plan_invalid",
            f"output name {name!r} must be a NIfTI file name without a path.",
            output_name=name,
        )
    output_relative_path = posixpath.join(
        anat_prefix.rstrip("/"),
        posixpath.relpath(resolved_prep_root, posixpath.join(prep_bids, anat_prefix.rstrip("/"))),
        name,
    )
    output_path = posixpath.join(resolved_prep_root, name)
    source_paths = tuple(
        posixpath.join(source_root, run.relative_path) for run in run_list
    )

    commands: List[str] = _guard_lines(
        prep_root=resolved_prep_root, work_root=work, source_bids_root=source_root
    )
    commands.append(
        f"flirt -version > {shlex.quote(posixpath.join(resolved_prep_root, 'flirt_version.txt'))} 2>&1"
    )
    commands.extend(
        _source_manifest_lines(
            prep_root=resolved_prep_root, runs=run_list, source_paths=source_paths
        )
    )

    if len(run_list) == 1:
        _require_single_run_exception(
            single_run_exception, session_id=f"{subject_label}/{session_label}"
        )
        commands.extend(
            _single_run_commands(
                source_path=source_paths[0],
                output_path=output_path,
                prep_root=resolved_prep_root,
            )
        )
        return T1PrepPlan(
            subject=subject_label,
            session=session_label,
            mode=T1_PREP_SINGLE_COPY,
            runs=run_list,
            reference_run_id=run_list[0].run_id,
            source_bids_root=source_root,
            prep_bids_root=prep_bids,
            prep_root=resolved_prep_root,
            output_relative_path=output_relative_path,
            output_path=output_path,
            source_paths=source_paths,
            commands=tuple(commands),
            matrices=(),
            aligned_paths=(),
            merged_path="",
            tool=tool,
            tool_module=tool_module,
            geometry_approval_id=geometry,
            identity_approval_id=identity,
            single_run_exception=single_run_exception,
            notes=(
                "single_run_copy: the derived input is a byte copy of the single "
                "run and must hash identically.",
            ),
        )

    if single_run_exception is not None:
        raise _refuse(
            "t1_unexpected_single_run_exception",
            f"session {subject_label}/{session_label} declares a single-run "
            "exception but supplies several runs.",
            session=f"{subject_label}/{session_label}",
        )

    multi_commands, matrices, aligned, merged = _multi_run_commands(
        prep_root=resolved_prep_root,
        runs=run_list,
        source_paths=source_paths,
        output_path=output_path,
    )
    commands.extend(multi_commands)
    commands.append(
        f"sha256sum -- {shlex.quote(output_path)} > "
        f"{shlex.quote(posixpath.join(resolved_prep_root, 'output.sha256'))}"
    )

    return T1PrepPlan(
        subject=subject_label,
        session=session_label,
        mode=T1_PREP_MULTI,
        runs=run_list,
        reference_run_id=run_list[0].run_id,
        source_bids_root=source_root,
        prep_bids_root=prep_bids,
        prep_root=resolved_prep_root,
        output_relative_path=output_relative_path,
        output_path=output_path,
        source_paths=source_paths,
        commands=tuple(commands),
        matrices=tuple(matrices),
        aligned_paths=tuple(aligned),
        merged_path=merged,
        tool=tool,
        tool_module=tool_module,
        geometry_approval_id=geometry,
        identity_approval_id=identity,
        single_run_exception=None,
        notes=(
            "the reference run is never transformed; every other run is aligned "
            "to it with a named matrix and the merged stack is ordered "
            "aligned-then-reference. Only derived files are written into the "
            "work copy; the source BIDS tree is read-only.",
        ),
    )


def _require_single_run_exception(
    exception: Optional[SingleRunException], *, session_id: str
) -> None:
    if exception is None:
        raise _refuse(
            "t1_single_run_unapproved",
            f"session {session_id} has a single T1w run; a documented single-run "
            "exception with an explicit approval id is required.",
            session=session_id,
        )
    if not _text(exception.approval_id) or not _text(exception.reason):
        raise _refuse(
            "t1_single_run_unapproved",
            "the single-run exception needs both an approval id and a documented "
            "reason.",
            session=session_id,
        )


# ---------------------------------------------------------------------------
# Evidence verification
# ---------------------------------------------------------------------------


def _resolve_hash(actual_hashes: Any, path: str) -> Optional[str]:
    """Return the actual hash of *path* from a mapping or an injected function."""

    if callable(actual_hashes):
        try:
            value = actual_hashes(path)
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise _refuse(
                "t1_prep_hash_mismatch",
                f"the injected hasher could not hash {path!r}: {exc}.",
                path=path,
            ) from exc
        return _text(value).lower() or None
    if isinstance(actual_hashes, Mapping):
        value = actual_hashes.get(path)
        return _text(value).lower() or None
    raise _refuse(
        "t1_prep_evidence_invalid",
        "actual_hashes must be a mapping of path -> sha256 or a callable.",
    )


def _index_evidences(
    evidences: Sequence[Mapping[str, Any]], collector: RefusalCollector
) -> Dict[str, Mapping[str, Any]]:
    by_session: Dict[str, Mapping[str, Any]] = {}
    for index, evidence in enumerate(evidences):
        if not isinstance(evidence, Mapping):
            collector.add(
                "t1_prep_evidence_invalid", f"evidence {index} is not a mapping.",
                index=index,
            )
            continue
        session_key = _text(evidence.get("session_key"))
        if not session_key:
            collector.add(
                "t1_prep_evidence_invalid",
                f"evidence {index} names no session_key.",
                index=index,
            )
            continue
        if session_key in by_session:
            collector.add(
                "t1_prep_evidence_invalid",
                f"two evidence documents claim session {session_key!r}.",
                session=session_key,
            )
            continue
        by_session[session_key] = evidence
    return by_session


def _check_evidence_header(
    plan: T1PrepPlan, evidence: Mapping[str, Any], collector: RefusalCollector
) -> bool:
    if _text(evidence.get("schema")) != T1_PREP_EVIDENCE_SCHEMA:
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} has schema "
            f"{evidence.get('schema')!r}, expected {T1_PREP_EVIDENCE_SCHEMA!r}.",
            session=plan.session_id,
        )
        return False
    if _text(evidence.get("plan_hash")) != plan.plan_hash:
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} was produced for a different plan; "
            "the evidence does not link back to the plan that defines the sources, "
            "matrices and commands.",
            session=plan.session_id,
            recorded=_text(evidence.get("plan_hash")),
            expected=plan.plan_hash,
        )
        return False
    if _text(evidence.get("source_root")) != plan.source_bids_root:
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} names a different source BIDS root.",
            session=plan.session_id,
            recorded=_text(evidence.get("source_root")),
            expected=plan.source_bids_root,
        )
        return False
    if _text(evidence.get("prep_bids_root")) != plan.prep_bids_root:
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} names a different work-copy BIDS "
            "root.",
            session=plan.session_id,
            recorded=_text(evidence.get("prep_bids_root")),
            expected=plan.prep_bids_root,
        )
        return False
    if not _text(evidence.get("tool_version")):
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} records no tool version; the "
            "'flirt -version' output is required and its absence fails the "
            "preparation evidence.",
            session=plan.session_id,
        )
        return False
    return True


def _check_sources(
    plan: T1PrepPlan,
    evidence: Mapping[str, Any],
    actual_hashes: Any,
    collector: RefusalCollector,
) -> bool:
    declared_sources = evidence.get("sources")
    if not isinstance(declared_sources, Sequence) or isinstance(
        declared_sources, (str, bytes)
    ):
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} declares no source list.",
            session=plan.session_id,
        )
        return False
    declared = {
        (_text(item.get("run_id")), _text(item.get("relative_path"))): _text(
            item.get("sha256")
        ).lower()
        for item in declared_sources
        if isinstance(item, Mapping)
    }
    expected = {
        (run.run_id, run.relative_path): run.sha256.lower() for run in plan.runs
    }
    if declared != expected:
        collector.add(
            "t1_prep_evidence_invalid",
            f"the sources recorded for {plan.session_id!r} do not match the plan's "
            "runs.",
            session=plan.session_id,
            recorded=sorted(declared),
            expected=sorted(expected),
        )
        return False
    ok = True
    for run, source in zip(plan.runs, plan.source_paths):
        actual = _resolve_hash(actual_hashes, source)
        if actual is None or actual != run.sha256.lower():
            collector.add(
                "t1_prep_hash_mismatch",
                f"source {run.relative_path!r} of session {plan.session_id!r} hashes "
                f"{actual!r}, not the declared {run.sha256!r}.",
                session=plan.session_id,
                path=source,
                declared=run.sha256,
                actual=actual or "",
            )
            ok = False
    return ok


def _check_output(
    plan: T1PrepPlan,
    evidence: Mapping[str, Any],
    actual_hashes: Any,
    collector: RefusalCollector,
) -> Optional[str]:
    declared_output = _text(evidence.get("output_sha256")).lower()
    if not _SHA256_RE.match(declared_output):
        collector.add(
            "t1_prep_output_unverified",
            f"evidence for {plan.session_id!r} declares no valid output SHA-256.",
            session=plan.session_id,
        )
        return None
    if _text(evidence.get("output_relative_path")) != plan.output_relative_path:
        collector.add(
            "t1_prep_evidence_invalid",
            f"evidence for {plan.session_id!r} names a different output path.",
            session=plan.session_id,
            recorded=_text(evidence.get("output_relative_path")),
            expected=plan.output_relative_path,
        )
        return None
    actual_output = _resolve_hash(actual_hashes, plan.output_path)
    if actual_output is None or actual_output != declared_output:
        collector.add(
            "t1_prep_output_unverified",
            f"the derived average of session {plan.session_id!r} hashes "
            f"{actual_output!r}, not the self-claimed {declared_output!r}; a "
            "self-claimed hash is never trusted.",
            session=plan.session_id,
            path=plan.output_path,
            declared=declared_output,
            actual=actual_output or "",
        )
        return None
    source_hashes = {run.sha256.lower() for run in plan.runs}
    if plan.mode == T1_PREP_SINGLE_COPY:
        if declared_output != plan.runs[0].sha256.lower():
            collector.add(
                "t1_prep_hash_mismatch",
                f"the single-run copy of session {plan.session_id!r} is not "
                "byte-identical to its source.",
                session=plan.session_id,
                source=plan.runs[0].sha256,
                output=declared_output,
            )
            return None
    elif declared_output in source_hashes:
        collector.add(
            "t1_prep_hash_mismatch",
            f"the recorded average of session {plan.session_id!r} is byte-identical "
            "to one of its source runs.",
            session=plan.session_id,
            output=declared_output,
        )
        return None
    return declared_output


def _build_t1_runs(
    plan: T1PrepPlan, collector: RefusalCollector
) -> Optional[Tuple[T1Run, ...]]:
    runs: List[T1Run] = []
    for run in plan.runs:
        status = run.identity_status
        if status == IDENTITY_REJECTED:
            collector.add(
                "cohort_identity_rejected",
                f"run {run.run_id!r} of session {plan.session_id!r} was rejected by "
                "identity review.",
                session=plan.session_id,
                run_id=run.run_id,
            )
            return None
        if status != IDENTITY_APPROVED or run.identity_flags:
            collector.add(
                "cohort_identity_review_required",
                f"run {run.run_id!r} of session {plan.session_id!r} carries identity "
                f"status {status!r} and flags {list(run.identity_flags)}; only a "
                "clean approved run may enter a verified T1 input.",
                session=plan.session_id,
                run_id=run.run_id,
            )
            return None
        runs.append(run.to_t1_run())
    return tuple(runs)


@boundary("spec_field_invalid", "verify_t1_prep_evidence")
def verify_t1_prep_evidence(
    *,
    plans: Sequence[T1PrepPlan],
    evidences: Sequence[Mapping[str, Any]],
    actual_hashes: Any,
    pipeline_version: str = "",
) -> Tuple[T1Input, ...]:
    """Verify preparation evidence against **real** file hashes.

    Every declared source hash and the declared output hash must match a hash
    computed from the actual file; a self-claimed hash that no file matches is
    refused.  The evidence must link back to the plan it claims to implement
    (``plan_hash``, ``source_root`` and ``prep_bids_root``), and the returned
    :class:`T1Input` objects carry the plan's paths, matrices and commands as
    provenance.
    """

    collector = RefusalCollector()
    by_session = _index_evidences(tuple(evidences), collector)
    if collector:
        collector.raise_if_any()

    verified: List[T1Input] = []
    for plan in tuple(plans):
        evidence = by_session.get(plan.session_id)
        if evidence is None:
            collector.add(
                "t1_prep_evidence_invalid",
                f"no evidence document exists for session {plan.session_id!r}.",
                session=plan.session_id,
            )
            continue
        if not _check_evidence_header(plan, evidence, collector):
            continue
        if not _check_sources(plan, evidence, actual_hashes, collector):
            continue
        output_sha = _check_output(plan, evidence, actual_hashes, collector)
        if output_sha is None:
            continue
        runs = _build_t1_runs(plan, collector)
        if runs is None:
            continue
        verified.append(
            T1Input(
                subject=plan.subject,
                session=plan.session,
                runs=runs,
                average_relative_path=plan.output_relative_path,
                average_sha256=output_sha,
                averaging_method=APPROVED_AVERAGING_METHOD,
                provenance={
                    "tool": plan.tool,
                    "tool_module": plan.tool_module,
                    "tool_version": _text(evidence.get("tool_version")),
                    "plan_hash": plan.plan_hash,
                    "mode": plan.mode,
                    "source_root": plan.source_bids_root,
                    "prep_bids_root": plan.prep_bids_root,
                    "matrices": list(plan.matrices),
                    "commands": list(plan.commands),
                    "source_sha256": [
                        {"run_id": run.run_id, "sha256": run.sha256}
                        for run in plan.runs
                    ],
                },
                geometry_approval_id=plan.geometry_approval_id,
                identity_approval_id=plan.identity_approval_id,
                stream=FREESURFER_STREAM_CROSS_SECTIONAL,
                pipeline_version=_text(pipeline_version),
                single_run_exception=plan.single_run_exception,
            )
        )

    collector.raise_if_any()
    return tuple(verified)


#: Kept for the stage-2 facade and for callers that used the stage-2a name.
WorkflowRefusal = WorkflowRefusal
WorkflowRefused = WorkflowRefused
