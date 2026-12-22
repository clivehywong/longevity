"""Settings-page edit surface: what a Save Configuration may write.

The Settings page edits a *hydrated* configuration (defaults, derived paths and
facade fields already filled in), but it must never persist that hydration.
Only the values a visible widget actually edits may reach the raw project
document, so the save path computes a recursive diff between the hydrated
baseline loaded from disk and the hydrated configuration held in the session,
and keeps only the paths listed here.

Anything not listed is therefore never materialised:

* derived paths (``paths.*``) and the facade's ``project.root`` / ``project_root``
  hydration results,
* XCP-D and software defaults that only exist because of the facade,
* generated Singularity bind mounts that hydration appended,
* keys the project file carries for other subsystems.

Every entry below corresponds to a real widget in
``neuconn_app/pages_settings/settings_page.py``.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .config import DELETE

__all__ = [
    "SETTINGS_EDITABLE_PATHS",
    "SETTINGS_EDITABLE_SUBTREES",
    "SETTINGS_EXPLICIT_ONLY_PATHS",
    "compute_settings_updates",
    "is_editable_path",
    "strip_generated_bind_mounts",
]

_MISSING = object()

#: Concrete leaf paths edited by a Settings widget, as dotted strings.
SETTINGS_EDITABLE_PATHS: frozenset = frozenset(
    {
        # -- Project tab ---------------------------------------------------
        "project.name",
        "project.description",
        # -- Paths tab -----------------------------------------------------
        # Only the raw project root is editable; every other path shown there
        # is a disabled, derived display field.
        "project_root",
        # -- HPC tab: connection ------------------------------------------
        "hpc.enabled",
        "hpc.host",
        "hpc.user",
        "hpc.port",
        "hpc.ssh_key",
        # -- HPC tab: remote paths ----------------------------------------
        "hpc.remote_paths.base",
        "hpc.remote_paths.bids",
        "hpc.remote_paths.fmriprep",
        "hpc.remote_paths.work",
        # -- HPC tab: SLURM -----------------------------------------------
        "hpc.slurm.partition",
        "hpc.slurm.default_cpus",
        "hpc.slurm.default_memory",
        "hpc.slurm.default_time",
        "hpc.slurm.max_concurrent_jobs",
        "hpc.slurm.batch_size",
        "hpc.slurm.xcpd_cpus",
        "hpc.slurm.xcpd_memory",
        "hpc.slurm.xcpd_time",
        # -- HPC tab: resource discovery and planning ---------------------
        "hpc.resources.gpu_partitions",
        "hpc.resources.cpu_partitions",
        "hpc.resources.workloads.fastsurfer_seg.device",
        "hpc.resources.workloads.fastsurfer_seg.allow_cpu_fallback",
        "fastsurfer.mode",
        "fastsurfer.allow_cpu_fallback",
        # -- Software / Images tab ----------------------------------------
        "software.singularity_images.fmriprep",
        "software.singularity_images.xcp_d",
        "software.singularity_images.fmripost_aroma",
        "software.singularity_images.qsiprep",
        "software.singularity_images.qsirecon",
        "software.singularity_images.freesurfer_license",
        "software.singularity_bind_mounts",
        "hpc.singularity_images.fmriprep",
        "hpc.singularity_images.xcp_d",
        "hpc.singularity_images.fmripost_aroma",
        "hpc.singularity_images.qsiprep",
        "hpc.singularity_images.qsirecon",
        "hpc.singularity_images.freesurfer_license",
        # -- Analysis tab: fMRIPrep ---------------------------------------
        "fmriprep.version",
        "fmriprep.output_spaces",
        "fmriprep.flags",
        # -- Analysis tab: group analysis ---------------------------------
        "group_analysis.statistical_model",
        "group_analysis.correction_methods",
        "group_analysis.cluster_threshold",
        "group_analysis.permutations",
        # -- Analysis tab: connectivity -----------------------------------
        "connectivity.local_measures.tr",
        "connectivity.local_measures.smoothing_fwhm",
        "connectivity.local_measures.bandpass",
        # -- Analysis tab: external tools ---------------------------------
        "external_tools.julia_executable",
        "external_tools.matlab_executable",
        "external_tools.jgranger_toolbox_root",
        "external_tools.rdcm_package",
        "external_tools.sdcm_package",
        # -- Analysis tab: EC methods -------------------------------------
        "ec_methods.pairwise_granger",
        "ec_methods.joint_granger",
        "ec_methods.rdcm",
        "ec_methods.spectral_dcm",
        "ec_methods.full_granger_matrix",
        "ec_methods.granger_lag_order",
        # -- Analysis tab: study design -----------------------------------
        "study_design.group_variable",
        "study_design.time_variable",
        "study_design.session_pre",
        "study_design.session_post",
        "study_design.covariates",
    }
    | {
        # -- Analysis tab: XCP-D pipelines --------------------------------
        f"xcpd.{pipeline}.{key}"
        for pipeline in ("fc", "fc_gsr", "ec")
        for key in (
            "mode",
            "nuisance_regressors",
            "fd_thresh",
            "motion_filter_type",
            "band_stop_min",
            "band_stop_max",
            "dummy_scans",
            "despike",
            "smoothing",
            "bandpass_filter",
            "high_pass",
            "low_pass",
            "head_radius",
            "min_coverage",
            "min_time",
            "output_type",
            "file_format",
            "atlases",
        )
    }
)

#: Subtrees whose keys are created at runtime by the UI, so every leaf below
#: them is editable (QC profiles can be added, renamed and deleted).
SETTINGS_EDITABLE_SUBTREES: frozenset = frozenset({"group_analysis.qc_profiles"})

#: Editable paths that are **never** written from the hydrated baseline ->
#: current diff. Their hydrated value is partly generated by the config facade
#: (it appends the bind mounts required for the current project root), so a
#: hydrated comparison would persist generated mounts and accumulate stale ones
#: every time the project root changes. They are written only from an explicit
#: widget edit recorded by the page, with the generated entries stripped.
SETTINGS_EXPLICIT_ONLY_PATHS: frozenset = frozenset(
    {"software.singularity_bind_mounts"}
)


def _segments(dotted: str) -> Tuple[str, ...]:
    return tuple(part for part in dotted.split(".") if part)


def _get(document: Mapping[str, Any], parts: Tuple[str, ...]) -> Any:
    node: Any = document
    for part in parts:
        if not isinstance(node, Mapping) or part not in node:
            return _MISSING
        node = node[part]
    return node


def is_editable_path(path) -> bool:
    """Return True when *path* (dotted string or segments) may be written."""

    parts = _segments(path) if isinstance(path, str) else tuple(path)
    dotted = ".".join(parts)
    if dotted in SETTINGS_EDITABLE_PATHS:
        return True
    return any(
        dotted == subtree or dotted.startswith(f"{subtree}.")
        for subtree in SETTINGS_EDITABLE_SUBTREES
    )


def _diff_subtree(
    before: Any,
    after: Any,
    prefix: Tuple[str, ...],
    updates: Dict[Tuple[str, ...], Any],
) -> None:
    """Record leaf-level differences below a dynamic subtree."""

    if before is _MISSING and after is _MISSING:
        return
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        for key in list(before.keys()) + [k for k in after.keys() if k not in before]:
            child = prefix + (str(key),)
            in_before = key in before
            in_after = key in after
            if not in_after:
                updates[child] = DELETE
            elif not in_before:
                updates[child] = deepcopy(after[key])
            else:
                _diff_subtree(before[key], after[key], child, updates)
        return
    if after is _MISSING:
        updates[prefix] = DELETE
    elif before is _MISSING or after != before:
        updates[prefix] = deepcopy(after)


def strip_generated_bind_mounts(
    mounts: Any,
    config: Optional[Mapping[str, Any]] = None,
    baseline: Optional[Mapping[str, Any]] = None,
) -> list:
    """Return *mounts* without the entries the facade regenerates on load.

    The facade always appends the bind mounts required for the project root it
    resolves, so persisting them is pointless and makes a later root change
    accumulate stale entries. Stripping them keeps the raw document minimal and
    the round trip stable: hydration adds them back on the next load.

    ``baseline`` is stripped as well as ``config`` so that an explicit edit made
    in the same session as a project-root change cannot persist the mounts that
    were generated for the previous root.
    """

    from .config import project_config

    if not isinstance(mounts, (list, tuple)):
        return list(mounts) if mounts is not None else []

    generated: set = set()
    for candidate in (config, baseline):
        if not candidate:
            continue
        try:
            root = project_config.get_project_root(dict(candidate))
            generated |= {
                str(entry) for entry in project_config.default_bind_mounts(root)
            }
        except Exception:  # pragma: no cover - defensive: never block an edit
            continue
    return [entry for entry in mounts if str(entry) not in generated]


def compute_settings_updates(
    baseline: Mapping[str, Any],
    current: Mapping[str, Any],
    explicit_updates: Optional[Mapping[Any, Any]] = None,
) -> Dict[Tuple[str, ...], Any]:
    """Return the editable leaf updates that turn *baseline* into *current*.

    Keys are tuples of path segments; a value of :data:`utils.config.DELETE`
    removes the addressed key from the raw document. Paths outside the
    allowlist are never returned, so an untouched default, a derived path or a
    hydration-only field can never be materialised into the project file.

    ``explicit_updates`` carries values a widget recorded as an explicit user
    edit (see :data:`SETTINGS_EXPLICIT_ONLY_PATHS`). They bypass the hydrated
    diff entirely, which is what keeps facade-generated bind mounts out of the
    file. An explicit path outside the allowlist is ignored.
    """

    updates: Dict[Tuple[str, ...], Any] = {}

    for dotted in sorted(SETTINGS_EDITABLE_PATHS - SETTINGS_EXPLICIT_ONLY_PATHS):
        parts = _segments(dotted)
        before = _get(baseline, parts)
        after = _get(current, parts)
        if after is _MISSING:
            if before is not _MISSING:
                updates[parts] = DELETE
        elif before is _MISSING or after != before:
            updates[parts] = deepcopy(after)

    for dotted in sorted(SETTINGS_EDITABLE_SUBTREES):
        parts = _segments(dotted)
        _diff_subtree(
            _get(baseline, parts), _get(current, parts), parts, updates
        )

    for path, value in (explicit_updates or {}).items():
        parts = _segments(path) if isinstance(path, str) else tuple(str(p) for p in path)
        if not parts or not is_editable_path(parts):
            continue
        updates[parts] = DELETE if value is DELETE else deepcopy(value)

    return updates
