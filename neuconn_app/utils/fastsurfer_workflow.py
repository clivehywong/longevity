"""FastSurfer cohort roster, image pin and run-specification wrapper.

Stage 2a of the HPC-WORKFLOW lane.  **Model plus file-safe helpers only**: no
Streamlit, no HPC connection, no subprocess, no container, no SLURM.  The only
filesystem access is a *supplied* BIDS root (directory listing) and an
optional participants CSV.

What this module owns
---------------------
* :class:`ImageMetadata` / :func:`build_image_pin` -- the target pin built from
  the non-duplicate ``hpc.fastsurfer.image`` configuration block plus an
  **explicit** SIF path and SIF hash supplied by the caller.  A registry digest
  is never a SIF hash, and neither is capability evidence.
* :func:`build_cohort_inventory` -- the cohort roster from a supplied BIDS root
  and a supplied participants table.  Nothing is hardcoded: no subject list, no
  path, no group.  Identity statuses are normalised through an explicit alias
  table; ``rejected``, ``unknown`` and conflicting records are **never**
  overridable by a pilot include list.
* :func:`build_fastsurfer_spec` / :func:`assert_same_roster` -- a thin wrapper
  over the stage-1 :func:`utils.fastsurfer_spec.build_spec` that projects the
  pinned SIF **and** the preparation work-copy BIDS root, with an explicit
  roster-immutability precheck.

T1 preparation lives in :mod:`utils.fastsurfer_t1` and QC in
:mod:`utils.fastsurfer_qc`; both are re-exported here as a convenience facade.
"""

from __future__ import annotations

import copy
import csv
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .fastsurfer_refusals import (
    WORKFLOW_REFUSAL_CODES,
    RefusalCollector,
    WorkflowRefusal,
    WorkflowRefused,
    workflow_refuse as _refuse,
)
from .fastsurfer_spec import (
    FREESURFER_STREAM_CROSS_SECTIONAL,
    IDENTITY_APPROVED,
    IDENTITY_REJECTED,
    IDENTITY_REVIEW_REQUIRED,
    INTENT_EXECUTE,
    INTENT_PLAN,
    FastSurferSpec,
    ImagePin,
    Refusal,
    SpecRefused,
    T1Input,
    boundary,
    build_spec,
    hash_payload,
    normalize_session_label,
    normalize_subject_label,
)

# Convenience facade over the focused stage-2 modules.
from .fastsurfer_qc import (  # noqa: F401 - re-exported facade
    CORTEX_VOLUME_RANGE_ML,
    HSVS_FINAL_FILES,
    MEAN_THICKNESS_RANGE_MM,
    QC_FAIL,
    QC_PASS,
    QC_REVIEW,
    SEG_INTERMEDIATE_FILES,
    QcFinding,
    QcReport,
    evaluate_fastsurfer_qc,
    list_subject_files,
    parse_stats_measures,
    read_subject_stats,
)
from .fastsurfer_t1 import (  # noqa: F401 - re-exported facade
    PREP_DIR_NAME,
    PREP_WORK_PREFIX,
    T1_PREP_EVIDENCE_SCHEMA,
    T1_PREP_METHOD,
    T1_PREP_MULTI,
    T1_PREP_SINGLE_COPY,
    T1_RUN_GLOBS,
    T1PrepPlan,
    T1RunFile,
    build_t1_prep_plan,
    enumerate_t1_runs,
    identify_run_case,
    prep_bids_root_for,
    prep_session_anat,
    prep_work_dir,
    sha256_path,
    verify_t1_prep_evidence,
)

__all__ = [
    "WORKFLOW_REFUSAL_CODES",
    "WorkflowRefusal",
    "WorkflowRefused",
    "IDENTITY_ALIASES",
    "IDENTITY_UNKNOWN",
    "IDENTITY_CONFLICT",
    "IDENTITY_MISSING",
    "normalize_identity_status",
    "IMAGE_DIGEST_KINDS",
    "ImageMetadata",
    "build_image_pin",
    "project_config_for_image",
    "project_config_for_run",
    "ParticipantRow",
    "read_participants",
    "CohortEntry",
    "CohortInventory",
    "build_cohort_inventory",
    "build_fastsurfer_spec",
    "assert_same_roster",
    "roster_session_keys",
    # facade re-exports
    "T1_RUN_GLOBS",
    "T1_PREP_METHOD",
    "T1_PREP_MULTI",
    "T1_PREP_SINGLE_COPY",
    "T1_PREP_EVIDENCE_SCHEMA",
    "PREP_DIR_NAME",
    "PREP_WORK_PREFIX",
    "T1RunFile",
    "T1PrepPlan",
    "sha256_path",
    "enumerate_t1_runs",
    "identify_run_case",
    "prep_bids_root_for",
    "prep_session_anat",
    "prep_work_dir",
    "build_t1_prep_plan",
    "verify_t1_prep_evidence",
    "QC_PASS",
    "QC_REVIEW",
    "QC_FAIL",
    "SEG_INTERMEDIATE_FILES",
    "HSVS_FINAL_FILES",
    "CORTEX_VOLUME_RANGE_ML",
    "MEAN_THICKNESS_RANGE_MM",
    "QcFinding",
    "QcReport",
    "parse_stats_measures",
    "evaluate_fastsurfer_qc",
    "list_subject_files",
    "read_subject_stats",
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_PLACEHOLDER_TOKENS = frozenset(
    {"", "-", "none", "null", "todo", "tbd", "unset", "unknown", "placeholder", "changeme"}
)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _is_placeholder_token(value: Any) -> bool:
    return _text(value).lower() in _PLACEHOLDER_TOKENS


def _require_remote_path(value: Any, *, label: str) -> str:
    text = _text(value)
    if not text:
        raise _refuse("image_metadata_invalid", f"{label} is required.", label=label)
    if any(token in text for token in ("\x00", "\n", "\r", "\t", " ")):
        raise _refuse(
            "image_metadata_invalid",
            f"{label} must not contain whitespace or control characters.",
            label=label,
            value=text,
        )
    if text.startswith("~") or not text.startswith("/"):
        raise _refuse(
            "image_metadata_invalid",
            f"{label} must be an absolute remote path; '~' is never expanded here.",
            label=label,
            value=text,
        )
    normalised = posixpath.normpath(text)
    if ".." in normalised.split("/"):
        raise _refuse(
            "image_metadata_invalid",
            f"{label} must not contain a '..' traversal segment.",
            label=label,
            value=text,
        )
    return normalised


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


# ---------------------------------------------------------------------------
# Identity status normalisation
# ---------------------------------------------------------------------------

#: The only accepted identity status spellings, after ``strip().lower()``.
IDENTITY_ALIASES: Mapping[str, str] = {
    "approved": IDENTITY_APPROVED,
    "approve": IDENTITY_APPROVED,
    "review": IDENTITY_REVIEW_REQUIRED,
    "review_required": IDENTITY_REVIEW_REQUIRED,
    "needs_review": IDENTITY_REVIEW_REQUIRED,
    "rejected": IDENTITY_REJECTED,
    "reject": IDENTITY_REJECTED,
}

#: Pseudo statuses used by the roster when no clean status exists.
IDENTITY_UNKNOWN = "unknown"
IDENTITY_CONFLICT = "conflict"
IDENTITY_MISSING = "missing"


def normalize_identity_status(raw: Any) -> str:
    """Normalise an identity status spelling.

    Comparison is ``strip().lower()`` against :data:`IDENTITY_ALIASES`.  Any
    other spelling -- including a case variant of a known word that is not in
    the table -- is ``unknown`` and is never overridable by a pilot include
    list.
    """

    return IDENTITY_ALIASES.get(_text(raw).lower(), IDENTITY_UNKNOWN)


# ---------------------------------------------------------------------------
# Image pin metadata
# ---------------------------------------------------------------------------

#: Which of the two configured digests becomes ``ImagePin.registry_digest``.
IMAGE_DIGEST_KINDS: Tuple[str, ...] = ("manifest", "index")

_DIGEST_NOTE = (
    "A registry digest is not a SIF hash and is not capability evidence: the "
    "SIF hash is supplied separately and capability evidence is supplied as "
    "recorded ImageCapabilityEvidence objects."
)


@dataclass(frozen=True)
class ImageMetadata:
    """The non-duplicate ``hpc.fastsurfer.image`` target-pin metadata."""

    reference: str
    image_version: str
    registry_index_digest: str
    manifest_digest: str
    manifest_platform: str = "linux/amd64"
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "notes", tuple(self.notes))

    @property
    def tag(self) -> str:
        """The tag part of the container reference (``repo:tag``)."""

        tail = _text(self.reference).rsplit("/", 1)[-1]
        return tail.rsplit(":", 1)[1] if ":" in tail else ""

    def digest(self, kind: str) -> str:
        if kind not in IMAGE_DIGEST_KINDS:
            raise _refuse(
                "image_metadata_invalid",
                f"digest kind must be one of {list(IMAGE_DIGEST_KINDS)}; got {kind!r}.",
                kind=str(kind),
            )
        return self.manifest_digest if kind == "manifest" else self.registry_index_digest

    def to_dict(self) -> Dict[str, Any]:
        return {
            "reference": self.reference,
            "image_version": self.image_version,
            "registry_index_digest": self.registry_index_digest,
            "manifest_digest": self.manifest_digest,
            "manifest_platform": self.manifest_platform,
            "notes": list(self.notes),
        }

    @classmethod
    @boundary("spec_field_invalid", "ImageMetadata.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "ImageMetadata":
        return cls(
            reference=str(payload.get("reference", "")),
            image_version=str(payload.get("image_version", "")),
            registry_index_digest=str(payload.get("registry_index_digest", "")),
            manifest_digest=str(payload.get("manifest_digest", "")),
            manifest_platform=str(payload.get("manifest_platform", "linux/amd64")),
            notes=tuple(payload.get("notes", ()) or ()),
        )

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "ImageMetadata":
        """Read ``hpc.fastsurfer.image`` from a supplied configuration."""

        hpc = config.get("hpc") if isinstance(config, Mapping) else None
        fastsurfer = hpc.get("fastsurfer") if isinstance(hpc, Mapping) else None
        image = fastsurfer.get("image") if isinstance(fastsurfer, Mapping) else None
        if not isinstance(image, Mapping):
            raise _refuse(
                "image_metadata_missing",
                "hpc.fastsurfer.image is not configured; the adaptive workflow never "
                "guesses an image.",
                key="hpc.fastsurfer.image",
            )
        collector = RefusalCollector()
        reference = _text(image.get("reference"))
        if not reference:
            collector.add(
                "image_metadata_missing",
                "hpc.fastsurfer.image.reference is required.",
                key="hpc.fastsurfer.image.reference",
            )
        elif any(token in reference for token in ("\x00", "\n", "\r", "\t", " ")):
            collector.add(
                "image_metadata_invalid",
                "hpc.fastsurfer.image.reference must not contain whitespace or "
                "control characters.",
                value=reference,
            )
        version = _text(image.get("image_version"))
        if not version:
            collector.add(
                "image_metadata_missing",
                "hpc.fastsurfer.image.image_version is required.",
                key="hpc.fastsurfer.image.image_version",
            )
        elif not _LABEL_RE.match(version):
            collector.add(
                "image_metadata_invalid",
                f"hpc.fastsurfer.image.image_version must match {_LABEL_RE.pattern}.",
                value=version,
            )
        digests: Dict[str, str] = {}
        for key in ("registry_index_digest", "manifest_digest"):
            value = _text(image.get(key)).lower()
            if not value:
                collector.add(
                    "image_metadata_missing",
                    f"hpc.fastsurfer.image.{key} is required.",
                    key=f"hpc.fastsurfer.image.{key}",
                )
                digests[key] = ""
                continue
            if not _DIGEST_RE.match(value):
                collector.add(
                    "image_metadata_invalid",
                    f"hpc.fastsurfer.image.{key} must look like 'sha256:<64 hex>'.",
                    key=key,
                    value=value,
                )
            digests[key] = value
        if (
            digests.get("registry_index_digest")
            and digests.get("manifest_digest")
            and digests["registry_index_digest"] == digests["manifest_digest"]
        ):
            collector.add(
                "image_digest_confusion",
                "the registry index digest and the linux/amd64 manifest digest are "
                "identical; they name different objects and may never be conflated.",
                digest=digests["manifest_digest"],
            )
        collector.raise_if_any()
        return cls(
            reference=reference,
            image_version=version,
            registry_index_digest=digests["registry_index_digest"],
            manifest_digest=digests["manifest_digest"],
            manifest_platform=_text(image.get("manifest_platform")) or "linux/amd64",
            notes=(_DIGEST_NOTE,),
        )


@boundary("spec_field_invalid", "build_image_pin")
def build_image_pin(
    *,
    config: Mapping[str, Any],
    sif_path: str,
    sif_sha256: str = "",
    digest_kind: str = "manifest",
    intent: str = INTENT_PLAN,
) -> ImagePin:
    """Build the stage-1 :class:`ImagePin` for the adaptive workflow.

    ``sif_path`` and ``sif_sha256`` are **explicit caller input**: the SIF is a
    different artefact from the registry image, so its hash can never be
    derived from configuration.  A real (``execute``) intent requires the SIF
    hash; a ``plan`` intent may omit it, and stage 1 then refuses any real
    execution for such a pin.
    """

    if intent not in (INTENT_PLAN, INTENT_EXECUTE):
        raise _refuse(
            "image_metadata_invalid",
            f"unknown intent {intent!r}; expected 'plan' or 'execute'.",
            intent=str(intent),
        )
    metadata = ImageMetadata.from_config(config)
    reference = _require_remote_path(sif_path, label="sif_path")
    digest = metadata.digest(digest_kind).lower()

    sif_hash = _text(sif_sha256).lower()
    if not sif_hash or _is_placeholder_token(sif_hash):
        if intent == INTENT_EXECUTE:
            raise _refuse(
                "image_sif_hash_required",
                "a real execution requires the SHA-256 of the SIF file that will be "
                "executed; it is never derived from the registry digest.",
                sif_path=reference,
            )
        sif_hash = ""
    else:
        sif_hash = _require_sha256(
            sif_hash, label="sif_sha256", code="image_metadata_invalid"
        )
        for label, configured in (
            ("registry index digest", metadata.registry_index_digest),
            ("manifest digest", metadata.manifest_digest),
        ):
            if configured and configured.split(":", 1)[1] == sif_hash:
                raise _refuse(
                    "image_digest_confusion",
                    f"the supplied SIF hash equals the configured {label}; a registry "
                    "digest is never a SIF hash.",
                    digest_kind=digest_kind,
                )

    pin = ImagePin(
        reference=reference,
        registry_digest=digest,
        sif_sha256=sif_hash,
        image_version=metadata.image_version,
        tag=metadata.tag,
    )
    pin.validate()
    return pin


def project_config_for_run(
    config: Mapping[str, Any], *, sif_path: str, bids_root: str = ""
) -> Dict[str, Any]:
    """Return a copy of *config* whose image path (and optionally BIDS root) is set.

    The adaptive workflow pins its own SIF and prepares its inputs in a work
    copy, so the configuration handed to :func:`utils.fastsurfer_spec.build_spec`
    must name that SIF and that **preparation** BIDS root -- stage 1 refuses a
    pin whose reference differs from ``hpc.singularity_images.fastsurfer`` and
    resolves every T1 path against ``hpc.remote_paths.bids``.  Nothing else is
    touched and the supplied configuration is never mutated.
    """

    reference = _require_remote_path(sif_path, label="sif_path")
    projected = copy.deepcopy(dict(config))
    hpc = projected.setdefault("hpc", {})
    if not isinstance(hpc, dict):
        raise _refuse(
            "image_metadata_invalid", "hpc must be a mapping in the supplied configuration."
        )
    images = hpc.setdefault("singularity_images", {})
    if not isinstance(images, dict):
        raise _refuse(
            "image_metadata_invalid",
            "hpc.singularity_images must be a mapping in the supplied configuration.",
        )
    images["fastsurfer"] = reference
    if _text(bids_root):
        remote = hpc.setdefault("remote_paths", {})
        if not isinstance(remote, dict):
            raise _refuse(
                "image_metadata_invalid",
                "hpc.remote_paths must be a mapping in the supplied configuration.",
            )
        remote["bids"] = _require_remote_path(bids_root, label="bids_root")
    return projected


def project_config_for_image(config: Mapping[str, Any], sif_path: str) -> Dict[str, Any]:
    """Project only the pinned image path (kept for callers that need nothing else)."""

    return project_config_for_run(config, sif_path=sif_path)


# ---------------------------------------------------------------------------
# Participants
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParticipantRow:
    """One row of a supplied participants table."""

    subject: str
    session: str = ""
    group: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "raw", dict(self.raw))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subject": self.subject,
            "session": self.session,
            "group": self.group,
            "raw": dict(self.raw),
        }


def _read_participant_rows(source: Any) -> List[Mapping[str, Any]]:
    if isinstance(source, (str, Path)):
        path = Path(source)
        try:
            with path.open("r", encoding="utf-8", newline="") as handle:
                return [dict(item) for item in csv.DictReader(handle)]
        except OSError as exc:
            raise _refuse(
                "cohort_participants_unreadable",
                f"the participants table at {path} could not be read: {exc}.",
                path=str(path),
            ) from exc
    if isinstance(source, Mapping):
        raise _refuse(
            "cohort_participants_unreadable",
            "the participants table must be a sequence of rows or a CSV path, not a "
            "single mapping.",
        )
    if isinstance(source, Sequence):
        rows: List[Mapping[str, Any]] = []
        for index, item in enumerate(source):
            if not isinstance(item, Mapping):
                raise _refuse(
                    "cohort_row_invalid",
                    f"participants row {index} is not a mapping.",
                    index=index,
                )
            rows.append(dict(item))
        return rows
    raise _refuse(
        "cohort_participants_unreadable",
        "the participants table must be a sequence of rows or a CSV path.",
    )


def read_participants(
    source: Any,
    *,
    subject_column: str = "participant_id",
    session_column: str = "session",
    group_column: str = "group",
) -> Tuple[ParticipantRow, ...]:
    """Read a participants table from dict rows or from a CSV path.

    No path is hardcoded: *source* is either a sequence of mappings or a path
    the caller supplies.  Column names are parameters with BIDS-standard
    defaults.
    """

    parsed: List[ParticipantRow] = []
    for index, row in enumerate(_read_participant_rows(source)):
        subject = normalize_subject_label(row.get(subject_column))
        if not subject:
            raise _refuse(
                "cohort_row_invalid",
                f"participants row {index} has no {subject_column!r} value.",
                index=index,
                column=subject_column,
            )
        session_raw = _text(row.get(session_column))
        parsed.append(
            ParticipantRow(
                subject=subject,
                session=normalize_session_label(session_raw) if session_raw else "",
                group=_text(row.get(group_column)),
                raw=row,
            )
        )
    return tuple(parsed)


# ---------------------------------------------------------------------------
# Cohort inventory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CohortEntry:
    """One session of the cohort, with its inclusion verdict."""

    subject: str
    session: str
    group: str
    bids_path: str
    present_on_disk: bool
    identity_status: str
    included: bool = False
    identity_overridable: bool = True
    identity_approval_id: str = ""
    identity_flags: Tuple[str, ...] = ()
    pilot_approval_id: str = ""
    pilot_reason: str = ""
    single_session_subject: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "identity_flags", tuple(self.identity_flags))

    @property
    def key(self) -> Tuple[str, str]:
        return (self.subject, self.session)

    @property
    def session_id(self) -> str:
        return f"{self.subject}/{self.session}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subject": self.subject,
            "session": self.session,
            "group": self.group,
            "bids_path": self.bids_path,
            "present_on_disk": self.present_on_disk,
            "identity_status": self.identity_status,
            "included": self.included,
            "identity_overridable": self.identity_overridable,
            "identity_approval_id": self.identity_approval_id,
            "identity_flags": list(self.identity_flags),
            "pilot_approval_id": self.pilot_approval_id,
            "pilot_reason": self.pilot_reason,
            "single_session_subject": self.single_session_subject,
        }

    @classmethod
    @boundary("spec_field_invalid", "CohortEntry.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "CohortEntry":
        return cls(
            subject=str(payload.get("subject", "")),
            session=str(payload.get("session", "")),
            group=str(payload.get("group", "")),
            bids_path=str(payload.get("bids_path", "")),
            present_on_disk=bool(payload.get("present_on_disk", False)),
            identity_status=str(payload.get("identity_status", "")),
            included=bool(payload.get("included", False)),
            identity_overridable=bool(payload.get("identity_overridable", True)),
            identity_approval_id=str(payload.get("identity_approval_id", "")),
            identity_flags=tuple(payload.get("identity_flags", ()) or ()),
            pilot_approval_id=str(payload.get("pilot_approval_id", "")),
            pilot_reason=str(payload.get("pilot_reason", "")),
            single_session_subject=bool(payload.get("single_session_subject", False)),
        )


@dataclass(frozen=True)
class CohortInventory:
    """The cohort roster plus every structured reason a session was refused."""

    entries: Tuple[CohortEntry, ...] = ()
    refusals: Tuple[WorkflowRefusal, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "refusals", tuple(self.refusals))

    @property
    def included(self) -> Tuple[CohortEntry, ...]:
        return tuple(entry for entry in self.entries if entry.included)

    @property
    def excluded(self) -> Tuple[CohortEntry, ...]:
        return tuple(entry for entry in self.entries if not entry.included)

    def session_keys(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(sorted(entry.key for entry in self.included))

    def refusals_for(self, session_id: str) -> Tuple[WorkflowRefusal, ...]:
        return tuple(
            refusal
            for refusal in self.refusals
            if refusal.details.get("session") == session_id
        )

    @property
    def inventory_hash(self) -> str:
        """Stable identity of this roster; keys the T1 preparation work copy."""

        return hash_payload(
            {
                "entries": [entry.to_dict() for entry in self.entries],
                "refusals": [refusal.to_dict() for refusal in self.refusals],
            }
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entries": [entry.to_dict() for entry in self.entries],
            "refusals": [refusal.to_dict() for refusal in self.refusals],
        }

    @classmethod
    @boundary("spec_field_invalid", "CohortInventory.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "CohortInventory":
        return cls(
            entries=tuple(
                CohortEntry.from_dict(item) for item in payload.get("entries", ()) or ()
            ),
            refusals=tuple(
                WorkflowRefusal(
                    code=str(item.get("code", "")),
                    message=str(item.get("message", "")),
                    details=dict(item.get("details", {}) or {}),
                )
                for item in payload.get("refusals", ()) or ()
            ),
        )


def _normalise_pilot_includes(
    pilot_includes: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[Tuple[str, str], Mapping[str, Any]], Tuple[WorkflowRefusal, ...]]:
    """Index the pilot include list, refusing an entry without approval/reason."""

    indexed: Dict[Tuple[str, str], Mapping[str, Any]] = {}
    refusals: List[WorkflowRefusal] = []
    for index, item in enumerate(pilot_includes):
        if not isinstance(item, Mapping):
            refusals.append(
                WorkflowRefusal(
                    code="cohort_pilot_approval_missing",
                    message=f"pilot include entry {index} is not a mapping.",
                    details={"index": index},
                )
            )
            continue
        subject = normalize_subject_label(item.get("subject"))
        session_raw = _text(item.get("session"))
        session = normalize_session_label(session_raw) if session_raw else ""
        approval_id = _text(item.get("approval_id"))
        reason = _text(item.get("reason"))
        if not subject or not session:
            refusals.append(
                WorkflowRefusal(
                    code="cohort_pilot_approval_missing",
                    message=(
                        f"pilot include entry {index} must name a subject and a "
                        "session."
                    ),
                    details={"index": index},
                )
            )
            continue
        if not approval_id or not reason:
            refusals.append(
                WorkflowRefusal(
                    code="cohort_pilot_approval_missing",
                    message=(
                        f"pilot include entry for {subject}/{session} needs both an "
                        "approval id and a documented reason; a pilot include list is "
                        "never a silent override."
                    ),
                    details={
                        "subject": subject,
                        "session": f"{subject}/{session}",
                        "approval_id": approval_id,
                        "reason": reason,
                    },
                )
            )
            continue
        indexed[(subject, session)] = dict(item)
    return indexed, tuple(refusals)


def _index_identity_records(
    identity_records: Sequence[Mapping[str, Any]],
) -> Tuple[Dict[Tuple[str, str], List[Mapping[str, Any]]], Dict[str, List[Mapping[str, Any]]]]:
    """Index identity records by session and by subject, keeping every record."""

    by_session: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    by_subject: Dict[str, List[Mapping[str, Any]]] = {}
    for item in identity_records:
        if not isinstance(item, Mapping):
            continue
        subject = normalize_subject_label(item.get("subject"))
        if not subject:
            continue
        session_raw = _text(item.get("session"))
        if session_raw:
            by_session.setdefault(
                (subject, normalize_session_label(session_raw)), []
            ).append(dict(item))
        else:
            by_subject.setdefault(subject, []).append(dict(item))
    return by_session, by_subject


@dataclass(frozen=True)
class _IdentityVerdict:
    """The resolved identity decision for one session."""

    status: str
    overridable: bool
    approval_id: str
    flags: Tuple[str, ...]
    refusal_code: str = ""
    detail: str = ""


def _resolve_identity(
    records: Sequence[Mapping[str, Any]],
) -> _IdentityVerdict:
    """Resolve every applicable identity record into one verdict.

    A subject-level ``rejected`` overrides a session-level ``approved``.  An
    unknown spelling and any disagreement between records are **not**
    overridable by a pilot include list.
    """

    if not records:
        return _IdentityVerdict(
            status=IDENTITY_MISSING,
            overridable=True,
            approval_id="",
            flags=(),
            refusal_code="cohort_identity_status_missing",
            detail="no identity record exists; omission fails closed as "
            "review_required.",
        )
    statuses = {normalize_identity_status(item.get("status")) for item in records}
    flags = tuple(
        str(flag)
        for item in records
        for flag in (item.get("flags", ()) or ())
    )
    approval_id = next(
        (_text(item.get("approval_id")) for item in records if _text(item.get("approval_id"))),
        "",
    )
    if IDENTITY_REJECTED in statuses:
        return _IdentityVerdict(
            status=IDENTITY_REJECTED,
            overridable=False,
            approval_id=approval_id,
            flags=flags,
            refusal_code="cohort_identity_rejected",
            detail="a rejected identity record applies; a rejected identity is never "
            "overridden, not even by a pilot include list.",
        )
    if IDENTITY_UNKNOWN in statuses:
        return _IdentityVerdict(
            status=IDENTITY_UNKNOWN,
            overridable=False,
            approval_id=approval_id,
            flags=flags,
            refusal_code="cohort_identity_unknown",
            detail="an identity record carries a status spelling that is not in the "
            "accepted alias table; an unknown status is never overridable.",
        )
    if len(statuses) > 1:
        return _IdentityVerdict(
            status=IDENTITY_CONFLICT,
            overridable=False,
            approval_id=approval_id,
            flags=flags,
            refusal_code="cohort_identity_conflict",
            detail=f"the applicable identity records disagree ({sorted(statuses)}); a "
            "conflict is never overridable.",
        )
    status = next(iter(statuses))
    if status == IDENTITY_APPROVED and flags:
        return _IdentityVerdict(
            status=IDENTITY_REVIEW_REQUIRED,
            overridable=True,
            approval_id=approval_id,
            flags=flags,
            refusal_code="cohort_identity_review_required",
            detail=f"the session is marked approved but still carries flags {list(flags)}.",
        )
    if status == IDENTITY_REVIEW_REQUIRED:
        return _IdentityVerdict(
            status=IDENTITY_REVIEW_REQUIRED,
            overridable=True,
            approval_id=approval_id,
            flags=flags,
            refusal_code="cohort_identity_review_required",
            detail="the session is flagged for identity review; an approved decision "
            "is required.",
        )
    return _IdentityVerdict(
        status=IDENTITY_APPROVED, overridable=True, approval_id=approval_id, flags=flags
    )


def _parse_exclusions(exclusions: Sequence[str]) -> Tuple[set, set]:
    subjects: set = set()
    sessions: set = set()
    for item in exclusions:
        text = _text(item)
        if not text:
            continue
        parts = text.split("/")
        subject_label = normalize_subject_label(parts[0])
        if len(parts) >= 2:
            sessions.add((subject_label, normalize_session_label(parts[1])))
        else:
            subjects.add(subject_label)
    return subjects, sessions


def _requested_sessions(
    rows: Sequence[ParticipantRow], root: Path
) -> Dict[str, Dict[str, str]]:
    requested: Dict[str, Dict[str, str]] = {}
    for row in rows:
        if row.session:
            sessions = [row.session]
        else:
            subject_dir = root / row.subject
            sessions = (
                sorted(
                    entry.name
                    for entry in subject_dir.glob("ses-*")
                    if entry.is_dir()
                )
                if subject_dir.is_dir()
                else []
            )
        if not sessions:
            requested.setdefault(row.subject, {}).setdefault("", row.group)
            continue
        for session in sessions:
            requested.setdefault(row.subject, {}).setdefault(session, row.group)
    return requested


@boundary("spec_field_invalid", "build_cohort_inventory")
def build_cohort_inventory(
    *,
    bids_root: Any,
    participants: Any,
    exclusions: Sequence[str] = (),
    identity_records: Sequence[Mapping[str, Any]] = (),
    pilot_includes: Sequence[Mapping[str, Any]] = (),
    subject_column: str = "participant_id",
    session_column: str = "session",
    group_column: str = "group",
    require_two_sessions: bool = True,
) -> CohortInventory:
    """Build the cohort roster from a supplied BIDS root and participants table.

    Fail-closed rules:

    * a session that is not present on disk is refused;
    * a subject named in *exclusions* is refused;
    * identity records are normalised through :data:`IDENTITY_ALIASES`; an
      unknown spelling, a ``rejected`` record (at any level) and any
      disagreement between records are **never** overridable;
    * a single-session subject is excluded from the default group cohort;
    * a separately approved pilot include list may override only the
      overridable refusals, and every entry needs an approval id **and** a
      reason.
    """

    root = Path(bids_root)
    rows = read_participants(
        participants,
        subject_column=subject_column,
        session_column=session_column,
        group_column=group_column,
    )
    pilot_index, pilot_refusals = _normalise_pilot_includes(tuple(pilot_includes))
    identity_by_session, identity_by_subject = _index_identity_records(
        tuple(identity_records)
    )
    exclusion_subjects, exclusion_sessions = _parse_exclusions(exclusions)
    requested = _requested_sessions(rows, root)

    collector = RefusalCollector()
    collector.extend(pilot_refusals)
    entries: List[CohortEntry] = []

    for subject in sorted(requested):
        pairs = requested[subject]
        present_sessions = [
            session
            for session in pairs
            if session and (root / subject / session / "anat").is_dir()
        ]
        single_session_subject = len(present_sessions) == 1
        for session in sorted(pairs):
            group = pairs[session]
            if not session:
                collector.add(
                    "cohort_session_absent",
                    f"subject {subject} has no session directory on disk under the "
                    "supplied BIDS root.",
                    subject=subject,
                    session=subject,
                )
                continue
            entries.append(
                _build_entry(
                    root=root,
                    subject=subject,
                    session=session,
                    group=group,
                    single_session_subject=single_session_subject,
                    identity_by_session=identity_by_session,
                    identity_by_subject=identity_by_subject,
                    exclusion_subjects=exclusion_subjects,
                    exclusion_sessions=exclusion_sessions,
                    pilot=pilot_index.get((subject, session)),
                    require_two_sessions=require_two_sessions,
                    collector=collector,
                )
            )

    return CohortInventory(entries=tuple(entries), refusals=collector.items)


def _build_entry(
    *,
    root: Path,
    subject: str,
    session: str,
    group: str,
    single_session_subject: bool,
    identity_by_session: Mapping[Tuple[str, str], List[Mapping[str, Any]]],
    identity_by_subject: Mapping[str, List[Mapping[str, Any]]],
    exclusion_subjects: set,
    exclusion_sessions: set,
    pilot: Optional[Mapping[str, Any]],
    require_two_sessions: bool,
    collector: RefusalCollector,
) -> CohortEntry:
    session_id = f"{subject}/{session}"
    present = (root / subject / session / "anat").is_dir()
    records = list(identity_by_session.get((subject, session), ())) + list(
        identity_by_subject.get(subject, ())
    )
    verdict = _resolve_identity(records)
    pilot_approval = _text(pilot.get("approval_id")) if pilot else ""
    pilot_reason = _text(pilot.get("reason")) if pilot else ""

    refusals: List[WorkflowRefusal] = []
    if not present:
        refusals.append(
            WorkflowRefusal(
                code="cohort_session_absent",
                message=(
                    f"session {session_id} is not present on disk (no anat directory "
                    "under the supplied BIDS root)."
                ),
                details={"subject": subject, "session": session_id},
            )
        )
    else:
        if subject in exclusion_subjects or (subject, session) in exclusion_sessions:
            refusals.append(
                WorkflowRefusal(
                    code="cohort_subject_excluded",
                    message=f"session {session_id} is named in the supplied exclusion "
                    "list.",
                    details={"subject": subject, "session": session_id},
                )
            )
        if verdict.refusal_code:
            refusals.append(
                WorkflowRefusal(
                    code=verdict.refusal_code,
                    message=f"session {session_id}: {verdict.detail}",
                    details={
                        "subject": subject,
                        "session": session_id,
                        "identity_status": verdict.status,
                        "flags": list(verdict.flags),
                        "overridable": verdict.overridable,
                    },
                )
            )
        if require_two_sessions and single_session_subject:
            refusals.append(
                WorkflowRefusal(
                    code="cohort_single_session_unapproved",
                    message=(
                        f"subject {subject} has a single session on disk; the default "
                        "group cohort excludes single-session subjects unless an "
                        "explicit pilot approval names them."
                    ),
                    details={"subject": subject, "session": session_id},
                )
            )

    overridable = all(
        refusal.details.get("overridable", True) for refusal in refusals
    )
    if refusals and pilot is not None and overridable:
        for refusal in refusals:
            collector.add(
                refusal.code,
                refusal.message,
                **{
                    **dict(refusal.details),
                    "overridden_by_pilot": pilot_approval,
                    "pilot_reason": pilot_reason,
                },
            )
        included = True
    else:
        collector.extend(refusals)
        included = not refusals

    return CohortEntry(
        subject=subject,
        session=session,
        group=group,
        bids_path=f"{subject}/{session}",
        present_on_disk=present,
        identity_status=verdict.status,
        included=included,
        identity_overridable=verdict.overridable,
        identity_approval_id=verdict.approval_id,
        identity_flags=verdict.flags,
        pilot_approval_id=pilot_approval,
        pilot_reason=pilot_reason,
        single_session_subject=single_session_subject,
    )


# ---------------------------------------------------------------------------
# Spec wrapper and roster precheck
# ---------------------------------------------------------------------------


def roster_session_keys(spec: FastSurferSpec) -> Tuple[str, ...]:
    """The sorted ``sub-<id>/ses-<id>`` keys of a spec's roster."""

    return tuple(sorted(session.session_id for session in spec.sessions))


@boundary("spec_field_invalid", "build_fastsurfer_spec")
def build_fastsurfer_spec(
    *,
    config: Mapping[str, Any],
    image_pin: ImagePin,
    sessions: Sequence[T1Input],
    geometry_ledger_id: str,
    identity_ledger_id: str,
    prep_bids_root: str,
    pipeline_version: str = "",
    stream: str = FREESURFER_STREAM_CROSS_SECTIONAL,
    legacy_exception_approval_id: str = "",
    notes: Sequence[str] = (),
) -> FastSurferSpec:
    """Build a validated :class:`FastSurferSpec` for the adaptive workflow.

    The configuration is projected so that ``hpc.singularity_images.fastsurfer``
    names the **pinned SIF** and ``hpc.remote_paths.bids`` names the
    **preparation work-copy BIDS root** -- never the original, read-only BIDS
    tree.  Nothing else in the configuration is touched.

    **Roster immutability.** ``batch_hash`` and ``spec_hash`` cover the roster,
    and the persisted scheduler state is bound to ``spec_hash``.  A roster
    change therefore requires a **new spec and a new run state**, never a
    mutation of an existing one; per-session output roots are keyed on
    ``session_hash``, so an existing session root never moves.  Use
    :func:`assert_same_roster` as the narrow precheck before anything is
    submitted.
    """

    projected = project_config_for_run(
        config, sif_path=image_pin.reference, bids_root=prep_bids_root
    )
    version = _text(pipeline_version) or _text(image_pin.image_version)
    return build_spec(
        config=projected,
        stream=stream,
        pipeline_version=version,
        image=image_pin,
        sessions=tuple(sessions),
        geometry_ledger_id=geometry_ledger_id,
        identity_ledger_id=identity_ledger_id,
        legacy_exception_approval_id=legacy_exception_approval_id,
        notes=tuple(notes),
    )


def assert_same_roster(
    *,
    spec: FastSurferSpec,
    expected_batch_hash: str = "",
    expected_session_keys: Sequence[str] = (),
) -> None:
    """Refuse a roster change with an actionable message.

    A spec-hash mismatch caused by a roster change must never surface as an
    opaque ``stale_state``: this precheck names the added and removed sessions
    and states that the roster is immutable for the lifetime of a spec.
    """

    recorded_keys = tuple(sorted(str(item) for item in expected_session_keys))
    current_keys = roster_session_keys(spec)
    if recorded_keys and recorded_keys != current_keys:
        added = sorted(set(current_keys) - set(recorded_keys))
        removed = sorted(set(recorded_keys) - set(current_keys))
        raise SpecRefused(
            (
                Refusal(
                    code="spec_hash_mismatch",
                    message=(
                        "the session roster changed: the roster is immutable for the "
                        "lifetime of a spec, so a roster change requires a NEW spec "
                        "and a NEW run state (never a mutation of the running one). "
                        f"Added: {added or 'none'}; removed: {removed or 'none'}."
                    ),
                    details={
                        "added": added,
                        "removed": removed,
                        "recorded_session_keys": list(recorded_keys),
                        "current_session_keys": list(current_keys),
                        "spec_hash": spec.spec_hash,
                        "batch_hash": spec.batch_hash,
                    },
                ),
            )
        )
    if _text(expected_batch_hash) and _text(expected_batch_hash) != spec.batch_hash:
        raise SpecRefused(
            (
                Refusal(
                    code="spec_hash_mismatch",
                    message=(
                        "the recorded batch hash does not match this spec's roster. "
                        "The roster is immutable for the lifetime of a spec: build a "
                        "NEW spec and a NEW run state instead of mutating the running "
                        "one."
                    ),
                    details={
                        "recorded_batch_hash": _text(expected_batch_hash),
                        "current_batch_hash": spec.batch_hash,
                        "spec_hash": spec.spec_hash,
                        "current_session_keys": list(current_keys),
                    },
                ),
            )
        )
