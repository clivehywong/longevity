"""Pure, versioned FastSurfer cross-sectional run specification.

Stage 1 backend, module 1 of 4.  **Data and validation only**: no Streamlit, no
NIfTI, no HPC connection, no subprocess, no filesystem access.  Every path,
account, group, module and resource value is derived from a **supplied**
configuration mapping; nothing is hardcoded.

Upstream CLI contract (verified, not assumed)
---------------------------------------------
The renderer-owned flags come from the public FastSurfer launcher
``Deep-MI/FastSurfer`` ``run_fastsurfer.sh`` (branch ``dev``), usage block:

* ``--sd <subjects_dir>``  -- "Output directory ``$SUBJECTS_DIR``"; the subject
  directory FastSurfer writes is ``$sd/$sid``.
* ``--sid <subject_id>``   -- "Subject ID to create directory inside
  ``$SUBJECTS_DIR``".
* ``--t1 <t1_path>``       -- "T1 full head input ... Requires an ABSOLUTE
  Path!".
* ``--fs_license <freesurfer_license_path>`` -- FreeSurfer license key file.
* ``--seg_only``           -- "Run only FastSurferVINN (generate segmentation,
  do not run surface pipeline)".
* ``--surf_only``          -- "Run surface pipeline only. The segmentation input
  has to exist already in this case."
* ``--device <device>``    -- ``auto`` / ``cpu`` / ``cuda`` / ``cuda:1`` / ``mps``.

Evidence: https://github.com/Deep-MI/FastSurfer/blob/dev/run_fastsurfer.sh and
https://github.com/Deep-MI/FastSurfer/blob/dev/doc/overview/modules/SURFACE.md
(the latter documents ``run_fastsurfer.sh --surf_only --sd <subjects_dir> --sid
<subject_id> --fs_license <freesurfer_license_path>``, i.e. the surface stage
takes **no** ``--t1``).

Sources of truth
----------------
* stage resources, pools, modules and per-workload concurrency come from the
  existing ``hpc.resources`` block (``workloads.fastsurfer_seg`` /
  ``workloads.fastsurfer_surf``, ``allowed_partitions``, ``gpu_partitions``,
  ``cpu_partitions``, ``modules``);
* remote paths come from ``hpc.remote_paths``; account / group / umask from
  ``hpc.slurm.account`` / ``hpc.slurm.file_group`` / ``hpc.slurm.umask``.  The
  **single** fallback rule is: an absent ``hpc.slurm.file_group`` falls back to
  ``hpc.slurm.account``.  There is no other fallback;
* the legacy ``hpc.slurm.fastsurfer_*`` keys and the global
  ``hpc.slurm.max_concurrent_jobs`` are **not** read by this backend;
* ``hpc.fastsurfer`` is an optional block holding only non-duplicate metadata:
  the container entrypoint and per-stage extra arguments.  Capability evidence
  is never read from configuration strings -- it is supplied as
  :class:`ImageCapabilityEvidence` objects.

Hashing
-------
* :func:`backend_config_projection` is the exact, documented projection of the
  configuration keys this backend reads; :attr:`FastSurferSpec.config_hash` is
  the canonical hash of that projection, so a raw and a hydrated configuration
  with identical values hash identically and adding unrelated keys changes
  nothing.
* :attr:`T1Input.session_hash` covers one session's T1 manifest, its identity
  and geometry approvals, the stream and the pipeline version -- never the
  session roster and never the spec notes.  Output roots use ``session_hash``,
  so adding a session never moves an existing session's root.
* :attr:`FastSurferSpec.batch_hash` covers the whole roster and is the run
  identity used by the scheduler.

Fail-closed rules
-----------------
Every refusal is a structured :class:`Refusal`.  In particular an unknown or
unverified capability never produces a script, synthetic evidence is refused
for real execution, and an image pin that still carries a placeholder can never
be capability-verified -- so no script can be produced for such a pin in any
intent.
"""

from __future__ import annotations

import functools
import hashlib
import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "SPEC_SCHEMA_VERSION",
    "FREESURFER_STREAM_CROSS_SECTIONAL",
    "SUPPORTED_STREAMS",
    "STAGE_SEG",
    "STAGE_SURF",
    "STAGE_ORDER",
    "STAGE_DEVICE_CLASS",
    "STAGE_WORKLOAD_KEY",
    "STAGE_STRUCTURAL_FLAG",
    "DEVICE_CLASS_GPU",
    "DEVICE_CLASS_CPU",
    "DEVICE_VALUES",
    "DEVICE_FOR_CLASS",
    "RENDERER_OWNED_FLAGS",
    "FORBIDDEN_EXTRA_FLAGS",
    "INTENT_PLAN",
    "INTENT_EXECUTE",
    "EVIDENCE_SYNTHETIC",
    "EVIDENCE_RECORDED",
    "EVIDENCE_KINDS",
    "APPROVED_AVERAGING_METHOD",
    "IDENTITY_APPROVED",
    "IDENTITY_REVIEW_REQUIRED",
    "IDENTITY_REJECTED",
    "IDENTITY_STATUSES",
    "LEGACY_ONLY_VERSIONS",
    "PLACEHOLDER_TOKENS",
    "UNORDERED_METADATA_KEYS",
    "MEMORY_RE",
    "PARTITION_RE",
    "ATTEMPT_ID_RE",
    "GRES_RE",
    "REFUSAL_CODES",
    "FastSurferError",
    "boundary",
    "SpecRefused",
    "Refusal",
    "canonical_json",
    "sha256_text",
    "hash_payload",
    "parse_slurm_time",
    "assert_within_root",
    "normalize_subject_label",
    "normalize_session_label",
    "ImagePin",
    "ImageCapabilityEvidence",
    "CapabilityEvidenceSet",
    "assert_image_capability",
    "NodeCapability",
    "PoolCapability",
    "PoolSelection",
    "ModuleSet",
    "StageConfig",
    "RemotePaths",
    "T1Run",
    "SingleRunException",
    "T1Input",
    "FastSurferSpec",
    "backend_config_projection",
    "build_spec",
]

#: Bumped on any structural change to the spec document.
SPEC_SCHEMA_VERSION = 2

FREESURFER_STREAM_CROSS_SECTIONAL = "cross_sectional"
SUPPORTED_STREAMS: Tuple[str, ...] = (FREESURFER_STREAM_CROSS_SECTIONAL,)

STAGE_SEG = "seg"
STAGE_SURF = "surf"
STAGE_ORDER: Tuple[str, ...] = (STAGE_SEG, STAGE_SURF)

DEVICE_CLASS_GPU = "gpu"
DEVICE_CLASS_CPU = "cpu"

#: Device class per stage.  Structural: configuration may never change it.
STAGE_DEVICE_CLASS: Mapping[str, str] = {
    STAGE_SEG: DEVICE_CLASS_GPU,
    STAGE_SURF: DEVICE_CLASS_CPU,
}

#: ``hpc.resources.workloads`` key that carries each stage's resources.
STAGE_WORKLOAD_KEY: Mapping[str, str] = {
    STAGE_SEG: "fastsurfer_seg",
    STAGE_SURF: "fastsurfer_surf",
}

#: The structural upstream flag each stage owns.
STAGE_STRUCTURAL_FLAG: Mapping[str, str] = {
    STAGE_SEG: "--seg_only",
    STAGE_SURF: "--surf_only",
}

#: The only ``--device`` values this backend emits.
DEVICE_VALUES: Tuple[str, ...] = ("cuda", "cpu")
DEVICE_FOR_CLASS: Mapping[str, str] = {
    DEVICE_CLASS_GPU: "cuda",
    DEVICE_CLASS_CPU: "cpu",
}

#: Flags the renderer owns; configuration may never supply them.
RENDERER_OWNED_FLAGS: Tuple[str, ...] = (
    "--sd",
    "--sid",
    "--t1",
    "--fs_license",
    "--device",
    "--seg_only",
    "--surf_only",
)

#: Flags a configured extra-argument list may never contain.  The last two are
#: **invented** names that do not exist upstream; they are rejected everywhere.
FORBIDDEN_EXTRA_FLAGS: Tuple[str, ...] = RENDERER_OWNED_FLAGS + (
    "--surf",
    "--seg_input",
)

INTENT_PLAN = "plan"
INTENT_EXECUTE = "execute"

EVIDENCE_SYNTHETIC = "synthetic"
EVIDENCE_RECORDED = "recorded"
EVIDENCE_KINDS: Tuple[str, ...] = (EVIDENCE_SYNTHETIC, EVIDENCE_RECORDED)

APPROVED_AVERAGING_METHOD = "unbiased_within_session_average"

IDENTITY_APPROVED = "approved"
IDENTITY_REVIEW_REQUIRED = "review_required"
IDENTITY_REJECTED = "rejected"
IDENTITY_STATUSES: Tuple[str, ...] = (
    IDENTITY_APPROVED,
    IDENTITY_REVIEW_REQUIRED,
    IDENTITY_REJECTED,
)

#: Image versions this backend refuses for a new run.  ``2.5.4`` is still
#: allowed by the legacy ``hpc_resources.FASTSURFER_DEVICE_SUPPORT`` table; that
#: table is deliberately not edited and is not consulted here.
LEGACY_ONLY_VERSIONS: Tuple[str, ...] = ("2.5.4",)

PLACEHOLDER_TOKENS: Tuple[str, ...] = (
    "",
    "-",
    "none",
    "null",
    "todo",
    "tbd",
    "unset",
    "unknown",
    "placeholder",
    "<placeholder>",
    "changeme",
)

#: Metadata keys whose list order is not significant.
UNORDERED_METADATA_KEYS: Tuple[str, ...] = ("bind_mounts", "identity_flags", "notes")

MEMORY_RE = re.compile(r"^\d+[KMGT](?:i?B)?$")
PARTITION_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
GRES_RE = re.compile(r"^gpu(:[A-Za-z0-9_.-]+)?:[0-9]+$")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")

#: Every refusal code this backend can emit.  A test asserts that this set is
#: exactly the set of codes used in the four backend modules.
REFUSAL_CODES: Tuple[str, ...] = (
    "spec_schema_version_unsupported",
    "spec_stream_unsupported",
    "spec_field_missing",
    "spec_field_invalid",
    "spec_hash_mismatch",
    "spec_version_mismatch",
    "t1_missing_runs",
    "t1_duplicate_run_id",
    "t1_duplicate_run_content",
    "t1_single_run_unapproved",
    "t1_unexpected_single_run_exception",
    "t1_identity_review_required",
    "t1_identity_rejected",
    "t1_identity_flags_unapproved",
    "t1_identity_status_missing",
    "t1_path_invalid",
    "t1_path_prefix_invalid",
    "t1_hash_invalid",
    "t1_average_invalid",
    "t1_average_matches_single_run",
    "t1_provenance_incomplete",
    "t1_duplicate_session",
    "geometry_approval_missing",
    "identity_approval_missing",
    "ledger_approval_missing",
    "image_pin_placeholder",
    "image_digest_malformed",
    "image_hash_malformed",
    "image_reference_invalid",
    "legacy_image_version",
    "capability_unverified",
    "capability_conflicting",
    "capability_image_mismatch",
    "capability_nv_unsupported",
    "capability_surfaces_unsupported",
    "capability_unknown_device",
    "capability_evidence_not_recorded",
    "pool_unverified",
    "pool_device_mismatch",
    "pool_no_eligible_nodes",
    "pool_not_configured",
    "pool_time_limit_exceeded",
    "pool_time_limit_invalid",
    "pool_gres_invalid",
    "pool_gres_missing",
    "config_key_missing",
    "config_value_invalid",
    "remote_path_invalid",
    "remote_path_unresolved",
    "root_confinement_violation",
    "root_exists_requires_attempt",
    "attempt_id_invalid",
    "stage_command_invalid",
    "stage_device_mismatch",
    "stage_resource_invalid",
    "manifest_verification_failed",
    "nodelist_forbidden",
    "duplicate_submission",
    "stale_snapshot",
    "stale_state",
    "state_schema_unsupported",
    "state_hash_mismatch",
    "state_invalid",
    "submission_phase_invalid",
    "job_id_invalid",
    "reconcile_evidence_invalid",
    "reconcile_approval_missing",
    "retry_requires_approval",
    "dag_spec_mismatch",
    "snapshot_invalid",
)


# ---------------------------------------------------------------------------
# Errors and refusals
# ---------------------------------------------------------------------------


class FastSurferError(RuntimeError):
    """Base class for every FastSurfer backend failure."""


def boundary(code: str, context: str):
    """Wrap unexpected errors at a public boundary into a :class:`SpecRefused`.

    Only ``TypeError``, ``ValueError``, ``KeyError`` and ``AttributeError`` are
    wrapped, and an already-structured :class:`SpecRefused` (or any other
    :class:`FastSurferError`) is **never** caught and hidden.
    """

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except SpecRefused:
                raise
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                raise _refuse(
                    code,
                    f'{context} could not process its input: {type(exc).__name__}: {exc}',
                    context=context, error=type(exc).__name__, cause=str(exc),
                ) from exc

        return wrapper

    return decorator


@dataclass(frozen=True)
class Refusal:
    """One structured, machine-readable reason a request was refused."""

    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.code not in REFUSAL_CODES:
            raise FastSurferError(
                f"unknown refusal code {self.code!r}; add it to REFUSAL_CODES."
            )

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": dict(self.details)}


class SpecRefused(FastSurferError):
    """Raised when one or more structured refusals block a request."""

    def __init__(self, refusals: Sequence[Refusal]) -> None:
        items = tuple(refusals)
        if not items:
            raise FastSurferError("SpecRefused requires at least one refusal.")
        self.refusals: Tuple[Refusal, ...] = items
        super().__init__("; ".join(f"[{item.code}] {item.message}" for item in items))

    def to_dict(self) -> Dict[str, Any]:
        return {"refusals": [item.to_dict() for item in self.refusals]}

    @property
    def codes(self) -> Tuple[str, ...]:
        return tuple(item.code for item in self.refusals)


def _refuse(code: str, message: str, **details: Any) -> "SpecRefused":
    """Build a one-refusal :class:`SpecRefused` (the shared refusal helper)."""

    return SpecRefused((Refusal(code=code, message=message, details=details),))


class _Collector:
    """Collect refusals so one call reports every problem it can find."""

    def __init__(self) -> None:
        self._items: List[Refusal] = []

    def add(self, code: str, message: str, **details: Any) -> None:
        self._items.append(Refusal(code=code, message=message, details=details))

    def extend(self, refusals: Sequence[Refusal]) -> None:
        self._items.extend(refusals)

    def __bool__(self) -> bool:
        return bool(self._items)

    @property
    def items(self) -> Tuple[Refusal, ...]:
        return tuple(self._items)

    def raise_if_any(self) -> None:
        if self._items:
            raise SpecRefused(self._items)


# ---------------------------------------------------------------------------
# Canonical JSON and hashing
# ---------------------------------------------------------------------------


def _canonical(value: Any, *, path: str = "$") -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise FastSurferError(f"non-finite float at {path} cannot be hashed.")
        return f"{value:.12g}"
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise FastSurferError(
                    f"non-string mapping key {key!r} at {path} cannot be hashed."
                )
            result[key] = _canonical(item, path=f"{path}.{key}")
        return result
    if isinstance(value, (list, tuple)):
        items = [_canonical(item, path=f"{path}[{i}]") for i, item in enumerate(value)]
        if path.rsplit(".", 1)[-1] in UNORDERED_METADATA_KEYS:
            items = sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
        return items
    raise FastSurferError(
        f"value of type {type(value).__name__} at {path} cannot be canonically "
        "hashed; supply JSON-safe data."
    )


def canonical_json(value: Any) -> str:
    """Deterministic canonical JSON used for every hash in this backend."""

    return json.dumps(
        _canonical(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_payload(value: Any) -> str:
    return sha256_text(canonical_json(value))


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------


def _is_placeholder(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in PLACEHOLDER_TOKENS


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _require_text(value: Any, *, label: str, collector: _Collector) -> str:
    text = _text(value)
    if not text:
        collector.add(
            "spec_field_missing", f"{label} is required and must not be empty.", label=label
        )
    return text


def _validate_label(value: Any, *, label: str, collector: _Collector) -> str:
    text = _require_text(value, label=label, collector=collector)
    if text and not _LABEL_RE.match(text):
        collector.add(
            "spec_field_invalid",
            f"{label} must match [A-Za-z0-9._-]+ (got {value!r}).",
            label=label,
            value=str(value),
        )
        return ""
    return text


def _validate_remote_path(value: Any, *, label: str, collector: _Collector) -> str:
    text = _text(value)
    if not text:
        collector.add("remote_path_invalid", f"{label} is required.", label=label)
        return ""
    if any(token in text for token in ("\x00", "\n", "\r", "\t", " ")):
        collector.add(
            "remote_path_invalid",
            f"{label} must not contain whitespace or control characters.",
            label=label,
            value=text,
        )
        return ""
    if text.startswith("~"):
        collector.add(
            "remote_path_invalid",
            f"{label} must be an absolute remote path; '~' is never expanded here "
            "because the remote home directory cannot be verified. Supply the raw "
            "project configuration, not a locally hydrated one.",
            label=label,
            value=text,
        )
        return ""
    if not text.startswith("/"):
        collector.add(
            "remote_path_invalid",
            f"{label} must be an absolute POSIX path (got {text!r}).",
            label=label,
            value=text,
        )
        return ""
    if ".." in posixpath.normpath(text).split("/"):
        collector.add(
            "remote_path_invalid",
            f"{label} must not contain a '..' traversal segment.",
            label=label,
            value=text,
        )
        return ""
    return posixpath.normpath(text)


def _validate_sha256(value: Any, *, label: str, collector: _Collector, code: str) -> str:
    text = _text(value).lower()
    if not text:
        collector.add(code, f"{label} is required and must not be empty.", label=label)
        return ""
    if not _SHA256_RE.match(text):
        collector.add(
            code,
            f"{label} must be a lowercase 64-character SHA-256 hex digest.",
            label=label,
            value=str(value),
        )
        return ""
    return text


def assert_within_root(root: str, candidate: str, *, label: str = "path") -> str:
    """Return *candidate* when it resolves strictly inside *root*."""

    root_norm = posixpath.normpath(str(root))
    candidate_norm = posixpath.normpath(str(candidate))
    if candidate_norm != root_norm and not candidate_norm.startswith(
        root_norm.rstrip("/") + "/"
    ):
        raise _refuse(
            'root_confinement_violation',
            f'{label} {candidate!r} resolves outside the configured root {root!r}; nothing outside the root may be written.',
            label=label, root=root, candidate=candidate,
        )
    return candidate_norm


_SLURM_TIME_RES = tuple(
    re.compile(form)
    for form in (
        r"^(?P<minutes>\d+)$",
        r"^(?P<minutes>\d+):(?P<seconds>\d+)$",
        r"^(?P<hours>\d+):(?P<minutes>\d+):(?P<seconds>\d+)$",
        r"^(?P<days>\d+)-(?P<hours>\d+)$",
        r"^(?P<days>\d+)-(?P<hours>\d+):(?P<minutes>\d+)$",
        r"^(?P<days>\d+)-(?P<hours>\d+):(?P<minutes>\d+):(?P<seconds>\d+)$",
    )
)


def parse_slurm_time(text: Any) -> int:
    """Parse a SLURM wall-time string into seconds."""

    raw = _text(text)
    if not raw:
        raise _refuse(
            'pool_time_limit_invalid',
            'a SLURM time limit is required and must not be empty.',
            value=str(text),
        )
    for pattern in _SLURM_TIME_RES:
        match = pattern.match(raw)
        if not match:
            continue
        groups = match.groupdict()
        days = int(groups.get("days") or 0)
        hours = int(groups.get("hours") or 0)
        minutes = int(groups.get("minutes") or 0)
        seconds = int(groups.get("seconds") or 0)
        return ((days * 24 + hours) * 60 + minutes) * 60 + seconds
    raise _refuse(
        'pool_time_limit_invalid',
        f'{raw!r} is not a SLURM wall-time string (MM, MM:SS, HH:MM:SS, D-HH, D-HH:MM or D-HH:MM:SS).',
        value=raw,
    )


def normalize_subject_label(raw: Any) -> str:
    """Return the BIDS subject directory label with exactly one ``sub-``."""

    text = _text(raw)
    if not text:
        return ""
    return text if text.startswith("sub-") else f"sub-{text}"


def normalize_session_label(raw: Any) -> str:
    """Return the BIDS session directory label with exactly one ``ses-``."""

    text = _text(raw)
    if not text:
        return ""
    return text if text.startswith("ses-") else f"ses-{text}"


# ---------------------------------------------------------------------------
# Image pin (the target) and capability evidence (the proof)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ImagePin:
    """The *target* image pin.

    This is a request, not a proof.  A pin that still carries a placeholder
    registry digest has no image identity, so it can never match recorded
    evidence and therefore never authorises a script in any intent.
    """

    reference: str
    registry_digest: str
    sif_sha256: str
    image_version: str
    tag: str = ""

    def placeholders(self) -> Tuple[str, ...]:
        return tuple(
            name
            for name in ("reference", "registry_digest", "sif_sha256", "image_version")
            if _is_placeholder(getattr(self, name))
        )

    @property
    def image_sha256(self) -> str:
        """Hex part of the registry digest, or ``""`` when still a placeholder."""

        digest = _text(self.registry_digest).lower()
        return digest.split(":", 1)[1] if _DIGEST_RE.match(digest) else ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "reference": self.reference,
            "registry_digest": self.registry_digest,
            "sif_sha256": self.sif_sha256,
            "image_version": self.image_version,
            "tag": self.tag,
        }

    @classmethod
    @boundary("spec_field_invalid", "ImagePin.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "ImagePin":
        return cls(
            reference=str(payload.get("reference", "")),
            registry_digest=str(payload.get("registry_digest", "")),
            sif_sha256=str(payload.get("sif_sha256", "")),
            image_version=str(payload.get("image_version", "")),
            tag=str(payload.get("tag", "")),
        )

    def validate(self, collector: Optional[_Collector] = None) -> Tuple[str, ...]:
        own = collector if collector is not None else _Collector()
        _validate_remote_path(self.reference, label="image.reference", collector=own)
        if not _is_placeholder(self.image_version):
            _validate_label(self.image_version, label="image.image_version", collector=own)
        if not _is_placeholder(self.registry_digest):
            if not _DIGEST_RE.match(_text(self.registry_digest).lower()):
                own.add(
                    "image_digest_malformed",
                    "image.registry_digest must look like 'sha256:<64 hex>'.",
                    value=_text(self.registry_digest),
                )
        if not _is_placeholder(self.sif_sha256):
            _validate_sha256(
                self.sif_sha256, label="image.sif_sha256", collector=own,
                code="image_hash_malformed",
            )
        if collector is None:
            own.raise_if_any()
        return self.placeholders()


@dataclass(frozen=True)
class ImageCapabilityEvidence:
    """One *verified* capability record for one image and one ``--device``."""

    image_version: str
    image_sha256: str
    sif_sha256: str
    device: str
    supports_nv: bool
    surfaces_supported: bool
    verification_evidence_hash: str
    evidence_kind: str
    verified_at: str = ""
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.device not in DEVICE_VALUES:
            raise _refuse(
                'capability_unknown_device',
                f'evidence device must be one of {DEVICE_VALUES}; got {self.device!r}.',
                device=str(self.device),
            )
        if self.evidence_kind not in EVIDENCE_KINDS:
            raise _refuse(
                'spec_field_invalid',
                f'evidence_kind must be one of {EVIDENCE_KINDS}; got {self.evidence_kind!r}.',
                evidence_kind=str(self.evidence_kind),
            )
        object.__setattr__(self, "notes", tuple(self.notes))

    @property
    def is_synthetic(self) -> bool:
        return self.evidence_kind == EVIDENCE_SYNTHETIC

    def to_dict(self) -> Dict[str, Any]:
        return {
            "image_version": self.image_version,
            "image_sha256": self.image_sha256,
            "sif_sha256": self.sif_sha256,
            "device": self.device,
            "supports_nv": self.supports_nv,
            "surfaces_supported": self.surfaces_supported,
            "verification_evidence_hash": self.verification_evidence_hash,
            "evidence_kind": self.evidence_kind,
            "verified_at": self.verified_at,
            "notes": list(self.notes),
        }

    @classmethod
    @boundary("spec_field_invalid", "ImageCapabilityEvidence.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "ImageCapabilityEvidence":
        return cls(
            image_version=str(payload.get("image_version", "")),
            image_sha256=str(payload.get("image_sha256", "")),
            sif_sha256=str(payload.get("sif_sha256", "")),
            device=str(payload.get("device", "")),
            supports_nv=bool(payload.get("supports_nv", False)),
            surfaces_supported=bool(payload.get("surfaces_supported", False)),
            verification_evidence_hash=str(payload.get("verification_evidence_hash", "")),
            evidence_kind=str(payload.get("evidence_kind", EVIDENCE_SYNTHETIC)),
            verified_at=str(payload.get("verified_at", "")),
            notes=tuple(payload.get("notes", ()) or ()),
        )

    @property
    def evidence_hash(self) -> str:
        return hash_payload(self.to_dict())


@dataclass(frozen=True)
class CapabilityEvidenceSet:
    """An immutable collection of capability evidence records."""

    records: Tuple[ImageCapabilityEvidence, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", tuple(self.records))

    @classmethod
    def of(cls, *records: ImageCapabilityEvidence) -> "CapabilityEvidenceSet":
        return cls(records=tuple(records))

    def to_dict(self) -> Dict[str, Any]:
        return {"records": [record.to_dict() for record in self.records]}

    @classmethod
    @boundary("spec_field_invalid", "CapabilityEvidenceSet.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "CapabilityEvidenceSet":
        return cls(
            records=tuple(
                ImageCapabilityEvidence.from_dict(item)
                for item in payload.get("records", ()) or ()
            )
        )

    def find(self, *, image_version: str, image_sha256: str, device: str):
        return tuple(
            record
            for record in self.records
            if record.image_version == image_version
            and record.image_sha256 == image_sha256
            and record.device == device
        )

    def evidence_hash(self) -> str:
        return hash_payload(self.to_dict())


@boundary("capability_unverified", "assert_image_capability")
def assert_image_capability(
    *,
    pin: ImagePin,
    device: str,
    evidence: CapabilityEvidenceSet,
    need_surfaces: bool,
    need_nv: bool,
    intent: str = INTENT_PLAN,
) -> ImageCapabilityEvidence:
    """Return the verified evidence that authorises *device* on *pin*.

    Nothing is assumed for any image version.  A placeholder pin has no image
    identity, so it can never match recorded evidence.
    """

    if intent not in (INTENT_PLAN, INTENT_EXECUTE):
        raise _refuse(
            'spec_field_invalid',
            f'unknown intent {intent!r}.',
            intent=str(intent),
        )

    collector = _Collector()
    if device not in DEVICE_VALUES:
        collector.add(
            "capability_unknown_device",
            f"--device {device!r} is not one of the verified values {DEVICE_VALUES}.",
            device=device,
        )
        collector.raise_if_any()

    placeholders = pin.validate(collector)
    if intent == INTENT_EXECUTE and placeholders:
        collector.add(
            "image_pin_placeholder",
            "the image pin still carries placeholder fields "
            f"{list(placeholders)}; real execution requires a recorded image "
            "reference, registry digest and SIF hash.",
            placeholders=list(placeholders),
        )

    matches = evidence.find(
        image_version=pin.image_version, image_sha256=pin.image_sha256, device=device
    )
    if not matches:
        collector.add(
            "capability_unverified",
            f"no verified capability evidence exists for image version "
            f"{pin.image_version!r} / image sha {pin.image_sha256!r} / --device "
            f"{device!r}. Nothing is assumed: this backend never infers a "
            "supported --device value from an image tag.",
            image_version=pin.image_version,
            image_sha256=pin.image_sha256,
            device=device,
        )
        collector.raise_if_any()

    if len(matches) > 1:
        collector.add(
            "capability_conflicting",
            f"{len(matches)} capability evidence records exist for image "
            f"{pin.image_version!r} / --device {device!r}; the evidence is ambiguous.",
            image_version=pin.image_version,
            device=device,
            count=len(matches),
        )
        collector.raise_if_any()

    record = matches[0]
    if not _SHA256_RE.match(_text(record.image_sha256).lower()):
        collector.add(
            "capability_image_mismatch",
            "the evidence records no valid image SHA-256, so it cannot identify an "
            "image; a placeholder pin can never be capability verified.",
            evidence_image_sha256=str(record.image_sha256),
        )
    if not _text(record.image_version):
        collector.add("capability_image_mismatch", "the evidence records no image version.")
    if not _is_placeholder(pin.sif_sha256) and record.sif_sha256 != pin.sif_sha256:
        collector.add(
            "capability_image_mismatch",
            "the verified evidence was recorded against a different SIF hash.",
            pinned_sif_sha256=pin.sif_sha256,
            evidence_sif_sha256=record.sif_sha256,
        )
    if need_nv and not record.supports_nv:
        collector.add(
            "capability_nv_unsupported",
            "the GPU stage needs the container '--nv' flag, but the verified "
            "evidence does not record '--nv' support for this image.",
            image_version=pin.image_version,
            device=device,
        )
    if need_surfaces and not record.surfaces_supported:
        collector.add(
            "capability_surfaces_unsupported",
            "this stage needs surface reconstruction on the same image, but the "
            "verified evidence does not record surface support.",
            image_version=pin.image_version,
            device=device,
        )
    if intent == INTENT_EXECUTE and record.is_synthetic:
        collector.add(
            "capability_evidence_not_recorded",
            "the capability evidence is labelled synthetic; real execution requires "
            "evidence recorded from an actual verification run.",
            image_version=pin.image_version,
            device=device,
            evidence_kind=record.evidence_kind,
        )
    if not _text(record.verification_evidence_hash):
        collector.add(
            "capability_unverified",
            "the capability evidence carries no verification evidence hash.",
            image_version=pin.image_version,
            device=device,
        )

    collector.raise_if_any()
    return record


# ---------------------------------------------------------------------------
# Scheduler pool capability (supplied snapshot facts)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeCapability:
    """One node as reported by a scheduler snapshot."""

    name: str
    gpu_model: str = ""
    gpu_count: int = 0
    driver_version: str = ""
    runtime_version: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "gpu_model": self.gpu_model,
            "gpu_count": self.gpu_count,
            "driver_version": self.driver_version,
            "runtime_version": self.runtime_version,
        }

    @classmethod
    @boundary("spec_field_invalid", "NodeCapability.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "NodeCapability":
        return cls(
            name=str(payload.get("name", "")),
            gpu_model=str(payload.get("gpu_model", "")),
            gpu_count=int(payload.get("gpu_count", 0) or 0),
            driver_version=str(payload.get("driver_version", "")),
            runtime_version=str(payload.get("runtime_version", "")),
        )


@dataclass(frozen=True)
class PoolCapability:
    """One scheduler pool with its verified eligibility and GRES."""

    partition: str
    device_class: str
    verified: bool
    verification_hash: str
    time_limit: str
    gres: str = ""
    nodes: Tuple[NodeCapability, ...] = ()
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "notes", tuple(self.notes))
        if self.device_class not in (DEVICE_CLASS_GPU, DEVICE_CLASS_CPU):
            raise _refuse(
                'pool_device_mismatch',
                f"pool device_class must be 'gpu' or 'cpu'; got {self.device_class!r}.",
                device_class=str(self.device_class),
            )
        if not PARTITION_RE.match(_text(self.partition)):
            raise _refuse(
                'spec_field_invalid',
                f'partition label {self.partition!r} must match {PARTITION_RE.pattern}.',
                partition=str(self.partition),
            )

    @property
    def gpu_models(self) -> Tuple[str, ...]:
        return tuple(
            sorted(
                {
                    node.gpu_model.strip()
                    for node in self.nodes
                    if node.gpu_model.strip() and node.gpu_count > 0
                }
            )
        )

    @property
    def total_gpus(self) -> int:
        return sum(max(0, int(node.gpu_count)) for node in self.nodes)

    @property
    def time_limit_seconds(self) -> int:
        return parse_slurm_time(self.time_limit)

    def supports_device_class(self, device_class: str) -> bool:
        return self.device_class == device_class

    def eligible(self, *, device_class: str) -> Tuple[Refusal, ...]:
        """Refusals that make this pool ineligible for *device_class* (empty = ok)."""

        refusals: List[Refusal] = []
        if not self.verified:
            refusals.append(
                Refusal(
                    code="pool_unverified",
                    message=(
                        f"pool {self.partition!r} has no verified eligibility; an "
                        "unverified pool is never used."
                    ),
                    details={"partition": self.partition},
                )
            )
        if not self.supports_device_class(device_class):
            refusals.append(
                Refusal(
                    code="pool_device_mismatch",
                    message=(
                        f"pool {self.partition!r} is a {self.device_class!r} pool and "
                        f"cannot run a {device_class!r} stage. There is no "
                        "cross-device-family fallback."
                    ),
                    details={
                        "partition": self.partition,
                        "pool_device_class": self.device_class,
                        "required_device_class": device_class,
                    },
                )
            )
        if self.device_class == DEVICE_CLASS_GPU:
            if not self.nodes or self.total_gpus <= 0 or not self.gpu_models:
                refusals.append(
                    Refusal(
                        code="pool_no_eligible_nodes",
                        message=(
                            f"pool {self.partition!r} reports no node with a GPU model "
                            "and a positive GPU count."
                        ),
                        details={"partition": self.partition},
                    )
                )
            if not _text(self.gres):
                refusals.append(
                    Refusal(
                        code="pool_gres_missing",
                        message=(
                            f"GPU pool {self.partition!r} reports no verified GRES; "
                            "the GRES is never hardcoded."
                        ),
                        details={"partition": self.partition},
                    )
                )
            elif not GRES_RE.match(_text(self.gres)):
                refusals.append(
                    Refusal(
                        code="pool_gres_invalid",
                        message=(
                            f"GRES {self.gres!r} of pool {self.partition!r} must match "
                            f"{GRES_RE.pattern}."
                        ),
                        details={"partition": self.partition, "gres": str(self.gres)},
                    )
                )
        elif not self.nodes:
            refusals.append(
                Refusal(
                    code="pool_no_eligible_nodes",
                    message=f"pool {self.partition!r} reports no node.",
                    details={"partition": self.partition},
                )
            )
        return tuple(refusals)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "partition": self.partition,
            "device_class": self.device_class,
            "verified": self.verified,
            "verification_hash": self.verification_hash,
            "time_limit": self.time_limit,
            "gres": self.gres,
            "nodes": [node.to_dict() for node in self.nodes],
            "notes": list(self.notes),
        }

    @classmethod
    @boundary("snapshot_invalid", "PoolCapability.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "PoolCapability":
        return cls(
            partition=str(payload.get("partition", "")),
            device_class=str(payload.get("device_class", "")),
            verified=bool(payload.get("verified", False)),
            verification_hash=str(payload.get("verification_hash", "")),
            time_limit=str(payload.get("time_limit", "")),
            gres=str(payload.get("gres", "")),
            nodes=tuple(
                NodeCapability.from_dict(item)
                for item in payload.get("nodes", ()) or ()
            ),
            notes=tuple(payload.get("notes", ()) or ()),
        )


# ---------------------------------------------------------------------------
# Configuration projection (the single documented source of truth)
# ---------------------------------------------------------------------------


def _resolve_refs(mapping: Mapping[str, Any], context: Mapping[str, Any],
                  *, label: str, collector: _Collector) -> Dict[str, str]:
    """Resolve ``${key}`` references.  No environment variable, no ``~``."""

    resolved: Dict[str, str] = {
        str(key): str(value) for key, value in mapping.items() if isinstance(value, str)
    }
    for _ in range(8):
        changed = False
        for key, value in list(resolved.items()):
            def _replace(match: "re.Match[str]") -> str:
                name = match.group(1)
                if name in resolved:
                    return resolved[name]
                if isinstance(context.get(name), str):
                    return str(context[name])
                return match.group(0)

            new_value = re.sub(r"\$\{(\w+)\}", _replace, value)
            if new_value != value:
                resolved[key] = new_value
                changed = True
        if not changed:
            break
    for key, value in resolved.items():
        if "${" in value:
            collector.add(
                "remote_path_unresolved",
                f"{label}.{key} still contains an unresolved reference ({value!r}); "
                "remote paths must be fully determined by the supplied configuration.",
                key=f"{label}.{key}",
                value=value,
            )
    return resolved


def _string_list(value: Any, *, label: str, collector: _Collector) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value]
    else:
        collector.add(
            "config_value_invalid",
            f"{label} must be a list of strings or a comma-separated string.",
            label=label,
        )
        return []
    ordered: List[str] = []
    for item in items:
        if item and item not in ordered:
            ordered.append(item)
    return ordered


def _project_int(value: Any) -> Any:
    """Project a configured integer.

    ``0`` means "absent" and ``None`` means "present but not an integer", so the
    validator can report ``config_key_missing`` and ``config_value_invalid``
    respectively.  A value that cannot be coerced never raises here: the
    projection must stay hashable and total.
    """

    if value is None:
        return 0
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _required_positive_int(value: Any, *, label: str, collector: _Collector) -> int:
    """Validate a value that must be configured **and** positive.

    The projection normalises an absent integer to ``0``, so ``0`` means "not
    configured" here and is reported as a missing key rather than a bad value.
    """

    if value is None:
        collector.add(
            "config_value_invalid",
            f"{label} is present but is not an integer.",
            label=label,
        )
        return 0
    if value == 0 or value == "0" or value == "":
        collector.add("config_key_missing", f"{label} is required.", key=label)
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        collector.add(
            "config_value_invalid", f"{label} must be an integer.", label=label,
            value=str(value),
        )
        return 0
    if number <= 0:
        collector.add(
            "config_value_invalid", f"{label} must be greater than zero.", label=label,
            value=number,
        )
        return 0
    return number


def _mapping(parent: Mapping[str, Any], key: str, *, label: str,
             collector: _Collector, required: bool = True) -> Mapping[str, Any]:
    if key not in parent:
        if required:
            collector.add("config_key_missing", f"{label} is not configured.", key=label)
        return {}
    value = parent[key]
    if isinstance(value, Mapping):
        return value
    collector.add(
        "config_value_invalid",
        f"{label} must be a mapping, not {type(value).__name__}.",
        key=label,
    )
    return {}


@boundary("config_value_invalid", "backend_config_projection")
def backend_config_projection(config: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the exact projection of configuration this backend reads.

    The projection is normalised so that a raw and a hydrated configuration
    with identical values produce byte-identical output:

    * every string is stripped; an absent string becomes ``""``;
    * every integer is coerced with ``int()``; an absent integer becomes ``0``;
    * every list of strings keeps its order (pool order is priority order) and
      an absent list becomes ``[]``;
    * ``${key}`` references inside ``hpc.remote_paths`` are resolved against
      that mapping only -- no environment variable and no ``~``;
    * only the keys listed below are read, so adding unrelated configuration
      keys never changes the projection.

    Keys read
    ---------
    ``hpc.remote_paths.bids``, ``hpc.remote_paths.fastsurfer``,
    ``hpc.singularity_images.fastsurfer``,
    ``hpc.singularity_images.freesurfer_license``,
    ``hpc.slurm.account``, ``hpc.slurm.file_group`` (falling back to
    ``hpc.slurm.account``), ``hpc.slurm.umask``,
    ``hpc.resources.allowed_partitions``, ``.gpu_partitions``,
    ``.cpu_partitions``, ``.modules.container``, ``.modules.gpu``, and
    ``hpc.resources.workloads.fastsurfer_seg`` / ``.fastsurfer_surf``
    (``cpus`` / ``mem`` / ``time`` from the structural device block, falling
    back to the workload level, plus workload-level ``max_concurrent``), and
    the optional non-duplicate ``hpc.fastsurfer`` block
    (``entrypoint``, ``seg_extra_args``, ``surf_extra_args``).

    Stage 2 must pass a configuration whose remote paths are absolute; the
    backend refuses ``~`` and never expands it.
    """

    collector = _Collector()
    if not isinstance(config, Mapping):
        raise SpecRefused(
            (
                Refusal(
                    code="config_value_invalid",
                    message="a configuration mapping is required.",
                ),
            )
        )

    hpc = _mapping(config, "hpc", label="hpc", collector=collector)
    remote = _mapping(hpc, "remote_paths", label="hpc.remote_paths", collector=collector)
    images = _mapping(
        hpc, "singularity_images", label="hpc.singularity_images", collector=collector
    )
    slurm = _mapping(hpc, "slurm", label="hpc.slurm", collector=collector)
    resources = _mapping(hpc, "resources", label="hpc.resources", collector=collector)
    modules = _mapping(
        resources, "modules", label="hpc.resources.modules", collector=collector
    )
    workloads = _mapping(
        resources, "workloads", label="hpc.resources.workloads", collector=collector
    )
    fastsurfer = hpc.get("fastsurfer")
    fastsurfer = fastsurfer if isinstance(fastsurfer, Mapping) else {}

    resolved = _resolve_refs(remote, remote, label="hpc.remote_paths", collector=collector)
    collector.raise_if_any()

    account = _text(slurm.get("account"))
    group = _text(slurm.get("file_group")) or account

    workload_projection: Dict[str, Any] = {}
    for stage in STAGE_ORDER:
        key = STAGE_WORKLOAD_KEY[stage]
        block = workloads.get(key)
        block = block if isinstance(block, Mapping) else {}
        device_block = block.get(STAGE_DEVICE_CLASS[stage])
        device_block = device_block if isinstance(device_block, Mapping) else {}

        def _value(name: str) -> Any:
            if name in device_block:
                return device_block[name]
            return block.get(name)

        workload_projection[key] = {
            "cpus": _project_int(_value("cpus")),
            "mem": _text(_value("mem")),
            "time": _text(_value("time")),
            "max_concurrent": _project_int(block.get("max_concurrent")),
        }

    return {
        "remote_paths": {
            "bids": _text(resolved.get("bids")),
            "fastsurfer": _text(resolved.get("fastsurfer")),
        },
        "singularity_images": {
            "fastsurfer": _text(images.get("fastsurfer")),
            "freesurfer_license": _text(images.get("freesurfer_license")),
        },
        "slurm": {
            "account": account,
            "file_group": group,
            "umask": _text(slurm.get("umask")),
        },
        "resources": {
            "allowed_partitions": _string_list(
                resources.get("allowed_partitions"),
                label="hpc.resources.allowed_partitions",
                collector=collector,
            ),
            "gpu_partitions": _string_list(
                resources.get("gpu_partitions"),
                label="hpc.resources.gpu_partitions",
                collector=collector,
            ),
            "cpu_partitions": _string_list(
                resources.get("cpu_partitions"),
                label="hpc.resources.cpu_partitions",
                collector=collector,
            ),
            "modules": {
                "container": _text(modules.get("container")),
                "gpu": _text(modules.get("gpu")),
            },
            "workloads": workload_projection,
        },
        "fastsurfer": {
            "entrypoint": _text(fastsurfer.get("entrypoint")),
            "seg_extra_args": _string_list(
                fastsurfer.get("seg_extra_args"),
                label="hpc.fastsurfer.seg_extra_args",
                collector=collector,
            ),
            "surf_extra_args": _string_list(
                fastsurfer.get("surf_extra_args"),
                label="hpc.fastsurfer.surf_extra_args",
                collector=collector,
            ),
        },
    }


# ---------------------------------------------------------------------------
# Config-derived value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PoolSelection:
    """The configured pools, in priority order."""

    allowed: Tuple[str, ...] = ()
    gpu: Tuple[str, ...] = ()
    cpu: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("allowed", "gpu", "cpu"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    def candidates(self, device_class: str) -> Tuple[str, ...]:
        pool = self.gpu if device_class == DEVICE_CLASS_GPU else self.cpu
        if self.allowed:
            pool = tuple(name for name in pool if name in self.allowed)
        return pool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": list(self.allowed),
            "gpu": list(self.gpu),
            "cpu": list(self.cpu),
        }

    @classmethod
    @boundary("spec_field_invalid", "PoolSelection.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "PoolSelection":
        return cls(
            allowed=tuple(payload.get("allowed", ()) or ()),
            gpu=tuple(payload.get("gpu", ()) or ()),
            cpu=tuple(payload.get("cpu", ()) or ()),
        )


@dataclass(frozen=True)
class ModuleSet:
    """Environment modules a rendered script may load."""

    container: str
    gpu: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"container": self.container, "gpu": self.gpu}

    @classmethod
    @boundary("spec_field_invalid", "ModuleSet.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "ModuleSet":
        return cls(
            container=str(payload.get("container", "")),
            gpu=str(payload.get("gpu", "")),
        )

    def module_loads(self, device_class: str) -> Tuple[str, ...]:
        loads: List[str] = []
        if self.container:
            loads.append(self.container)
        if device_class == DEVICE_CLASS_GPU and self.gpu:
            loads.append(self.gpu)
        return tuple(loads)


@dataclass(frozen=True)
class StageConfig:
    """Everything one stage needs, from ``hpc.resources`` and ``hpc.fastsurfer``."""

    stage: str
    workload_key: str
    device_class: str
    cpus: int
    memory: str
    time_limit: str
    max_concurrent: int
    extra_args: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "extra_args", tuple(self.extra_args))

    @property
    def time_limit_seconds(self) -> int:
        return parse_slurm_time(self.time_limit)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "workload_key": self.workload_key,
            "device_class": self.device_class,
            "cpus": self.cpus,
            "memory": self.memory,
            "time_limit": self.time_limit,
            "max_concurrent": self.max_concurrent,
            "extra_args": list(self.extra_args),
        }

    @classmethod
    @boundary("spec_field_invalid", "StageConfig.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "StageConfig":
        return cls(
            stage=str(payload.get("stage", "")),
            workload_key=str(payload.get("workload_key", "")),
            device_class=str(payload.get("device_class", "")),
            cpus=int(payload.get("cpus", 0) or 0),
            memory=str(payload.get("memory", "")),
            time_limit=str(payload.get("time_limit", "")),
            max_concurrent=int(payload.get("max_concurrent", 0) or 0),
            extra_args=tuple(payload.get("extra_args", ()) or ()),
        )


@dataclass(frozen=True)
class RemotePaths:
    """Every remote path this backend may use, all from supplied config."""

    bids_root: str
    output_root: str
    image_path: str
    license_path: str
    bind_mounts: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "bind_mounts", tuple(self.bind_mounts))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bids_root": self.bids_root,
            "output_root": self.output_root,
            "image_path": self.image_path,
            "license_path": self.license_path,
            "bind_mounts": list(self.bind_mounts),
        }

    @classmethod
    @boundary("spec_field_invalid", "RemotePaths.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "RemotePaths":
        return cls(
            bids_root=str(payload.get("bids_root", "")),
            output_root=str(payload.get("output_root", "")),
            image_path=str(payload.get("image_path", "")),
            license_path=str(payload.get("license_path", "")),
            bind_mounts=tuple(payload.get("bind_mounts", ()) or ()),
        )


# ---------------------------------------------------------------------------
# T1 manifest
# ---------------------------------------------------------------------------

def _check_t1_path(value: Any, *, label: str, prefix: str, collector: _Collector) -> None:
    """A T1 path must be relative, NIfTI and start with the session anat prefix."""

    text = _text(value)
    if not text:
        collector.add("t1_path_invalid", f"{label} is required.", label=label)
        return
    if text.startswith("/") or "\\" in text or "\x00" in text:
        collector.add(
            "t1_path_invalid",
            f"{label} must be a POSIX path relative to the configured BIDS root.",
            label=label,
            value=text,
        )
        return
    if any(part in ("", ".", "..") for part in text.split("/")):
        collector.add(
            "t1_path_invalid",
            f"{label} must not contain empty, '.' or '..' segments.",
            label=label,
            value=text,
        )
        return
    if not text.endswith((".nii", ".nii.gz")):
        collector.add(
            "t1_path_invalid",
            f"{label} must name a NIfTI file ('.nii' or '.nii.gz').",
            label=label,
            value=text,
        )
        return
    if not text.startswith(prefix):
        collector.add(
            "t1_path_prefix_invalid",
            f"{label} must start with {prefix!r} (got {text!r}).",
            label=label,
            value=text,
            required_prefix=prefix,
        )


def _check_run_identity(
    run: "T1Run", *, session_id: str, label: str, collector: _Collector
) -> None:
    """``identity_status`` has no default: omission fails closed."""

    status = run.identity_status
    if status is None:
        collector.add(
            "t1_identity_status_missing",
            f"run {run.run_id!r} of session {session_id!r} declares no "
            "identity_status; omission fails closed as review_required.",
            session=session_id,
            run_id=run.run_id,
        )
        return
    if status not in IDENTITY_STATUSES:
        collector.add(
            "spec_field_invalid",
            f"{label}.identity_status must be one of {list(IDENTITY_STATUSES)}.",
            value=str(status),
        )
        return
    if status == IDENTITY_REVIEW_REQUIRED:
        collector.add(
            "t1_identity_review_required",
            f"run {run.run_id!r} of session {session_id!r} is flagged for identity "
            "review; an approved decision is required.",
            session=session_id,
            run_id=run.run_id,
            flags=list(run.identity_flags),
        )
    elif status == IDENTITY_REJECTED:
        collector.add(
            "t1_identity_rejected",
            f"run {run.run_id!r} of session {session_id!r} was rejected by identity "
            "review.",
            session=session_id,
            run_id=run.run_id,
        )
    if status == IDENTITY_APPROVED and run.identity_flags:
        collector.add(
            "t1_identity_flags_unapproved",
            f"run {run.run_id!r} of session {session_id!r} is marked approved but "
            f"still carries flags {list(run.identity_flags)}.",
            session=session_id,
            run_id=run.run_id,
            flags=list(run.identity_flags),
        )


@dataclass(frozen=True)
class T1Run:
    """One T1w run that fed the approved within-session average.

    ``identity_status`` has **no** default: omitting it fails closed as
    ``review_required``.
    """

    run_id: str
    relative_path: str
    sha256: str
    identity_status: Optional[str] = None
    acquisition: str = ""
    identity_flags: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "identity_flags", tuple(self.identity_flags))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "relative_path": self.relative_path,
            "sha256": self.sha256,
            "identity_status": self.identity_status,
            "acquisition": self.acquisition,
            "identity_flags": list(self.identity_flags),
        }

    @classmethod
    @boundary("spec_field_invalid", "T1Run.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "T1Run":
        status = payload.get("identity_status")
        return cls(
            run_id=str(payload.get("run_id", "")),
            relative_path=str(payload.get("relative_path", "")),
            sha256=str(payload.get("sha256", "")),
            identity_status=None if status is None else str(status),
            acquisition=str(payload.get("acquisition", "")),
            identity_flags=tuple(payload.get("identity_flags", ()) or ()),
        )


@dataclass(frozen=True)
class SingleRunException:
    """An explicitly approved single-run exception."""

    approval_id: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {"approval_id": self.approval_id, "reason": self.reason}

    @classmethod
    @boundary("spec_field_invalid", "SingleRunException.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "SingleRunException":
        return cls(
            approval_id=str(payload.get("approval_id", "")),
            reason=str(payload.get("reason", "")),
        )


@dataclass(frozen=True)
class T1Input:
    """The approved T1 input for one session.

    ``runs`` order is significant (acquisition order) and is preserved by the
    hash.  ``identity_flags`` is unordered metadata.
    """

    subject: str
    session: str
    runs: Tuple[T1Run, ...]
    average_relative_path: str
    average_sha256: str
    averaging_method: str
    provenance: Mapping[str, Any]
    geometry_approval_id: str
    identity_approval_id: str
    stream: str = FREESURFER_STREAM_CROSS_SECTIONAL
    pipeline_version: str = ""
    single_run_exception: Optional[SingleRunException] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "runs", tuple(self.runs))

    @property
    def subject_label(self) -> str:
        return normalize_subject_label(self.subject)

    @property
    def session_label(self) -> str:
        return normalize_session_label(self.session)

    @property
    def key(self) -> Tuple[str, str]:
        return (self.subject_label, self.session_label)

    @property
    def session_id(self) -> str:
        return f"{self.subject_label}/{self.session_label}"

    @property
    def required_path_prefix(self) -> str:
        return f"{self.subject_label}/{self.session_label}/anat/"

    @property
    def source_hashes(self) -> Tuple[str, ...]:
        return tuple(run.sha256 for run in self.runs)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subject": self.subject,
            "session": self.session,
            "runs": [run.to_dict() for run in self.runs],
            "average_relative_path": self.average_relative_path,
            "average_sha256": self.average_sha256,
            "averaging_method": self.averaging_method,
            "provenance": dict(self.provenance),
            "geometry_approval_id": self.geometry_approval_id,
            "identity_approval_id": self.identity_approval_id,
            "stream": self.stream,
            "pipeline_version": self.pipeline_version,
            "single_run_exception": (
                self.single_run_exception.to_dict()
                if self.single_run_exception is not None
                else None
            ),
        }

    @classmethod
    @boundary("spec_field_invalid", "T1Input.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "T1Input":
        exception = payload.get("single_run_exception")
        return cls(
            subject=str(payload.get("subject", "")),
            session=str(payload.get("session", "")),
            runs=tuple(T1Run.from_dict(item) for item in payload.get("runs", ()) or ()),
            average_relative_path=str(payload.get("average_relative_path", "")),
            average_sha256=str(payload.get("average_sha256", "")),
            averaging_method=str(payload.get("averaging_method", "")),
            provenance=dict(payload.get("provenance", {}) or {}),
            geometry_approval_id=str(payload.get("geometry_approval_id", "")),
            identity_approval_id=str(payload.get("identity_approval_id", "")),
            stream=str(payload.get("stream", FREESURFER_STREAM_CROSS_SECTIONAL)),
            pipeline_version=str(payload.get("pipeline_version", "")),
            single_run_exception=(
                SingleRunException.from_dict(exception)
                if isinstance(exception, Mapping)
                else None
            ),
        )

    def hash_payload(self) -> Dict[str, Any]:
        """The payload :attr:`session_hash` covers: this session only."""

        return {
            "schema": SPEC_SCHEMA_VERSION,
            "stream": self.stream,
            "pipeline_version": self.pipeline_version,
            "subject": self.subject_label,
            "session": self.session_label,
            "runs": [run.to_dict() for run in self.runs],
            "average_relative_path": self.average_relative_path,
            "average_sha256": self.average_sha256,
            "averaging_method": self.averaging_method,
            "provenance": dict(self.provenance),
            "geometry_approval_id": self.geometry_approval_id,
            "identity_approval_id": self.identity_approval_id,
            "single_run_exception": (
                self.single_run_exception.to_dict()
                if self.single_run_exception is not None
                else None
            ),
        }

    @property
    def session_hash(self) -> str:
        """Hash of this session alone; output roots use it.

        Adding another session to the batch, or changing the spec notes, never
        changes this value, so an existing session root never moves.
        """

        return hash_payload(self.hash_payload())

    def validate(self, collector: Optional[_Collector] = None) -> None:
        """Validate every T1 rule; collect structured refusals."""

        own = collector if collector is not None else _Collector()
        _validate_label(self.subject, label="t1.subject", collector=own)
        _validate_label(self.session, label="t1.session", collector=own)

        self._validate_runs(own)
        self._validate_average(own)
        self._validate_provenance(own)

        if not _text(self.geometry_approval_id):
            own.add(
                "geometry_approval_missing",
                f"session {self.session_id!r} has no geometry ledger approval id.",
                session=self.session_id,
            )
        if not _text(self.identity_approval_id):
            own.add(
                "identity_approval_missing",
                f"session {self.session_id!r} has no identity ledger approval id.",
                session=self.session_id,
            )

        if collector is None:
            own.raise_if_any()

    def _validate_runs(self, own: _Collector) -> None:
        """Run existence, path, hash, identity and duplicate rules."""

        prefix = self.required_path_prefix
        if not self.runs:
            own.add(
                "t1_missing_runs",
                f"session {self.session_id!r} has no T1w run.",
                session=self.session_id,
            )

        seen_ids: Dict[str, int] = {}
        seen_hashes: Dict[str, str] = {}
        for index, run in enumerate(self.runs):
            label = f"t1.runs[{index}]"
            _validate_label(run.run_id, label=f"{label}.run_id", collector=own)
            _check_t1_path(
                run.relative_path, label=f"{label}.relative_path", prefix=prefix,
                collector=own,
            )
            _validate_sha256(
                run.sha256, label=f"{label}.sha256", collector=own, code="t1_hash_invalid"
            )
            _check_run_identity(run, session_id=self.session_id, label=label, collector=own)
            if run.run_id:
                if run.run_id in seen_ids:
                    own.add(
                        "t1_duplicate_run_id",
                        f"session {self.session_id!r} declares run id {run.run_id!r} twice.",
                        session=self.session_id,
                        run_id=run.run_id,
                    )
                else:
                    seen_ids[run.run_id] = index
            if run.sha256:
                if run.sha256 in seen_hashes:
                    own.add(
                        "t1_duplicate_run_content",
                        f"runs {seen_hashes[run.sha256]!r} and {run.run_id!r} of session "
                        f"{self.session_id!r} have identical content hashes.",
                        session=self.session_id,
                        first_run=seen_hashes[run.sha256],
                        second_run=run.run_id,
                        sha256=run.sha256,
                    )
                else:
                    seen_hashes[run.sha256] = run.run_id

    def _validate_average(self, own: _Collector) -> None:
        """Averaging method, average path / hash and the single-run exception."""

        prefix = self.required_path_prefix
        if self.averaging_method != APPROVED_AVERAGING_METHOD:
            own.add(
                "t1_average_invalid",
                "the T1 input must be built with the approved method "
                f"{APPROVED_AVERAGING_METHOD!r} (got {self.averaging_method!r}).",
                session=self.session_id,
                averaging_method=str(self.averaging_method),
            )
        _check_t1_path(
            self.average_relative_path,
            label="t1.average_relative_path",
            prefix=prefix,
            collector=own,
        )
        _validate_sha256(
            self.average_sha256,
            label="t1.average_sha256",
            collector=own,
            code="t1_hash_invalid",
        )

        run_hashes = {run.sha256: run.run_id for run in self.runs if run.sha256}
        if len(self.runs) == 1:
            exception = self.single_run_exception
            if exception is None:
                own.add(
                    "t1_single_run_unapproved",
                    f"session {self.session_id!r} has a single T1w run; a documented "
                    "single-run exception with an explicit approval id is required.",
                    session=self.session_id,
                )
                return
            if not _text(exception.approval_id):
                own.add(
                    "t1_single_run_unapproved",
                    "the single-run exception carries no approval id.",
                    session=self.session_id,
                )
            if not _text(exception.reason):
                own.add(
                    "t1_single_run_unapproved",
                    "the single-run exception carries no documented reason.",
                    session=self.session_id,
                )
            if (
                self.average_sha256
                and self.runs[0].sha256
                and self.average_sha256 != self.runs[0].sha256
            ):
                own.add(
                    "t1_average_invalid",
                    "a single-run exception must use the run itself as the T1 input.",
                    session=self.session_id,
                )
        elif len(self.runs) > 1:
            if self.single_run_exception is not None:
                own.add(
                    "t1_unexpected_single_run_exception",
                    f"session {self.session_id!r} declares a single-run exception but "
                    "supplies several runs.",
                    session=self.session_id,
                )
            if self.average_sha256 and self.average_sha256 in run_hashes:
                own.add(
                    "t1_average_matches_single_run",
                    f"the recorded average of session {self.session_id!r} is "
                    f"byte-identical to run {run_hashes[self.average_sha256]!r}.",
                    session=self.session_id,
                    sha256=self.average_sha256,
                )

    def _validate_provenance(self, own: _Collector) -> None:
        """The averaging provenance must name its tool and version."""

        if not isinstance(self.provenance, Mapping) or not self.provenance:
            own.add(
                "t1_provenance_incomplete",
                f"session {self.session_id!r} carries no averaging provenance.",
                session=self.session_id,
            )
            return
        for key in ("tool", "tool_version"):
            if not _text(self.provenance.get(key)):
                own.add(
                    "t1_provenance_incomplete",
                    f"session {self.session_id!r} provenance is missing {key!r}.",
                    session=self.session_id,
                    key=key,
                )


# ---------------------------------------------------------------------------
# The specification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FastSurferSpec:
    """A versioned, canonically hashed cross-sectional FastSurfer run spec."""

    schema_version: int
    stream: str
    pipeline_version: str
    image: ImagePin
    remote: RemotePaths
    account: str
    group: str
    umask: str
    modules: ModuleSet
    pools: PoolSelection
    entrypoint: str
    stages: Mapping[str, StageConfig]
    sessions: Tuple[T1Input, ...]
    config_hash: str
    geometry_ledger_id: str
    identity_ledger_id: str
    legacy_exception_approval_id: str = ""
    notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "sessions", tuple(self.sessions))
        object.__setattr__(self, "notes", tuple(self.notes))
        object.__setattr__(self, "stages", dict(self.stages))

    # -- hashing ----------------------------------------------------------
    def batch_payload(self) -> Dict[str, Any]:
        """The roster payload :attr:`batch_hash` covers."""

        return {
            "schema_version": self.schema_version,
            "stream": self.stream,
            "pipeline_version": self.pipeline_version,
            "sessions": [
                session.hash_payload()
                for session in sorted(self.sessions, key=lambda item: item.key)
            ],
        }

    @property
    def batch_hash(self) -> str:
        return hash_payload(self.batch_payload())

    def hash_payload(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "stream": self.stream,
            "pipeline_version": self.pipeline_version,
            "image": self.image.to_dict(),
            "remote": self.remote.to_dict(),
            "account": self.account,
            "group": self.group,
            "umask": self.umask,
            "modules": self.modules.to_dict(),
            "pools": self.pools.to_dict(),
            "entrypoint": self.entrypoint,
            "stage_order": list(STAGE_ORDER),
            "stages": {stage: self.stages[stage].to_dict() for stage in STAGE_ORDER},
            "session_hashes": [
                session.session_hash
                for session in sorted(self.sessions, key=lambda item: item.key)
            ],
            "batch_hash": self.batch_hash,
            "config_hash": self.config_hash,
            "geometry_ledger_id": self.geometry_ledger_id,
            "identity_ledger_id": self.identity_ledger_id,
            "legacy_exception_approval_id": self.legacy_exception_approval_id,
            "notes": list(self.notes),
        }

    @property
    def spec_hash(self) -> str:
        return hash_payload(self.hash_payload())

    def canonical_json(self) -> str:
        return canonical_json(self.hash_payload())

    def to_dict(self) -> Dict[str, Any]:
        payload = dict(self.hash_payload())
        payload["sessions"] = [session.to_dict() for session in self.sessions]
        payload["spec_hash"] = self.spec_hash
        return payload

    @classmethod
    @boundary("spec_field_invalid", "FastSurferSpec.from_dict")
    def from_dict(cls, payload: Mapping[str, Any]) -> "FastSurferSpec":
        collector = _Collector()
        version = payload.get("schema_version")
        if version != SPEC_SCHEMA_VERSION:
            collector.add(
                "spec_schema_version_unsupported",
                f"spec schema version {version!r} is not supported; expected "
                f"{SPEC_SCHEMA_VERSION}.",
                schema_version=str(version),
            )
            collector.raise_if_any()

        stages_payload = payload.get("stages")
        if not isinstance(stages_payload, Mapping):
            raise SpecRefused(
                (Refusal(code="spec_field_missing", message="the spec has no 'stages'."),)
            )

        try:
            spec = cls(
                schema_version=SPEC_SCHEMA_VERSION,
                stream=str(payload.get("stream", "")),
                pipeline_version=str(payload.get("pipeline_version", "")),
                image=ImagePin.from_dict(payload.get("image", {})),
                remote=RemotePaths.from_dict(payload.get("remote", {})),
                account=str(payload.get("account", "")),
                group=str(payload.get("group", "")),
                umask=str(payload.get("umask", "")),
                modules=ModuleSet.from_dict(payload.get("modules", {})),
                pools=PoolSelection.from_dict(payload.get("pools", {})),
                entrypoint=str(payload.get("entrypoint", "")),
                stages={
                    stage: StageConfig.from_dict(stages_payload[stage])
                    for stage in STAGE_ORDER
                    if stage in stages_payload
                },
                sessions=tuple(
                    T1Input.from_dict(item) for item in payload.get("sessions", ()) or ()
                ),
                config_hash=str(payload.get("config_hash", "")),
                geometry_ledger_id=str(payload.get("geometry_ledger_id", "")),
                identity_ledger_id=str(payload.get("identity_ledger_id", "")),
                legacy_exception_approval_id=str(
                    payload.get("legacy_exception_approval_id", "")
                ),
                notes=tuple(payload.get("notes", ()) or ()),
            )
        except (TypeError, ValueError) as exc:
            raise SpecRefused(
                (
                    Refusal(
                        code="spec_field_invalid",
                        message=f"the spec document is not usable: {exc}.",
                    ),
                )
            ) from exc

        recorded = _text(payload.get("spec_hash"))
        if recorded and recorded != spec.spec_hash:
            raise _refuse(
                'spec_hash_mismatch',
                'the recorded spec hash does not match the recomputed one; the document was modified or comes from an incompatible producer.',
                recorded=recorded, recomputed=spec.spec_hash,
            )
        return spec

    # -- lookups ----------------------------------------------------------
    def stage(self, stage: str) -> StageConfig:
        try:
            return self.stages[stage]
        except KeyError:
            raise _refuse(
                'spec_field_missing',
                f'the spec has no stage {stage!r}.',
                stage=stage,
            )

    def session_for(self, subject: str, session: str) -> Optional[T1Input]:
        target = (normalize_subject_label(subject), normalize_session_label(session))
        for candidate in self.sessions:
            if candidate.key == target:
                return candidate
        return None


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------


def _validate_extra_args(args: Sequence[str], *, stage: str, collector: _Collector) -> None:
    for index, raw in enumerate(args):
        text = str(raw).strip()
        for forbidden in FORBIDDEN_EXTRA_FLAGS:
            if text == forbidden or text.startswith(forbidden + "="):
                collector.add(
                    "stage_command_invalid",
                    f"stage {stage!r} extra argument {index} uses {forbidden!r}, which "
                    "the renderer owns (or which does not exist upstream); a configured "
                    "argument list may never supply it.",
                    stage=stage,
                    argument=text,
                    forbidden=forbidden,
                )
        if any(char in text for char in ("\n", "\r", "\x00")):
            collector.add(
                "stage_command_invalid",
                f"stage {stage!r} extra argument {index} contains a control character.",
                stage=stage,
            )


@dataclass(frozen=True)
class _BackendConfig:
    """Every configuration-derived value :func:`build_spec` needs."""

    projection: Mapping[str, Any]
    bids_root: str
    output_root: str
    image_path: str
    license_path: str
    account: str
    group: str
    umask: str
    container_module: str
    gpu_module: str
    pools: PoolSelection
    entrypoint: str
    stages: Mapping[str, StageConfig]


def _validate_spec_header(
    *,
    stream: str,
    pipeline_version: str,
    image: ImagePin,
    legacy_exception_approval_id: str,
    collector: _Collector,
) -> None:
    """Validate the stream, the version pair and the legacy gate."""

    if stream not in SUPPORTED_STREAMS:
        collector.add(
            "spec_stream_unsupported",
            f"stream {stream!r} is not supported; this backend is "
            f"{FREESURFER_STREAM_CROSS_SECTIONAL!r} only.",
            stream=str(stream),
        )

    _validate_label(pipeline_version, label="pipeline_version", collector=collector)
    if _text(pipeline_version) and _text(image.image_version) and (
        _text(pipeline_version) != _text(image.image_version)
    ):
        collector.add(
            "spec_version_mismatch",
            "pipeline_version must equal image.image_version; a run may never declare "
            "a version its pinned image does not carry.",
            pipeline_version=_text(pipeline_version),
            image_version=_text(image.image_version),
        )
    if _text(image.image_version) in LEGACY_ONLY_VERSIONS and not _text(
        legacy_exception_approval_id
    ):
        collector.add(
            "legacy_image_version",
            f"image version {image.image_version!r} is legacy only; this backend "
            "refuses it for a new run without an explicitly approved exception id.",
            image_version=_text(image.image_version),
        )

    image.validate(collector)


def _read_backend_config(
    *, config: Mapping[str, Any], image: ImagePin, collector: _Collector
) -> _BackendConfig:
    """Read and validate every configuration-derived value."""

    projection = backend_config_projection(config)

    remote_projection = projection["remote_paths"]
    bids_root = _validate_remote_path(
        remote_projection["bids"], label="hpc.remote_paths.bids", collector=collector
    )
    output_root = _validate_remote_path(
        remote_projection["fastsurfer"],
        label="hpc.remote_paths.fastsurfer",
        collector=collector,
    )
    image_path = _validate_remote_path(
        projection["singularity_images"]["fastsurfer"],
        label="hpc.singularity_images.fastsurfer",
        collector=collector,
    )
    license_path = _validate_remote_path(
        projection["singularity_images"]["freesurfer_license"],
        label="hpc.singularity_images.freesurfer_license",
        collector=collector,
    )
    if image_path and image_path == license_path:
        collector.add(
            "config_value_invalid",
            "the FastSurfer image path and the FreeSurfer license path are identical.",
        )
    if image_path and _text(image.reference) and image_path != _text(image.reference):
        collector.add(
            "image_reference_invalid",
            "the pinned image reference does not match the configured "
            "hpc.singularity_images.fastsurfer path; an unknown image is never used.",
            pinned=_text(image.reference),
            configured=image_path,
        )

    slurm_projection = projection["slurm"]
    account = _text(slurm_projection["account"])
    group = _text(slurm_projection["file_group"])
    umask = _text(slurm_projection["umask"])
    if not account:
        collector.add(
            "config_key_missing",
            "hpc.slurm.account is required: a rendered script must state its account.",
            key="hpc.slurm.account",
        )
    if not group:
        collector.add(
            "config_key_missing",
            "hpc.slurm.file_group is required (it falls back to hpc.slurm.account).",
            key="hpc.slurm.file_group",
        )
    for label, value in (
        ("hpc.slurm.account", account),
        ("hpc.slurm.file_group", group),
        ("hpc.slurm.umask", umask),
    ):
        if value and any(token in value for token in ("\n", "\r", " ", ";", "&", "|")):
            collector.add(
                "config_value_invalid", f"{label} must be a single token.", value=value
            )
    if umask and not re.match(r"^[0-7]{3,4}$", umask):
        collector.add(
            "config_value_invalid",
            "hpc.slurm.umask must be an octal mask such as '002'.",
            value=umask,
        )

    resources_projection = projection["resources"]
    modules_projection = resources_projection["modules"]
    container_module = _text(modules_projection["container"])
    gpu_module = _text(modules_projection["gpu"])
    if not container_module:
        collector.add(
            "config_key_missing",
            "hpc.resources.modules.container is required: a rendered script must be "
            "able to load the container runtime module.",
            key="hpc.resources.modules.container",
        )
    for label, value in (
        ("hpc.resources.modules.container", container_module),
        ("hpc.resources.modules.gpu", gpu_module),
    ):
        if value and any(token in value for token in ("\n", "\r", ";", "&", "|")):
            collector.add(
                "config_value_invalid", f"{label} must be a plain module name.", value=value
            )

    pools = PoolSelection(
        allowed=tuple(resources_projection["allowed_partitions"]),
        gpu=tuple(resources_projection["gpu_partitions"]),
        cpu=tuple(resources_projection["cpu_partitions"]),
    )
    for name, entries in (
        ("allowed_partitions", pools.allowed),
        ("gpu_partitions", pools.gpu),
        ("cpu_partitions", pools.cpu),
    ):
        for entry in entries:
            if not PARTITION_RE.match(entry):
                collector.add(
                    "config_value_invalid",
                    f"hpc.resources.{name} entry {entry!r} must match "
                    f"{PARTITION_RE.pattern}.",
                    value=entry,
                )
    for stage in STAGE_ORDER:
        device_class = STAGE_DEVICE_CLASS[stage]
        if not pools.candidates(device_class):
            collector.add(
                "pool_not_configured",
                f"hpc.resources declares no {device_class!r} pool for stage {stage!r}.",
                stage=stage,
                device_class=device_class,
            )

    fastsurfer_projection = projection["fastsurfer"]
    entrypoint = _text(fastsurfer_projection["entrypoint"])
    if not entrypoint:
        collector.add(
            "config_key_missing",
            "hpc.fastsurfer.entrypoint is required: the container entrypoint is "
            "configuration, never hardcoded.",
            key="hpc.fastsurfer.entrypoint",
        )
    elif any(token in entrypoint for token in ("\n", "\r", ";", "&", "|")):
        collector.add(
            "config_value_invalid",
            "hpc.fastsurfer.entrypoint must be a single command token.",
        )

    stages = _read_stage_configs(
        resources_projection=resources_projection,
        fastsurfer_projection=fastsurfer_projection,
        collector=collector,
    )

    return _BackendConfig(
        projection=projection,
        bids_root=bids_root,
        output_root=output_root,
        image_path=image_path,
        license_path=license_path,
        account=account,
        group=group,
        umask=umask,
        container_module=container_module,
        gpu_module=gpu_module,
        pools=pools,
        entrypoint=entrypoint,
        stages=stages,
    )


def _read_stage_configs(
    *,
    resources_projection: Mapping[str, Any],
    fastsurfer_projection: Mapping[str, Any],
    collector: _Collector,
) -> Dict[str, StageConfig]:
    """Build one :class:`StageConfig` per stage from ``hpc.resources``."""

    stages: Dict[str, StageConfig] = {}
    for stage in STAGE_ORDER:
        key = STAGE_WORKLOAD_KEY[stage]
        workload = resources_projection["workloads"][key]
        device_class = STAGE_DEVICE_CLASS[stage]
        cpus = _required_positive_int(
            workload["cpus"],
            label=f"hpc.resources.workloads.{key}.{device_class}.cpus",
            collector=collector,
        )
        memory = _text(workload["mem"])
        if not memory:
            collector.add(
                "stage_resource_invalid",
                f"hpc.resources.workloads.{key}.{device_class}.mem is required.",
                stage=stage,
            )
        elif not MEMORY_RE.match(memory):
            collector.add(
                "stage_resource_invalid",
                f"stage {stage!r} memory {memory!r} must match {MEMORY_RE.pattern}.",
                stage=stage,
                value=memory,
            )
        time_limit = _text(workload["time"])
        if not time_limit:
            collector.add(
                "stage_resource_invalid",
                f"hpc.resources.workloads.{key}.{device_class}.time is required.",
                stage=stage,
            )
        else:
            try:
                parse_slurm_time(time_limit)
            except SpecRefused as exc:
                for refusal in exc.refusals:
                    collector.add(
                        refusal.code,
                        f"stage {stage!r}: {refusal.message}",
                        stage=stage,
                        **dict(refusal.details),
                    )
        max_concurrent = _required_positive_int(
            workload["max_concurrent"],
            label=f"hpc.resources.workloads.{key}.max_concurrent",
            collector=collector,
        )
        extra_args = tuple(fastsurfer_projection[f"{stage}_extra_args"])
        _validate_extra_args(extra_args, stage=stage, collector=collector)
        stages[stage] = StageConfig(
            stage=stage,
            workload_key=key,
            device_class=device_class,
            cpus=cpus,
            memory=memory,
            time_limit=time_limit,
            max_concurrent=max_concurrent,
            extra_args=extra_args,
        )
    return stages


def _validate_sessions(
    *,
    sessions: Sequence[T1Input],
    stream: str,
    pipeline_version: str,
    collector: _Collector,
) -> Tuple[T1Input, ...]:
    """Validate the roster and every session's own rules."""

    session_list = tuple(sessions)
    if not session_list:
        collector.add(
            "t1_missing_runs", "the spec declares no session; there is nothing to run."
        )
    seen: Dict[Tuple[str, str], int] = {}
    for index, session in enumerate(session_list):
        if _text(session.pipeline_version) and _text(session.pipeline_version) != _text(
            pipeline_version
        ):
            collector.add(
                "spec_version_mismatch",
                f"session {session.session_id!r} was built for pipeline version "
                f"{session.pipeline_version!r}, not {_text(pipeline_version)!r}.",
                session=session.session_id,
            )
        if session.stream != stream:
            collector.add(
                "spec_stream_unsupported",
                f"session {session.session_id!r} declares stream {session.stream!r}.",
                session=session.session_id,
            )
        session.validate(collector)
        if session.key in seen:
            collector.add(
                "t1_duplicate_session",
                f"session {session.session_id!r} is declared twice.",
                session=session.session_id,
            )
        else:
            seen[session.key] = index
    return session_list


@boundary("spec_field_invalid", "build_spec")
def build_spec(
    *,
    config: Mapping[str, Any],
    stream: str,
    pipeline_version: str,
    image: ImagePin,
    sessions: Sequence[T1Input],
    geometry_ledger_id: str,
    identity_ledger_id: str,
    legacy_exception_approval_id: str = "",
    notes: Sequence[str] = (),
) -> FastSurferSpec:
    """Build and validate a :class:`FastSurferSpec`.

    Every configuration refusal that can be found is reported together; none is
    lost behind a first exception.

    The session roster is **fixed for the lifetime of a spec**: ``batch_hash``
    and ``spec_hash`` cover it, and the persisted scheduler state is bound to
    ``spec_hash``.  Adding a session therefore requires a **new spec** (and a new
    run state), never a mutation of an existing one.  Per-session output roots
    are keyed on ``session_hash``, so an existing session root never moves.
    """

    collector = _Collector()
    _validate_spec_header(
        stream=stream,
        pipeline_version=pipeline_version,
        image=image,
        legacy_exception_approval_id=legacy_exception_approval_id,
        collector=collector,
    )
    backend = _read_backend_config(config=config, image=image, collector=collector)

    if not _text(geometry_ledger_id):
        collector.add(
            "ledger_approval_missing",
            "geometry_ledger_id is required: the geometry ledger consulted for this "
            "run must be named.",
        )
    if not _text(identity_ledger_id):
        collector.add(
            "ledger_approval_missing",
            "identity_ledger_id is required: the identity ledger consulted for this "
            "run must be named.",
        )

    session_list = _validate_sessions(
        sessions=sessions,
        stream=stream,
        pipeline_version=pipeline_version,
        collector=collector,
    )

    collector.raise_if_any()

    return FastSurferSpec(
        schema_version=SPEC_SCHEMA_VERSION,
        stream=stream,
        pipeline_version=_text(pipeline_version),
        image=image,
        remote=RemotePaths(
            bids_root=backend.bids_root,
            output_root=backend.output_root,
            image_path=backend.image_path,
            license_path=backend.license_path,
            bind_mounts=(),
        ),
        account=backend.account,
        group=backend.group,
        umask=backend.umask,
        modules=ModuleSet(
            container=backend.container_module, gpu=backend.gpu_module
        ),
        pools=backend.pools,
        entrypoint=backend.entrypoint,
        stages=backend.stages,
        sessions=session_list,
        config_hash=hash_payload(backend.projection),
        geometry_ledger_id=_text(geometry_ledger_id),
        identity_ledger_id=_text(identity_ledger_id),
        legacy_exception_approval_id=_text(legacy_exception_approval_id),
        notes=tuple(str(item) for item in notes),
    )
