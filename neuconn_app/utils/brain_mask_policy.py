"""Dilated-MNI brain-mask policy: provenance classification for read-back.

Project policy (AGENTS.md §6) is that **every** whole-brain voxelwise analysis
applies the project dilated MNI mask
``atlases/MNI152_T1_2mm_brain_mask_dil.nii.gz``.

``script/compute_seed_connectivity_xcpd.py`` resolves that mask from the
explicit ``--bids-root`` and keeps a legacy second candidate under
``$FSLDIR/data/standard/``.  That fallback exists for backwards compatibility
only: a map masked with it does **not** satisfy the policy, so no read-back,
viewer or report path may present it as a policy-compliant whole-brain result.

This module is the single place that decides which of the two a recorded mask
path is, so the classification cannot drift between the viewer, the group
report and the tests.

It is deliberately dependency-free (standard library only): scripts under
``script/``, Streamlit pages and tests all import it without pulling in
nibabel, numpy or streamlit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

__all__ = [
    "BRAIN_MASK_FILENAME",
    "SOURCE_PROJECT",
    "SOURCE_FSL_FALLBACK",
    "SOURCE_NONE",
    "SOURCE_UNKNOWN",
    "KNOWN_SOURCES",
    "COMPLIANT_LABEL",
    "NONCOMPLIANT_LABEL",
    "BrainMaskProvenance",
    "classify_brain_mask_path",
    "source_is_policy_compliant",
    "read_brain_mask_provenance",
]

#: The one mask file name shared by *every* candidate, which is exactly why a
#: basename can never identify which candidate was used.
BRAIN_MASK_FILENAME = "MNI152_T1_2mm_brain_mask_dil.nii.gz"

#: ``<bids_root>/atlases/<name>`` — the only policy-satisfying candidate.
SOURCE_PROJECT = "project_dilated_mni"

#: ``$FSLDIR/data/standard/<name>`` — legacy fallback, never policy-compliant.
SOURCE_FSL_FALLBACK = "fsl_fallback"

#: No mask was applied at all (map computed over every voxel).
SOURCE_NONE = "none"

#: A mask was recorded but its origin cannot be proven.
SOURCE_UNKNOWN = "unknown"

KNOWN_SOURCES: frozenset[str] = frozenset(
    {SOURCE_PROJECT, SOURCE_FSL_FALLBACK, SOURCE_NONE, SOURCE_UNKNOWN}
)

COMPLIANT_LABEL = "POLICY-COMPLIANT"
NONCOMPLIANT_LABEL = "NONCOMPLIANT"

#: Metadata keys written by ``compute_seed_connectivity_xcpd._write_meta``.
META_PATH_KEY = "brain_mask_path"
META_VOXELS_KEY = "n_brain_voxels"
META_SOURCE_KEY = "brain_mask_source"
META_COMPLIANT_KEY = "brain_mask_policy_compliant"


def classify_brain_mask_path(mask_path: Any) -> str:
    """Classify a recorded mask path as project / FSL fallback / none / unknown.

    The candidates share one file name, so classification is by the *parent
    directories* that the resolution code builds:

    * ``.../data/standard/<name>`` → the legacy FSL fallback;
    * ``.../atlases/<name>``       → the project dilated MNI mask.

    Anything else is ``unknown`` — never silently promoted to compliant.  A bare
    file name with no parent directory carries no provenance at all, so it is
    ``unknown`` too (it must never raise).
    """

    if mask_path is None:
        return SOURCE_NONE
    text = str(mask_path).strip()
    if not text:
        return SOURCE_NONE

    parts = [part for part in text.replace("\\", "/").split("/") if part]
    if not parts or parts[-1] != BRAIN_MASK_FILENAME:
        return SOURCE_UNKNOWN
    # A bare file name has no parent directory to classify by.
    if len(parts) < 2:
        return SOURCE_UNKNOWN
    # ``$FSLDIR/data/standard/<name>`` is checked first: a project root could
    # never legitimately end in ``data/standard``.
    if len(parts) >= 3 and parts[-2] == "standard" and parts[-3] == "data":
        return SOURCE_FSL_FALLBACK
    if parts[-2] == "atlases":
        return SOURCE_PROJECT
    return SOURCE_UNKNOWN


def source_is_policy_compliant(source: str) -> bool:
    """Only the project dilated MNI mask satisfies the policy."""

    return source == SOURCE_PROJECT


@dataclass(frozen=True)
class BrainMaskProvenance:
    """What a result's metadata actually proves about its brain mask."""

    path: Optional[str]
    n_voxels: Optional[int]
    source: str
    #: ``True`` only for the project dilated MNI mask.
    policy_compliant: bool
    #: ``True`` when the metadata carried an explicit ``brain_mask_source``.
    explicitly_recorded: bool

    @property
    def label(self) -> str:
        return COMPLIANT_LABEL if self.policy_compliant else NONCOMPLIANT_LABEL

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "n_voxels": self.n_voxels,
            "source": self.source,
            "policy_compliant": self.policy_compliant,
            "explicitly_recorded": self.explicitly_recorded,
            "label": self.label,
        }


def read_brain_mask_provenance(meta: Optional[Mapping[str, Any]]) -> BrainMaskProvenance:
    """Read mask provenance out of a ``*_meta.json``-shaped mapping.

    An explicit ``brain_mask_source`` is only honoured when the recorded path
    actually proves it:

    * a path that positively identifies the FSL fallback always wins, so a
      fallback-masked map can never be reported as compliant;
    * an explicit ``project_dilated_mni`` is accepted **only** when the recorded
      path classifies as the project mask.  A missing, unprovable or
      contradicting path downgrades the result to ``unknown`` / non-compliant;
    * any other explicitly recorded source is kept as written, and every one of
      them is non-compliant.

    Metadata written before the source key existed is classified from the
    recorded path, so historical outputs are read back without being rewritten.
    """

    data: Mapping[str, Any] = meta or {}
    raw_path = data.get(META_PATH_KEY)
    path = str(raw_path) if raw_path not in (None, "") else None

    raw_voxels = data.get(META_VOXELS_KEY)
    try:
        n_voxels = int(raw_voxels) if raw_voxels is not None else None
    except (TypeError, ValueError):
        n_voxels = None

    recorded = data.get(META_SOURCE_KEY)
    explicitly_recorded = isinstance(recorded, str) and recorded in KNOWN_SOURCES

    from_path = classify_brain_mask_path(path)
    if from_path == SOURCE_FSL_FALLBACK:
        source = SOURCE_FSL_FALLBACK
    elif not explicitly_recorded:
        source = from_path
    elif recorded == SOURCE_PROJECT:
        # The claim is only as good as the path behind it.
        source = SOURCE_PROJECT if from_path == SOURCE_PROJECT else SOURCE_UNKNOWN
    else:
        source = str(recorded)

    return BrainMaskProvenance(
        path=path,
        n_voxels=n_voxels,
        source=source,
        policy_compliant=source_is_policy_compliant(source),
        explicitly_recorded=explicitly_recorded,
    )
