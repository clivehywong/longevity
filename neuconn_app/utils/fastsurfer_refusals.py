"""Shared, transport-free error primitives for the FastSurfer stage-2 modules.

Stage 2a of the HPC-WORKFLOW lane.  This module holds only data: the refusal
value objects, their code registries and the exception classes.  It imports
nothing from the other stage-2 modules, so every one of them can depend on it
without creating a cycle.

Why these types are not :class:`utils.fastsurfer_spec.Refusal`
----------------------------------------------------------------
``Refusal`` validates its code against ``fastsurfer_spec.REFUSAL_CODES``, and a
stage-1 test asserts that registry equals exactly the codes used by the four
stage-1 modules.  Stage 2 therefore keeps its own registries here, and still
raises :class:`utils.fastsurfer_spec.SpecRefused` with a **stage-1** code
wherever a stage-1 rule already covers the case (``snapshot_invalid``,
``stale_state``, ``duplicate_submission``, ``spec_hash_mismatch``,
``root_confinement_violation``, ``job_id_invalid`` ...).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .fastsurfer_spec import FastSurferError

__all__ = [
    "WORKFLOW_REFUSAL_CODES",
    "ADAPTER_REFUSAL_CODES",
    "WorkflowRefusal",
    "WorkflowRefused",
    "AdapterError",
    "AdapterRefusal",
    "AdapterRefused",
    "TransportError",
    "ReconciliationRequired",
    "workflow_refuse",
    "adapter_refuse",
    "RefusalCollector",
]


#: Every refusal code the cohort / specification / T1 / QC modules can emit.
WORKFLOW_REFUSAL_CODES: Tuple[str, ...] = (
    # image pin metadata
    "image_metadata_missing",
    "image_metadata_invalid",
    "image_sif_hash_required",
    "image_digest_confusion",
    # cohort
    "cohort_participants_unreadable",
    "cohort_row_invalid",
    "cohort_session_absent",
    "cohort_subject_excluded",
    "cohort_identity_status_missing",
    "cohort_identity_review_required",
    "cohort_identity_rejected",
    "cohort_identity_unknown",
    "cohort_identity_conflict",
    "cohort_pilot_approval_missing",
    "cohort_single_session_unapproved",
    # T1 enumeration and preparation
    "t1_runs_absent",
    "t1_run_duplicate_id",
    "t1_run_hash_missing",
    "t1_single_run_unapproved",
    "t1_unexpected_single_run_exception",
    "t1_prep_plan_invalid",
    "t1_prep_path_refused",
    "t1_prep_evidence_invalid",
    "t1_prep_hash_mismatch",
    "t1_prep_output_unverified",
    # QC
    "qc_missing_file",
    "qc_parse_failed",
    "qc_non_finite",
    "qc_unit_unexpected",
    "qc_unit_missing",
    "qc_cortex_volume_out_of_range",
    "qc_mean_thickness_out_of_range",
    "qc_required_files_reduced",
    "qc_remote_symlink_escape",
    "qc_remote_listing_failed",
)

#: Every refusal code the adapter and the transfer module can emit.
ADAPTER_REFUSAL_CODES: Tuple[str, ...] = (
    "adapter_connection_missing",
    "adapter_command_rejected",
    "adapter_command_failed",
    "adapter_output_malformed",
    "adapter_remote_write_failed",
    "adapter_remote_hash_mismatch",
    "adapter_remote_lock_held",
    "adapter_lock_owner_unreadable",
    "adapter_lock_owner_mismatch",
    "adapter_lock_release_failed",
    "adapter_release_approval_missing",
    "adapter_submission_approval_missing",
    "adapter_state_missing",
    "adapter_submission_missing",
    "adapter_job_name_unavailable",
    "adapter_reconcile_ambiguous",
    "adapter_reconcile_window_invalid",
    "adapter_manifest_unverified",
    "adapter_qc_not_ready",
    "adapter_declared_file_invalid",
    "adapter_download_runner_unavailable",
    "adapter_download_log_stale",
    "adapter_remote_sha256_missing",
    "adapter_download_hash_mismatch",
    "adapter_download_verified_missing",
    "adapter_download_verified_invalid",
    "adapter_cleanup_token_invalid",
    "adapter_cleanup_approval_missing",
    "adapter_cleanup_target_refused",
    "adapter_cleanup_session_active",
    "adapter_cleanup_session_invalid",
    "adapter_cleanup_path_refused",
    "adapter_cleanup_lock_present",
    "adapter_realpath_mismatch",
    "adapter_cleanup_command_failed",
    "adapter_state_spec_mismatch",
    "adapter_dag_task_missing",
    "adapter_dag_task_ambiguous",
    "adapter_download_plan_invalid",
)


@dataclass(frozen=True)
class _Refusal:
    """One structured, machine-readable reason a step was refused."""

    code: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class WorkflowRefusal(_Refusal):
    """A refusal raised by the cohort / specification / T1 / QC modules."""

    def __post_init__(self) -> None:
        if self.code not in WORKFLOW_REFUSAL_CODES:
            raise FastSurferError(
                f"unknown workflow refusal code {self.code!r}; add it to "
                "WORKFLOW_REFUSAL_CODES."
            )


@dataclass(frozen=True)
class AdapterRefusal(_Refusal):
    """A refusal raised by the adapter or by the transfer module."""

    def __post_init__(self) -> None:
        if self.code not in ADAPTER_REFUSAL_CODES:
            raise FastSurferError(
                f"unknown adapter refusal code {self.code!r}; add it to "
                "ADAPTER_REFUSAL_CODES."
            )


class _Refused(FastSurferError):
    """Common behaviour of the two refusal exceptions."""

    _refusal_type: type = _Refusal

    def __init__(self, refusals: Sequence[_Refusal]) -> None:
        items = tuple(refusals)
        if not items:
            raise FastSurferError(f"{type(self).__name__} requires at least one refusal.")
        self.refusals: Tuple[_Refusal, ...] = items
        super().__init__("; ".join(f"[{item.code}] {item.message}" for item in items))

    def to_dict(self) -> Dict[str, Any]:
        return {"refusals": [item.to_dict() for item in self.refusals]}

    @property
    def codes(self) -> Tuple[str, ...]:
        return tuple(item.code for item in self.refusals)


class WorkflowRefused(_Refused):
    """Raised when one or more workflow refusals block a step."""

    _refusal_type = WorkflowRefusal


class AdapterError(FastSurferError):
    """Base class for every adapter failure."""


class AdapterRefused(_Refused, AdapterError):
    """Raised when one or more adapter refusals block a step."""

    _refusal_type = AdapterRefusal


class TransportError(AdapterError):
    """The injected connection could not complete a command."""


class ReconciliationRequired(AdapterError):
    """``sbatch`` never returned a confirmed job id; an operator must reconcile.

    The submission record stays in the state file (``planned`` or
    ``uncertain``); nothing is marked failed, nothing is voided and nothing is
    resubmitted.

    A hung ``sbatch`` cannot be detected by this adapter: the real
    ``HPCConnection.execute`` waits for the remote exit status, so a command
    that never returns simply blocks the caller.  Reconciliation through
    ``squeue`` / ``sacct`` is the only way to learn what the scheduler did.
    """

    def __init__(self, message: str, **details: Any) -> None:
        self.details: Dict[str, Any] = dict(details)
        super().__init__(message)


def workflow_refuse(code: str, message: str, **details: Any) -> WorkflowRefused:
    return WorkflowRefused((WorkflowRefusal(code=code, message=message, details=details),))


def adapter_refuse(code: str, message: str, **details: Any) -> AdapterRefused:
    return AdapterRefused((AdapterRefusal(code=code, message=message, details=details),))


class RefusalCollector:
    """Collect refusals so one call reports every problem it can find."""

    def __init__(self, refusal_type: type = WorkflowRefusal) -> None:
        self._type = refusal_type
        self._items: List[_Refusal] = []

    def add(self, code: str, message: str, **details: Any) -> None:
        self._items.append(self._type(code=code, message=message, details=details))

    def extend(self, refusals: Sequence[_Refusal]) -> None:
        self._items.extend(refusals)

    def __bool__(self) -> bool:
        return bool(self._items)

    @property
    def items(self) -> Tuple[_Refusal, ...]:
        return tuple(self._items)

    def raise_if_any(self) -> None:
        if self._items:
            raise WorkflowRefused(self._items)
